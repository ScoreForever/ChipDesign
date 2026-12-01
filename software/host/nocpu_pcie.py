#!/usr/bin/env python3
"""Run an ABI 5.0 NPU through the VC707's XDMA user BAR."""
from __future__ import annotations

import argparse
import ctypes
from enum import IntEnum
import fcntl
import json
import mmap
import os
from pathlib import Path
import re
import struct
import time

from nocpu_jtag import ERRORS, Npu
from npu_program import Package


class PcieTransport:
    ID = 0x00
    ADDRESS = 0x04
    DATA = 0x08
    COMMAND = 0x0C
    STATUS = 0x10
    RESULT = 0x14
    MAGIC = 0x43445031
    BUSY = 1
    DONE = 2
    COMPLETION_PHASE = 4

    def __init__(self, device: Path, timeout: float = 5.0):
        self.timeout = timeout
        self.failed = False
        self.fd = os.open(device, os.O_RDWR | os.O_CLOEXEC)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            signature = self.read_word(self.ID)
            if signature != self.MAGIC:
                raise RuntimeError(f'Wrong PCIe mailbox signature 0x{signature:08x}')
            if self.read_word(self.STATUS) & self.BUSY:
                raise RuntimeError('The FPGA mailbox has an outstanding command')
        except BaseException:
            os.close(self.fd)
            raise

    def read_word(self, offset: int) -> int:
        payload = os.pread(self.fd, 4, offset)
        if len(payload) != 4:
            raise OSError(f'Short XDMA BAR read at 0x{offset:x}: {len(payload)} bytes')
        return struct.unpack('<I', payload)[0]

    def write_word(self, offset: int, word: int) -> None:
        written = os.pwrite(self.fd, struct.pack('<I', word), offset)
        if written != 4:
            raise OSError(f'Short XDMA BAR write at 0x{offset:x}: {written} bytes')

    def exchange(self, op, addr: int = 0, data: int = 0) -> int:
        if self.failed:
            raise RuntimeError('PCIe mailbox session lost synchronization')
        try:
            previous_phase = self.read_word(self.STATUS) & self.COMPLETION_PHASE
            self.write_word(self.ADDRESS, addr)
            self.write_word(self.DATA, data)
            self.write_word(self.COMMAND, int(op))
            deadline = time.monotonic() + self.timeout
            while True:
                status = self.read_word(self.STATUS)
                completed = status & (self.BUSY | self.DONE) == self.DONE
                phase_changed = status & self.COMPLETION_PHASE != previous_phase
                if completed and phase_changed:
                    value = self.read_word(self.RESULT)
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError(f'PCIe mailbox timed out on NPU operation {int(op)}')
                time.sleep(0.00005)
        except BaseException:
            self.failed = True
            raise
        code = (status >> 8) & 0x1F
        if code:
            raise RuntimeError(f'NPU error {code}: {ERRORS.get(code, "unknown")} (op={int(op)}, address=0x{addr:x})')
        return value

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        os.close(self.fd)


class BulkOp(IntEnum):
    BULK_WRITE = 0x80
    BULK_READ = 0x81


