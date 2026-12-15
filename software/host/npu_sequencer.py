#!/usr/bin/env python3
"""Submit an ABI 6.1 command segment over an existing JTAG or mailbox transport.

For an already committed model and input, use:

    seq = Sequencer(transport)
    seq.run([*cmd(Op.START), WAIT, *cmd(Op.ACK), END], burst=True)

Read the resulting activations through the existing ABI read path. The terminal
status stays visible until an explicit ``seq.clear()``. Clear resets only the
sequencer. Clear a faulted NPU separately using the normal ABI recovery path.
If a segment changes the active model, reload the model with ``Npu.load_model``
before reusing a high-level ``Npu`` instance for typed inference. For the same
model, after ACK, restore full input uploads with ``npu.write(0x7c, 0)`` if the
segment configured HOST_SPAN for resident input.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import math
import operator
from pathlib import Path
import time
from typing import Iterable

from nocpu_jtag import ERRORS, Op, create_transport


SEQ_ID = 0x3F000
SEQ_STATUS = 0x3F004
SEQ_CONTROL = 0x3F008
SEQ_PUSH = 0x40000
CHAIN_ID, CHAIN_OPEN, CHAIN_SEAL, CHAIN_GO, CHAIN_CYCLES = range(0x3F020, 0x3F034, 4)
CHAIN_PUSH = 0x41000
CHAIN_SIGNATURE = 0x43480110
SEQ_SIGNATURE = 0x53455101
FIFO_DEPTH = 8
GO = 1
CLEAR = 2

_CMD = 0x01000000
WAIT = 0x02000000
_WBLK = 0x03000000
END = 0xFF000000
_UINT32_MAX = 0xFFFFFFFF


@dataclass(frozen=True)
class ResidentChain:
    """Handle to the currently sealed FPGA script. The tag identifies its model set."""
    tag: int
    script_id: int
    slots: tuple[int, ...]


def _uint32(value: int) -> int:
    result = operator.index(value)
    if not 0 <= result <= _UINT32_MAX:
        raise ValueError(f'expected a 32-bit unsigned word, got {value}')
    return result


def cmd(op: Op, addr: int = 0, data: int = 0) -> tuple[int, int, int]:
    """Encode one WRITE or one of the six zero-argument commands (op 3–8)."""
    opcode = operator.index(op)
    if not Op.WRITE <= opcode <= Op.ACK:
        raise ValueError(f'ABI operation {opcode} is unavailable to the sequencer')
    addr, data = _uint32(addr), _uint32(data)
    if addr & 3 or (opcode != Op.WRITE and (addr or data)):
        raise ValueError('WRITE requires an aligned address; other commands require zero fields')
    return _CMD | opcode, addr, data


# Exactly one FIFO load. Data is committed separately through the normal input window.
SINGLE_FRAME = (*cmd(Op.START), WAIT, *cmd(Op.ACK), END)


def wblk(addr: int, words: Iterable[int]) -> tuple[int, ...]:
    """Encode consecutive ABI WRITEs, including model, Rice, or activation data."""
    addr = _uint32(addr)
    payload = tuple(map(_uint32, words))
    _check_block(addr, len(payload))
    return (_WBLK | len(payload), addr, *payload)


def _check_block(addr: int, count: int) -> None:
    if not 1 <= count <= 0xFFFF:
        raise ValueError('WBLK requires 1 to 65535 words')
    if addr & 3 or addr + (count - 1) * 4 > _UINT32_MAX:
        raise ValueError('WBLK address must be aligned and the block cannot wrap')


def _checked_program(words: Iterable[int]) -> tuple[int, ...]:
    program = tuple(map(_uint32, words))
    offset = 0
    needs_wait = False
    while offset < len(program):
        header = program[offset]
        offset += 1
        if needs_wait:
            if header != WAIT:
                raise ValueError(f'START must be followed by WAIT at word {offset - 1}')
            needs_wait = False
            continue
        if header == END:
            if offset == len(program):
                return program
            raise ValueError('words follow END')
        if header == WAIT:
            raise ValueError(f'WAIT without START at word {offset - 1}')
        if header & 0xFFFFFF00 == _CMD and offset + 2 <= len(program):
            opcode = header & 0xFF
            cmd(opcode, program[offset], program[offset + 1])
            needs_wait = opcode == Op.START
            offset += 2
            continue
        if header & 0xFFFF0000 == _WBLK and offset < len(program):
            count = header & 0xFFFF
            _check_block(program[offset], count)
            if offset + 1 + count <= len(program):
                offset += 1 + count
                continue
        raise ValueError(f'invalid or truncated command at word {offset - 1} (0x{header:08x})')
    if needs_wait:
        raise ValueError('START must be followed by WAIT')
    raise ValueError('segment is missing END')


@dataclass(frozen=True)
class SequencerStatus:
    free_slots: int
    busy: bool
    done: bool
    faulted: bool
    error_code: int
    word_count: int

    @classmethod
    def decode(cls, word: int) -> SequencerStatus:
        free_slots = word & 0xF
        if free_slots > FIFO_DEPTH:
            raise RuntimeError(f'invalid sequencer FIFO free count {free_slots}')
        return cls(free_slots, bool(word & 0x10), bool(word & 0x20),
                   bool(word & 0x40), (word >> 8) & 0x1F, (word >> 16) & 0xFFFF)


class SequencerFault(RuntimeError):
    def __init__(self, status: SequencerStatus):
        self.status = status
        error = ERRORS.get(status.error_code, 'unknown')
        super().__init__(f'sequencer fault {status.error_code} ({error}), '
                         f'consumed-word counter {status.word_count}; '
                         'inspect state before explicitly clearing or resetting')


class Sequencer:
    """Single-producer client. Use one transport and submit one segment at a time."""

    def __init__(self, transport):
        self.transport = transport
        signature = transport.exchange(Op.READ, SEQ_ID, 0)
        if signature != SEQ_SIGNATURE:
            raise RuntimeError(f'expected sequencer signature 0x{SEQ_SIGNATURE:08x}, got 0x{signature:08x}')

    def status(self) -> SequencerStatus:
        return SequencerStatus.decode(self.transport.exchange(Op.READ, SEQ_STATUS, 0))

    def clear(self) -> None:
        """Discard idle sequencer state explicitly, without changing NPU state."""
        self.transport.exchange(Op.WRITE, SEQ_CONTROL, CLEAR)

    def _push(self, words: tuple[int, ...], burst: bool) -> None:
        # The first WRITE seeds the transport's auto-increment address. The
        # following seven addresses at most are aliases of the same FIFO port.
        self.transport.exchange(Op.WRITE, SEQ_PUSH, words[0])
        burst_write = getattr(self.transport, 'burst_write', None)
        if burst and burst_write is not None and len(words) > 1:
            burst_write(words[1:])
        else:
            for index, word in enumerate(words[1:], 1):
                self.transport.exchange(Op.WRITE, SEQ_PUSH + 4 * index, word)

    def run(self, words: Iterable[int], *, timeout: float = 30.0,
            poll_interval: float = 0.001, burst: bool = False,
            batch_refills: bool = False) -> SequencerStatus:
        """Pre-fill, start, and refill within the available FIFO credits.

        With Fast-Stream, batch_refills combines each refill and the next
        credit check without speculating about space in the FIFO.
        Transport errors or a host deadline can leave a partially executed
        segment. Inspect status and recover explicitly before sending more.
        The transport can impose a separate, per-I/O timeout.
        """
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('timeout must be positive and finite')
        if not math.isfinite(poll_interval) or poll_interval < 0:
            raise ValueError('poll_interval must be nonnegative and finite')
        if batch_refills and not (burst and getattr(self.transport, 'fast', False)
                                  and hasattr(self.transport, 'refill_sequencer')):
            raise ValueError('batch_refills requires Fast-Stream and burst=True')
        program = _checked_program(words)
        deadline = time.monotonic() + timeout

        def check_deadline() -> None:
            if time.monotonic() >= deadline:
                raise TimeoutError('sequencer host deadline expired; inspect status before retrying')

        status = self.status()
        if status.faulted:
            raise SequencerFault(status)
        if status.busy:
            raise RuntimeError('sequencer is already running')
        if status.done or status.free_slots != FIFO_DEPTH:
            raise RuntimeError('sequencer contains prior state; clear it explicitly before submitting')

        # An empty FIFO cannot run until its first word is present. Fill it
        # once before GO, then never send more than a fresh credit report.
        offset = min(FIFO_DEPTH, len(program))
        check_deadline()
        invalidate = getattr(self.transport, '_invalidate_residency', None)
        if invalidate is not None:
            # A sequenced MODEL_BEGIN bypasses the MPSSE layer's normal cache
            # invalidation when it changes the controller's I/O geometry.
            invalidate()
        self._push(program[:offset], burst)
        check_deadline()
        self.transport.exchange(Op.WRITE, SEQ_CONTROL, GO)

        refill_status = None
        while True:
            check_deadline()
            status = self.status() if refill_status is None else refill_status
            refill_status = None
            if status.faulted:
                raise SequencerFault(status)
            if status.done and offset == len(program):
                return status
            if not status.busy:
                raise RuntimeError('sequencer stopped before the entire segment completed')
            if offset < len(program) and status.free_slots:
                next_offset = min(len(program), offset + status.free_slots)
                check_deadline()
                try:
                    group = program[offset:next_offset]
                    if batch_refills:
                        refill_status = SequencerStatus.decode(self.transport.refill_sequencer(group))
                    else:
                        self._push(group, burst)
                except (RuntimeError, OSError) as transfer_error:
                    # A core fault can close the FIFO during a credited batch.
                    # Read the fault if available, without retrying any word.
                    try:
                        current = self.status()
                    except (RuntimeError, OSError):
                        raise transfer_error from None
                    if current.faulted:
                        raise SequencerFault(current) from transfer_error
                    raise
                offset = next_offset
            elif poll_interval:
                time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('action', choices=('run', 'status', 'clear'))
    parser.add_argument('--program', type=Path,
                        help='JSON array of unsigned word values or quoted hex strings')
    parser.add_argument('--backend', choices=('openocd', 'mpsse'), default='openocd')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=6666)
    parser.add_argument('--ftdi-url', default='ftdi://ftdi:232h/1')
    parser.add_argument('--tck-khz', type=int, default=1000)
    parser.add_argument('--timeout', type=float, default=30.0, help='segment deadline in seconds')
    parser.add_argument('--burst', action='store_true', help='use JTAG burst writes to fill credited slots')
    parser.add_argument('--fast', action='store_true', help='use MPSSE Fast-Stream instead of JTAG burst scans')
    args = parser.parse_args()
    if (args.action == 'run') != (args.program is not None):
        parser.error('--program is required for run and only applies to run')
    if args.fast and args.backend != 'mpsse':
        parser.error('--fast requires --backend mpsse')

    words = None
    if args.program is not None:
        values = json.loads(args.program.read_text(encoding='utf-8'))
        if not isinstance(values, list):
            parser.error('--program must contain a JSON array')
        words = [int(value, 0) if isinstance(value, str) else value for value in values]
    transport, close = create_transport(args.backend, host=args.host, port=args.port,
                                        ftdi_url=args.ftdi_url, tck_khz=args.tck_khz, fast=args.fast)
    try:
        seq = Sequencer(transport)
        if args.action == 'run':
            status = seq.run(words, timeout=args.timeout, burst=args.burst)
        else:
            if args.action == 'clear':
                seq.clear()
            status = seq.status()
        print(json.dumps(asdict(status)))
    finally:
        close()


if __name__ == '__main__':
    main()
