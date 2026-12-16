#!/usr/bin/env python3
"""End-to-end RTL verification of SKIP_AND_WRITE (0x38000) and INPUT_RING (0x8c).

Runs real compiled Conv2D (sparse video delta stream) and Conv1D (circular
sliding-window audio stream) models through the real host API (nocpu_jtag.Npu)
on the full my_soc_top RTL in both native and JTAG modes.
"""
from __future__ import annotations

import argparse
import random
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'software/host'))
from npu_program import ABI, compile_model, encode_tensor, reference  # noqa: E402
from nocpu_jtag import Npu, Op  # noqa: E402
import delta_stream  # noqa: E402


class TraceRecorder:
    """Host transport that records commands into tb_npu_program.sv trace format."""

    def __init__(self):
        self.rows = []
        self.regs = {
            0: ABI, 0x50: 16384, 0x54: 8192, 0x58: (8 << 16) | 8,
            0x5c: 1024, 0x60: 128, 0x6c: 0x0f200404,
            0x78: 0, 0x7c: 0, 0x80: 0x0f, 0x8c: 0,
        }
        self.memory = {}
        self.started = False
        self.burst_addr = 0

    def expect(self, addr, nbytes):
        chunk = bytes(self.memory.get(addr + i, 0) for i in range(nbytes))
        known = [addr + i in self.memory for i in range(nbytes)]
        mask = sum(0xff << (8 * i) for i, k in enumerate(known) if k)
        return int.from_bytes(chunk.ljust(4, b'\0'), 'little'), mask

    def raw(self, op, addr=0, data=0, error=0, mask=0, value=0):
        self.rows.append(
            f'{int(op):02x} {addr:08x} {int(data) & 0xffffffff:08x} '
            f'{error:02x} {mask:08x} {value:08x}'
        )

    def exchange(self, op, addr=0, data=0):
        value = 0
        mask = 0xffffffff
        if op == Op.MODEL_BEGIN:
            self.regs[0x78] = 0
            self.regs[0x7c] = 0
            self.regs[0x8c] = 0
        if op == Op.WRITE and addr < 0x10000:
            self.regs[addr] = data
        if op == Op.START:
            self.started = True
            value = 1
            mask = 0
        if op == Op.READ:
            if addr == 4:
                if self.started:
                    self.rows.append('f0 0 0 0 0 0')
                    value = 10
                    mask = 0x49
                else:
                    value = 2
                    mask = 0
            elif 0x20000 <= addr < 0x24000:
                value, mask = self.expect(addr - 0x20000, 4)
            else:
                value = self.regs.get(addr, 0)
        if op == Op.ACK:
            self.started = False
        if op in (Op.READ, Op.WRITE):
            self.burst_addr = addr + 4
        self.raw(op, addr, data, 0, mask, value)
        return value

    def burst_write(self, words):
        for w in words:
            self.rows.append(f'80 {self.burst_addr:08x} {w & 0xffffffff:08x} 00 00000000 00000000')
            self.burst_addr += 4

    def burst_read(self, count):
        values = []
        for _ in range(count):
            value, mask = self.expect(self.burst_addr - 0x20000, 4)
            self.rows.append(f'81 {self.burst_addr:08x} 0 00 {mask:08x} {value:08x}')
            self.burst_addr += 4
            values.append(value)
        return values