class DmaPcieTransport(PcieTransport):
    """Transfer each ABI block through the XDMA staging window."""

    STAGING = 0xC0000000
    CAPABILITIES = 0x18
    DMA_V1 = 0x444D4131
    MAX_WORDS = 4096

    def __init__(self, device: Path):
        super().__init__(device)
        self.h2c = self.c2h = self.buffer = None
        self.dma_transfers = {}
        try:
            if self.read_word(self.CAPABILITIES) != self.DMA_V1:
                raise RuntimeError('The mailbox does not advertise XDMA bulk transfer v1')
            match = re.fullmatch(r'(xdma[0-9]+)_user', device.name)
            if not match:
                raise ValueError('Expected an XDMA user character device')
            prefix = match[1]
            pci = (Path('/sys/class/xdma') / device.name / 'device').resolve(strict=True)
            for direction in ('h2c', 'c2h'):
                name = f'{prefix}_{direction}_0'
                if (Path('/sys/class/xdma') / name / 'device').resolve(strict=True) != pci:
                    raise RuntimeError(f'{name} does not belong to the mailbox PCIe device')
                access = os.O_WRONLY if direction == 'h2c' else os.O_RDONLY
                setattr(self, direction, os.open(device.with_name(name), access | os.O_CLOEXEC))
            self.buffer = mmap.mmap(-1, self.MAX_WORDS * 4)
            self.libc = ctypes.CDLL(None, use_errno=True)
            for fn in (self.libc.pread, self.libc.pwrite):
                fn.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int64)
                fn.restype = ctypes.c_ssize_t
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *exc):
        if self.buffer is not None:
            self.buffer.close()
        for fd in (self.h2c, self.c2h):
            if fd is not None:
                os.close(fd)
        super().__exit__(*exc)

    def _transfer(self, direction, size):
        # Use a page-aligned buffer and whole 128-bit AXI beats.
        size = (size + 15) & ~15
        pointer = ctypes.addressof(ctypes.c_char.from_buffer(self.buffer))
        function = self.libc.pwrite if direction == 'h2c' else self.libc.pread
        start = time.perf_counter_ns()
        transferred = function(getattr(self, direction), pointer, size, self.STAGING)
        elapsed = time.perf_counter_ns() - start
        if transferred != size:
            self.failed = True
            if transferred < 0:
                errno = ctypes.get_errno()
                raise OSError(errno, f'XDMA {direction}: {os.strerror(errno)}')
            raise OSError(f'Short XDMA {direction} transfer: {transferred}/{size} bytes')
        counter = self.dma_transfers.setdefault(direction, {'count': 0, 'bytes': 0, 'wall_ns': 0})
        counter['count'] += 1
        counter['bytes'] += size
        counter['wall_ns'] += elapsed

    def write_block(self, addr, words):
        if self.failed:
            raise RuntimeError('PCIe mailbox session lost synchronization')
        if not 1 <= len(words) <= self.MAX_WORDS:
            raise ValueError('XDMA block length exceeds the staging window')
        data = struct.pack(f'<{len(words)}I', *words)
        padded = data.ljust((len(data) + 15) & ~15, b'\0')
        self.buffer[:len(padded)] = padded
        self._transfer('h2c', len(padded))
        self.exchange(BulkOp.BULK_WRITE, addr, len(words))

    def read_block(self, addr, count):
        if not 1 <= count <= self.MAX_WORDS:
            raise ValueError('XDMA block length exceeds the staging window')
        self.exchange(BulkOp.BULK_READ, addr, count)
        self._transfer('c2h', count * 4)
        return list(struct.unpack_from(f'<{count}I', self.buffer))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--device', type=Path, default=Path('/dev/xdma0_user'))
    parser.add_argument('--dma', action='store_true', help='transfer data through XDMA bulk staging')
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('status')
    infer = actions.add_parser('infer')
    infer.add_argument('--package', type=Path, required=True)
    infer.add_argument('--input', type=Path, required=True)
    infer.add_argument('--expected', type=Path, required=True)
    args = parser.parse_args()

    transport_type = DmaPcieTransport if args.dma else PcieTransport
    with transport_type(args.device) as transport:
        npu = Npu(transport)
        if args.action == 'status':
            print(json.dumps(npu.status(), indent=2))
            return
        frame = args.input.read_bytes()
        expected = args.expected.read_bytes()
        package = Package.load(args.package)
        if len(frame) != package.manifest['input_bytes'] or len(expected) != package.manifest['output_bytes']:
            parser.error('input or golden output length disagrees with the model package')
        npu.load_model(package)
        for index in range(2):
            start = time.perf_counter()
            output = npu.infer(frame)
            elapsed = time.perf_counter() - start
            if output != expected:
                raise RuntimeError(f'Frame {index + 1} differed from golden output: {output.hex()}')
            print(f'PASS frame {index + 1}: {len(output)} golden bytes, {elapsed * 1000:.3f} ms')


if __name__ == '__main__':
    main()
