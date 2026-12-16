#!/usr/bin/env python3
"""Resident-activation extension (SCRATCH_BASE 0x78, HOST_SPAN 0x7c, feature bit 0 at 0x80).

Runs multi-program chains on the RTL through the real host API (nocpu_jtag.Npu):
activations produced by one job stay in SRAM and are consumed by later jobs whose
MODEL_COMMIT validation and model loads must not disturb them. Every read-back is
compared with the logical reference of the *whole* unsplit model. Also checks the
CSR rules, the legacy defaults after MODEL_BEGIN, and that JTAG and native command
paths agree.

Usage: python hardware/npu/scripts/test_resident_activations.py [--output build/resident_activations] [--no-jtag]
"""
from __future__ import annotations

import argparse
import json
import random
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'software/host'))
from npu_program import ABI, compile_model, reference, encode_tensor  # noqa: E402
from nocpu_jtag import Npu, Op  # noqa: E402


class ChainRecorder:
    """Transport that records the host's commands as a testbench trace.

    Expected values for activation reads come from `memory` (byte offset -> byte),
    which the test fills from the logical reference before each read-back."""

    def __init__(self):
        self.rows = []
        self.regs = {0: ABI, 0x50: 16384, 0x54: 8192, 0x58: (8 << 16) | 8, 0x5c: 1024, 0x60: 128,
                     0x6c: 0x0f200404, 0x78: 0, 0x7c: 0, 0x80: 3}
        self.memory = {}
        self.started = False
        self.burst_addr = 0

    def expect(self, addr, nbytes):
        chunk = bytes(self.memory.get(addr + i, 0) for i in range(nbytes))
        known = [addr + i in self.memory for i in range(nbytes)]
        mask = sum(0xff << (8 * i) for i, k in enumerate(known) if k)
        return int.from_bytes(chunk.ljust(4, b'\0'), 'little'), mask

    def raw(self, op, addr=0, data=0, error=0, mask=0, value=0):
        self.rows.append(f'{int(op):02x} {addr:08x} {int(data) & 0xffffffff:08x} {error:02x} {mask:08x} {value:08x}')

    def exchange(self, op, addr=0, data=0):
        value = 0; mask = 0xffffffff
        if op == Op.MODEL_BEGIN:
            self.regs[0x78] = 0; self.regs[0x7c] = 0
        if op == Op.WRITE and addr < 0x10000:
            self.regs[addr] = data
        if op == Op.START:
            self.started = True; value = 1; mask = 0
        if op == Op.READ:
            if addr == 4:
                if self.started:
                    self.rows.append('f0 0 0 0 0 0'); value = 10; mask = 0x49
                else:
                    value = 2; mask = 0
            elif 0x20000 <= addr < 0x24000:
                value, mask = self.expect(addr - 0x20000, 4)
            else:
                value = self.regs.get(addr, 0)
                if addr == 0x80:  # higher bits are independent extensions
                    mask = 3
        if op == Op.ACK:
            self.started = False
        if op in (Op.READ, Op.WRITE):
            self.burst_addr = addr + 4
        self.raw(op, addr, data, 0, mask, value)
        return value

    def burst_write(self, words):
        for w in words:
            self.rows.append(f'80 {self.burst_addr:08x} {w & 0xffffffff:08x} 00 00000000 00000000'); self.burst_addr += 4

    def burst_read(self, count):
        values = []
        for _ in range(count):
            value, mask = self.expect(self.burst_addr - 0x20000, 4)
            self.rows.append(f'81 {self.burst_addr:08x} 0 00 {mask:08x} {value:08x}'); self.burst_addr += 4
            values.append(value)
        return values


def run(cmd, log):
    p = subprocess.run([str(c) for c in cmd], cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=900)
    log.write_text(p.stdout)
    if p.returncode or 'FATAL' in p.stdout:
        raise RuntimeError(f'{cmd[0]} failed, see {log}\n{p.stdout[-3000:]}')
    return p.stdout


# ----------------------------------------------------------------------------- models