def make_conv_model(h, w, c, kh, kw, seed):
    rng = random.Random(seed)
    weights = [rng.randint(-7, 7) for _ in range(kh * kw * c * c)]
    bias = [rng.randint(-32, 32) for _ in range(c)]
    return dict(
        input=dict(name='x', shape=[h, w, c], dtype='i4'),
        nodes=[
            dict(
                op='Conv',
                input='x',
                output='y32',
                channels=c,
                kernel=[kh, kw],
                stride=[1, 1],
                pads=[kh // 2, kw // 2, kh // 2, kw // 2],
                weights=weights,
                bias=bias,
            ),
            dict(
                op='Requant',
                input='y32',
                output='y',
                multiplier=[0x5000] * c,
                shift=[-5] * c,
                dtype='u4',
            ),
        ],
    )


def set_expected_output(rec: TraceRecorder, pkg, raw_input: bytes):
    out_vals = reference(pkg.model, unpack_i4(raw_input, pkg.manifest['input_elements']))['y']
    out_bytes = encode_tensor(out_vals, pkg.manifest['output_dtype'])
    out_base = pkg.manifest['output_base']
    rec.memory = {out_base + i: b for i, b in enumerate(out_bytes)}
    return out_bytes


def unpack_i4(raw: bytes, count: int) -> list[int]:
    vals = []
    for i in range(count):
        n = (raw[i >> 1] >> (4 * (i & 1))) & 0xF
        vals.append(n - 16 if n >= 8 else n)
    return vals


def build_video_delta_trace():
    model = make_conv_model(h=8, w=8, c=8, kh=3, kw=3, seed=101)
    # Place output after input so input remains intact across frames.
    pkg = compile_model(model, placement={'x': 0, 'y': 256})
    pkg.model = model
    rec = TraceRecorder()
    npu = Npu(rec)
    npu.load_model(pkg)

    rng = random.Random(202)
    f0 = bytes(rng.getrandbits(8) for _ in range(256))
    set_expected_output(rec, pkg, f0)
    npu.infer_delta(f0)

    # Frame 1: two scattered 16-byte patches (~12.5% changed)
    f1 = bytearray(f0)
    for i in range(16):
        f1[20 + i] ^= 0x35
        f1[180 + i] ^= 0x5A
    f1 = bytes(f1)
    set_expected_output(rec, pkg, f1)
    npu.infer_delta(f1, prev_frame=f0)
    stats1 = dict(npu.last_delta_stats)

    # Frame 2: single 4-byte patch (~1.6% changed)
    f2 = bytearray(f1)
    f2[100:104] = b'\x12\x34\x56\x78'
    f2 = bytes(f2)
    set_expected_output(rec, pkg, f2)
    npu.infer_delta(f2, prev_frame=f1)
    stats2 = dict(npu.last_delta_stats)

    # Frame 3: identical frame (0% changed -> 1-word no-op delta)
    set_expected_output(rec, pkg, f2)
    npu.infer_delta(f2, prev_frame=f2)
    stats3 = dict(npu.last_delta_stats)

    return rec.rows, (stats1, stats2, stats3)


def build_audio_ring_trace():
    # 1D temporal conv: H=1, W=8 time steps, C=8 channels (4 bytes per time step = 32 bytes total)
    model = make_conv_model(h=1, w=8, c=8, kh=1, kw=3, seed=303)
    pkg = compile_model(model, placement={'x': 0, 'y': 32})
    pkg.model = model
    rec = TraceRecorder()
    npu = Npu(rec)
    npu.load_model(pkg)

    rng = random.Random(404)
    cols = [bytes(rng.getrandbits(8) for _ in range(4)) for _ in range(8)]
    ring = delta_stream.RingInputStream(input_bytes=32, col_bytes=4)
    init_off, init_window = ring.initial_frame(b''.join(cols))
    npu.set_input_ring(init_off)
    set_expected_output(rec, pkg, init_window)
    npu.infer(init_window)

    # Slide 10 new columns (wraps around the 8-column ring more than once)
    for step in range(10):
        new_col = bytes(rng.getrandbits(8) for _ in range(4))
        cols = cols[1:] + [new_col]
        logical_window = b''.join(cols)
        set_expected_output(rec, pkg, logical_window)
        npu.infer_ring_step(ring, new_col)

    return rec.rows


def build_negative_trace():
    model = make_conv_model(h=1, w=8, c=8, kh=1, kw=3, seed=505)
    pkg = compile_model(model, placement={'x': 0, 'y': 32})
    rec = TraceRecorder()
    npu = Npu(rec)
    npu.load_model(pkg)

    # Feature register check: bits 0..3 set
    rec.raw(Op.READ, 0x80, 0, 0, 0xffffffff, 0x0000000f)
    # INPUT_RING unaligned (error 8) and >= input_bytes (error 8)
    rec.raw(Op.WRITE, 0x8C, 2, 8, 0, 0)
    rec.raw(Op.WRITE, 0x8C, 32, 8, 0, 0)
    # Valid ring write + readback
    rec.raw(Op.WRITE, 0x8C, 8, 0, 0, 0)
    rec.raw(Op.READ, 0x8C, 0, 0, 0xffffffff, 8)
    rec.raw(Op.WRITE, 0x8C, 0, 0, 0, 0)

    # Delta out-of-bounds header (skip=9 words > 8 words -> error 7)
    rec.raw(Op.INPUT_BEGIN, 0, 0, 0, 0, 0)
    rec.raw(Op.WRITE, 0x38000, (9 << 16) | 0, 7, 0, 0)
    # Truncated run: header says run=2, only 1 data word written -> commit returns error 7
    rec.raw(Op.WRITE, 0x38000, (0 << 16) | 2, 0, 0, 0)
    rec.raw(Op.WRITE, 0x38004, 0x11223344, 0, 0, 0)
    # Mixing plain 0x20000 write while delta_active -> error 6
    rec.raw(Op.WRITE, 0x20000, 0x55667788, 6, 0, 0)
    rec.raw(Op.INPUT_COMMIT, 0, 0, 7, 0, 0)
    # Finish second data word -> commit succeeds
    rec.raw(Op.WRITE, 0x38008, 0x55667788, 0, 0, 0)
    rec.raw(Op.INPUT_COMMIT, 0, 0, 0, 0, 0)
    return rec.rows


def run_cmd(cmd, cwd=ROOT):
    proc = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f'Command failed: {cmd}\n{proc.stdout}\n{proc.stderr}')
    return proc.stdout + proc.stderr


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-jtag', action='store_true')
    args = ap.parse_args()

    sources = [line.strip() for line in (ROOT / 'hardware/soc/sim/filelists/chipdesign_nocpu.f').read_text().splitlines()
               if line.strip() and not line.strip().startswith('+')]

    video_rows, video_stats = build_video_delta_trace()
    audio_rows = build_audio_ring_trace()
    neg_rows = build_negative_trace()
    traces = {'video_delta': video_rows, 'audio_ring': audio_rows, 'negative': neg_rows}

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        for jtag in ([False] if args.no_jtag else [False, True]):
            vvp = tmp_path / f'tb_{int(jtag)}.vvp'
            run_cmd(['iverilog', '-g2012', '-s', 'tb_npu_program', '-o', str(vvp),
                     *(['-DJTAG_TEST'] if jtag else []), *sources,
                     'hardware/soc/sim/tb/tb_npu_program.sv'])
            for name, rows in traces.items():
                trace_file = tmp_path / f'{name}.txt'
                trace_file.write_text('\n'.join(rows) + '\n')
                out = run_cmd(['vvp', str(vvp), f'+TRACE={trace_file}'])
                if 'PASS program' not in out:
                    raise RuntimeError(f'{name} jtag={jtag} did not PASS:\n{out}')
                print(f'PASS {name} jtag={int(jtag)} ({len(rows)} commands)')

    print('Video delta savings:', [f"{s['wire_bytes']}/{s['raw_bytes']}B ({s['savings_ratio']*100:.1f}%)" for s in video_stats])
    print('ALL DELTA & RING RTL TESTS PASSED')


if __name__ == '__main__':
    main()