def conv(r, src, dst, cin, cout, k=3, stride=1):
    return dict(op='Conv', input=src, output=dst, channels=cout, kernel=k, stride=stride, pads=[k // 2] * 4,
                weights=[r.randrange(-8, 8) for _ in range(k * k * cin * cout)], bias=[r.randrange(-60, 61) for _ in range(cout)])


def rq(src, dst, c, dtype='i4', shift=-5):
    return dict(op='Requant', input=src, output=dst, multiplier=[0x5000] * c, shift=[shift] * c, dtype=dtype)


def residual_block_chain(seed=11, h=8, w=8, c=8):
    """Whole model: stem -> residual block (skip = stem output) -> GAP -> FC, split in four jobs."""
    r = random.Random(seed)
    nodes = [conv(r, 'x', 's32', 4, c), rq('s32', 's', c, 'u4'),
             conv(r, 's', 'a32', c, c), rq('a32', 'a', c, 'u4'),
             conv(r, 'a', 'b32', c, c), rq('b32', 'b', c, 'i4'),
             dict(op='Add', input='s', input2='b', output='y32', weights=[60, 110]), rq('y32', 'y', c, 'u4', shift=-7),
             dict(op='AvgPool', input='y', output='g32', kernel=[h, w], stride=[h, w]), rq('g32', 'g', c, 'u4', shift=-6),
             dict(op='FC', input='g', output='logits', channels=5, weights=[r.randrange(-8, 8) for _ in range(c * 5)],
                  bias=[r.randrange(-60, 61) for _ in range(5)])]
    full = dict(input=dict(name='x', shape=[h, w, 4]), nodes=nodes)
    frame = [r.randrange(-8, 8) for _ in range(h * w * 4)]
    shapes = {'x': [h, w, 4], 's': [h, w, c], 'a': [h, w, c], 'b': [h, w, c], 'y': [h, w, c], 'g': [1, 1, c]}
    dtypes = {'x': 'i4', 's': 'u4', 'a': 'u4', 'b': 'i4', 'y': 'u4', 'g': 'u4'}

    def decl(name):
        return dict(name=name, shape=shapes[name], dtype=dtypes[name])

    T = h * w * c // 2              # one c-channel nibble tensor in bytes
    # Global placement: stem output s survives two jobs as the residual skip.
    P = {'x': 4 * T, 's': 0, 'a': T, 'y': 3 * T}   # b (job 2 temp) is first-fit at 2T
    jobs = [
        # job 0: host writes x, stem -> s stays resident (s is the final output)
        dict(model=dict(input=decl('x'), nodes=nodes[0:2]), placement={'x': P['x'], 's': P['s']}, writes=['x'], check=['s']),
        # job 1: resident s -> conv -> a; s must persist for the residual Add
        dict(model=dict(input=decl('s'), nodes=nodes[2:4]), placement={'s': P['s'], 'a': P['a']}, persist={'s'}, writes=[], check=['a']),
        # job 2: two resident tensors (a as input, s declared resident) -> conv, Add -> y
        dict(model=dict(input=decl('a'), resident=[decl('s')], nodes=nodes[4:8]),
             placement={'a': P['a'], 's': P['s'], 'y': P['y']}, writes=[], check=['y']),
        # job 3: resident y -> GAP -> FC logits; read by the host
        dict(model=dict(input=decl('y'), nodes=nodes[8:]), placement={'y': P['y']}, writes=[], check=['logits']),
    ]
    return full, frame, jobs


# ----------------------------------------------------------------------------- tests

def chain_trace(full, frame, jobs, out: Path, *, rice='auto', resident=True, check_intermediates=True):
    logical = reference(full, frame)
    rec = ChainRecorder()
    npu = Npu(rec)
    assert npu.features() & 1
    summary = []
    host_values = {'x': frame}
    for i, job in enumerate(jobs):
        pkg = compile_model(job['model'], placement=job['placement'], persist=job.get('persist', ()))
        pkg.save(out / f'job{i}')
        m = pkg.manifest
        load = npu.load_model(pkg, rice=rice)
        writes = []
        inputs = [job['model']['input']['name'], *(t['name'] for t in job['model'].get('resident', []))]
        for name in (job['writes'] if resident else inputs):
            payload = encode_tensor(host_values[name], m['tensors'][name]['dtype'])
            writes.append((m['tensors'][name]['base'] - m['input_base'], payload))
        reads = []
        checked = job['check'] if check_intermediates or not resident or i == len(jobs) - 1 else []
        for name in checked:
            t = m['tensors'][name]
            payload = encode_tensor(logical[name], t['dtype'])
            for k, b in enumerate(payload):
                rec.memory[t['base'] + k] = b
            reads.append((t['base'], len(payload)))
        got = npu.run_resident(writes=writes, reads=reads)
        for (base, n), data in zip(reads, got):
            assert data == bytes(rec.memory[base + k] for k in range(n))
        for name in checked:
            # The recorder supplies the golden bytes for trace construction. RTL checks
            # each actual read before the same bytes are re-uploaded in a later job.
            host_values[name] = logical[name]
        rec.raw(Op.READ, 0x38)
        summary.append(dict(job=i, ops=m['op_count'], model_bytes=m['model_bytes'], **load,
                            input_span=(m['input_base'], m['input_bytes']),
                            host_bytes=sum((len(p) + 3) // 4 * 4 for _, p in writes),
                            read_bytes=sum((n + 3) // 4 * 4 for _, n in reads), scratch=m['scratch_base'],
                            resident=m.get('resident', {}), checked=checked))
    return rec, summary


def csr_trace():
    """CSR rules and legacy defaults (expected errors are encoded in the trace)."""
    r = ChainRecorder()
    raw = r.raw
    model = dict(input=dict(name='x', shape=[2, 2, 8]), nodes=[dict(op='ReLU', input='x', output='y')])
    pkg = compile_model(model)
    m = pkg.manifest
    raw(1, 0x80, mask=1, value=1)                            # feature bit 0
    raw(1, 0x78, value=0); raw(1, 0x7c, value=0)
    raw(2, 0x78, 0, error=5)                                 # SCRATCH_BASE outside model config
    raw(Op.MODEL_BEGIN)
    for reg, key in zip(range(0x10, 0x28, 4), ('model_bytes', 'op_count', 'input_base', 'input_bytes', 'output_base', 'output_bytes')):
        raw(2, reg, m[key])
    raw(2, 0x64, 0)
    raw(2, 0x78, 2, error=8)                                 # unaligned
    raw(2, 0x78, 0x10000, error=8)                           # > 16 bits
    usable = 16384 - m['model_bytes']
    raw(2, 0x78, usable - 4)                                 # accepted now; record table 8 B does not fit
    raw(1, 0x78, value=usable - 4)
    # the configuration is now invalid: model data is refused at the first word
    # (order error) and MODEL_COMMIT reports the incomplete model
    raw(2, 0x10000, int.from_bytes(pkg.image[0:4], 'little'), error=6)
    raw(Op.MODEL_COMMIT, error=7)
    raw(Op.MODEL_BEGIN)
    raw(1, 0x78, value=0)                                    # MODEL_BEGIN restores the legacy scratch
    for reg, key in zip(range(0x10, 0x28, 4), ('model_bytes', 'op_count', 'input_base', 'input_bytes', 'output_base', 'output_bytes')):
        raw(2, reg, m[key])
    raw(2, 0x64, 0)
    raw(2, 0x78, 64)
    for o in range(0, len(pkg.image), 4):
        raw(2, 0x10000 + o, int.from_bytes(pkg.image[o:o + 4], 'little'))
    raw(Op.MODEL_COMMIT)
    raw(2, 0x7c, 0x00010000, error=8)                        # bytes without the enable bit
    raw(2, 0x7c, (1 << 31) | (m['input_bytes'] << 16) | 4)   # offset + bytes exceed the span
    raw(Op.INPUT_BEGIN, error=8)
    raw(2, 0x7c, (1 << 31) | (4 << 16) | 4)                  # write only bytes [4, 8) of the span
    raw(Op.INPUT_BEGIN)
    raw(2, 0x20000 + m['input_base'], 0x11111111, error=6)   # outside the host region -> order error
    raw(2, 0x20000 + m['input_base'] + 4, 0x76543210)
    raw(Op.INPUT_COMMIT)
    raw(2, 0x7c, 0, error=0)                                 # back to legacy (whole span)
    raw(Op.INPUT_BEGIN)
    raw(Op.INPUT_COMMIT, error=7)                            # legacy needs the full input
    raw(Op.RESET)
    raw(1, 0x7c, value=0)
    return r


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--output', type=Path, default=ROOT / 'build/resident_activations')
    ap.add_argument('--no-jtag', action='store_true')
    ap.add_argument('--matrix', action='store_true', help='compare Rice and activation residency independently')
    args = ap.parse_args()
    out = args.output.resolve(); out.mkdir(parents=True, exist_ok=True)
    sources = (ROOT / 'hardware/soc/sim/filelists/chipdesign_nocpu.f').read_text().splitlines()

    full, frame, jobs = residual_block_chain()
    rec, summary = chain_trace(full, frame, jobs, out)
    traces = {'chain': rec.rows, 'csr': csr_trace().rows}

    # second chain: a different seed and larger tensors (16x16x8 = 1 KiB each)
    full2, frame2, jobs2 = residual_block_chain(seed=23, h=16, w=16, c=8)
    rec2, summary2 = chain_trace(full2, frame2, jobs2, out / 'chain16')
    traces['chain16'] = rec2.rows

    matrix = {}
    if args.matrix:
        for rice in (False, True):
            for resident in (False, True):
                name = f'rice{int(rice)}_resident{int(resident)}'
                rec, loads = chain_trace(full, frame, jobs, out / name, rice=rice, resident=resident,
                                         check_intermediates=False)
                assert all(row['rice_used'] == rice for row in loads)
                traces[name] = rec.rows
                matrix[name] = dict(model_image_bytes=sum(row['image_bytes'] for row in loads),
                                    model_payload_bytes=sum(row['payload_bytes'] for row in loads),
                                    activation_write_bytes=sum(row['host_bytes'] for row in loads),
                                    activation_read_bytes=sum(row['read_bytes'] for row in loads),
                                    # f0 is a testbench barrier, not a mailbox command.
                                    commands=sum(line.split()[0] != 'f0' for line in rec.rows), rtl={})

    variants = [False] if args.no_jtag else [False, True]
    for jtag in variants:
        image = out / f'tb_{int(jtag)}.vvp'
        run(['iverilog', '-g2012', '-s', 'tb_npu_program', '-o', image, *(['-DJTAG_TEST'] if jtag else []), *sources,
             'hardware/soc/sim/tb/tb_npu_program.sv'], out / f'compile_{int(jtag)}.log')
        for name, rows in traces.items():
            trace = out / f'{name}.txt'; trace.write_text('\n'.join(rows) + '\n')
            log = run(['vvp', image, f'+TRACE={trace.relative_to(ROOT).as_posix()}'], out / f'{name}_j{int(jtag)}.log')
            if 'PASS program' not in log:
                raise RuntimeError(f'{name} jtag={jtag}: no PASS line')
            if name in matrix:
                cycles = [int(value) for value in re.findall(r'METRIC reg=00000038 value=(\d+)', log)]
                if len(cycles) != len(jobs) or not all(cycles):
                    raise RuntimeError(f'{name} jtag={jtag}: missing job cycle counters')
                matrix[name]['rtl']['jtag' if jtag else 'native'] = dict(bit_exact=True, npu_cycles=sum(cycles))
            print(f'PASS resident {name} jtag={int(jtag)} ({len(rows)} commands)')
    if matrix:
        (out / 'matrix.json').write_text(json.dumps(matrix, indent=2) + '\n')
    for s in summary + summary2:
        print('  job', s)
    # compile-time protection: the scratch may not land on resident data
    try:
        compile_model(jobs[2]['model'], placement=jobs[2]['placement'], scratch_base=0)
    except ValueError as e:
        print('PASS compiler rejects scratch over resident data:', e)
    else:
        raise RuntimeError('compiler accepted a scratch range over resident data')
    print('ALL RESIDENT ACTIVATION TESTS PASSED')


if __name__ == '__main__':
    main()
