#!/usr/bin/env python3
"""Rice-coded model load (feature bit 1, window 0x30000, status 0x84).

1. Software: encoder/decoder round trip on every regression fixture, synthetic
   ResNet-like layers and, when present, the compiled public ResNet-20 programs;
   the decoder's error rules on corrupted streams.
2. RTL: models are loaded through the real host API (Npu.load_model(rice=True)),
   then inferred and compared with the integer reference, on the native command
   port and over JTAG. A CSR/error trace covers invalid streams, mixing the plain
   and coded windows, reordered words, configuration after the first coded word,
   extra words and the RESET/MODEL_BEGIN clear.

Usage: python hardware/npu/scripts/test_rice_codec.py [--output build/rice_codec] [--no-jtag]
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'software/host'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from npu_program import compile_model, reference, encode_tensor, Package  # noqa: E402
from nocpu_jtag import Npu, Op  # noqa: E402
import rice_codec  # noqa: E402
from rice_codec import encode_image, decode_stream, RiceError  # noqa: E402
from run_program_regression import fixtures  # noqa: E402
from test_resident_activations import ChainRecorder, run  # noqa: E402

RESNET_PROGRAMS = ROOT / 'build/resnet20_public_vc707/tiled_plan/programs'


def laplace_int4(r, n, scale=1.6):
    """Signed INT4 weights with a QAT-like peaked distribution."""
    out = []
    for _ in range(n):
        v = round(r.expovariate(1 / scale)) * (1 if r.random() < 0.5 else -1)
        out.append(max(-8, min(7, v)))
    return out


def resnet_like(seed, h=4, w=4, cin=32, cout=32):
    r = random.Random(seed)
    nodes = [dict(op='Conv', input='x', output='a', channels=cout, kernel=3, pads=[1] * 4,
                  weights=laplace_int4(r, 9 * cin * cout), bias=[r.randrange(-80, 81) for _ in range(cout)]),
             dict(op='Requant', input='a', output='b', multiplier=[0x5000] * cout, shift=[-7] * cout, dtype='u4'),
             dict(op='FC', input='b', output='y', channels=10, weights=laplace_int4(r, h * w * cout * 10),
                  bias=[r.randrange(-80, 81) for _ in range(10)])]
    model = dict(input=dict(name='x', shape=[h, w, cin], dtype='u4'), nodes=nodes)
    return model, [r.randrange(0, 16) for _ in range(h * w * cin)]


def software_checks():
    rows = []
    for name, model, _ in fixtures():
        pkg = compile_model(model)
        words, st = encode_image(pkg.image, pkg.manifest['op_count'])
        assert decode_stream(words, len(pkg.image)) == pkg.image, name
        rows.append((name, st))
    for seed in range(3):
        model, _ = resnet_like(seed)
        pkg = compile_model(model)
        words, st = encode_image(pkg.image, pkg.manifest['op_count'])
        assert decode_stream(words, len(pkg.image)) == pkg.image
        rows.append((f'resnet_like{seed}', st))
    r = random.Random(5)
    for n in (4, 8, 64, 1024, 8192):           # arbitrary images, op_count clipped to what fits
        image = bytes(r.randrange(256) for _ in range(n))
        words, st = encode_image(image, 0)
        assert decode_stream(words, n) == image
    if RESNET_PROGRAMS.is_dir():
        tr = ts = 0
        for p in sorted(RESNET_PROGRAMS.iterdir()):
            pkg = Package.load(p)
            words, st = encode_image(pkg.image, pkg.manifest['op_count'])
            assert decode_stream(words, len(pkg.image)) == pkg.image, p.name
            tr += st['raw_bytes']; ts += st['stream_bytes']
        rows.append(('resnet20_public (all programs)', dict(raw_bytes=tr, stream_bytes=ts, ratio=tr / ts, segments=0)))
    # decoder error rules
    pkg = compile_model(resnet_like(9)[0])
    words, _ = encode_image(pkg.image, pkg.manifest['op_count'])
    bad = {
        'mode 7': [(words[0] & ~15) | 7] + words[1:],
        'segment too long': [words[0] | (0xffff << 4)] + words[1:],
        'truncated': words[:-1],
        'extra word': words + [0],
        'nonzero tail': words[:-1] + [words[-1] | 0x80000000] if words[-1] < 0x80000000 else None,
    }
    for label, stream in bad.items():
        if stream is None:
            continue
        try:
            decode_stream(stream, len(pkg.image))
        except RiceError:
            continue
        raise AssertionError(f'software decoder accepted a corrupted stream: {label}')
    return rows


def load_infer_trace(cases):
    rec = ChainRecorder(); rec.regs[0x80] = 3
    npu = Npu(rec)
    assert npu.features() & 2
    info = []
    for name, model, frame in cases:
        pkg = compile_model(model)
        m = pkg.manifest
        npu.load_model(pkg, rice=True)
        rec.raw(1, 0x84, mask=0xe0000000, value=(1 << 30) | (1 << 29))   # finished + active, no error
        expected = encode_tensor(reference(model, frame)[model['nodes'][-1]['output']], m['output_dtype'])
        rec.memory = {m['output_base'] + i: b for i, b in enumerate(expected)}
        got = npu.infer(encode_tensor(frame, m['input_dtype']))
        assert got == expected
        info.append((name, npu.rice_stats))
    return rec, info


def csr_trace():
    r = ChainRecorder(); r.regs[0x80] = 3
    raw = r.raw
    model, _ = resnet_like(3, h=2, w=2, cin=8, cout=8)
    pkg = compile_model(model); m = pkg.manifest
    words, st = encode_image(pkg.image, m['op_count'])
    plain = [int.from_bytes(pkg.image[o:o + 4], 'little') for o in range(0, len(pkg.image), 4)]
    assert len(words) >= 4

    def begin():
        raw(Op.MODEL_BEGIN)
        for reg, key in zip(range(0x10, 0x28, 4), ('model_bytes', 'op_count', 'input_base', 'input_bytes', 'output_base', 'output_bytes')):
            raw(2, reg, m[key])
        raw(2, 0x64, int(m['input_dtype'] == 'i32'))

    raw(1, 0x80, mask=3, value=3)
    raw(1, 0x84, value=0)
    raw(2, 0x30000, words[0], error=5)                        # no MODEL_BEGIN
    begin()
    raw(2, 0x30004, words[1], error=6)                        # out of order
    raw(2, 0x30000, words[0]); raw(1, 0x84, value=(1 << 29) | 4)
    raw(2, 0x10, m['model_bytes'], error=5)                   # configuration frozen
    raw(2, 0x10000, plain[0], error=6)                        # plain window after coded
    raw(2, 0x30000, words[0], error=6)                        # repeated address
    for i, w in enumerate(words[1:], 1):
        raw(2, 0x30000 + 4 * i, w)
    raw(0xf1, 0, 300)                                         # let buffered bits drain
    raw(1, 0x84, value=(1 << 30) | (1 << 29) | 4 * len(words))
    raw(2, 0x30000 + 4 * len(words), 0, error=6)              # extra word after the image
    raw(Op.MODEL_COMMIT)
    raw(1, 0x04, mask=1 << 1, value=1 << 1)                   # model valid
    # invalid mode: the stream is refused from the next word on and commit fails
    begin()
    raw(1, 0x84, value=0)                                     # MODEL_BEGIN cleared the decoder
    raw(2, 0x30000, (words[0] & ~15) | 7); raw(0xf1, 0, 10)
    raw(1, 0x84, mask=0x80000000, value=0x80000000)
    raw(2, 0x30004, words[1], error=6)
    raw(Op.MODEL_COMMIT, error=7)
    # segment longer than the image
    begin()
    raw(2, 0x30000, words[0] | (0xffff << 4)); raw(0xf1, 0, 10)
    raw(1, 0x84, mask=0x80000000, value=0x80000000)
    raw(Op.MODEL_COMMIT, error=7)
    # truncated stream: commit reports the incomplete image without waiting forever
    begin()
    for i, w in enumerate(words[:-1]):
        raw(2, 0x30000 + 4 * i, w)
    raw(Op.MODEL_COMMIT, error=7)
    # nonzero padding after the last nibble: the image is complete, but the stream is
    # malformed (misaligned or corrupted), so the decoder flags it and commit refuses it
    assert st['stream_bits'] % 32, 'fixture needs padding bits in its last word'
    begin()
    for i, w in enumerate(words[:-1] + [words[-1] | 0x80000000]):
        raw(2, 0x30000 + 4 * i, w)
    raw(0xf1, 0, 300)
    raw(1, 0x84, mask=0xc0000000, value=0xc0000000)
    raw(Op.MODEL_COMMIT, error=7)
    # coded window after plain data
    begin()
    raw(2, 0x10000, plain[0])
    raw(2, 0x30000, words[0], error=6)
    # RESET clears everything; then a complete plain load still works
    raw(Op.RESET); raw(1, 0x84, value=0)
    begin()
    for i, w in enumerate(plain):
        raw(2, 0x10000 + 4 * i, w)
    raw(Op.MODEL_COMMIT)
    raw(1, 0x84, value=0)
    return r


def pcie_dma_trace(model, frame):
    """VC707 mailbox with XDMA staging: the coded stream is DMA'd into staging and moved
    with one BULK_WRITE to 0x30000; the model then runs and its output is checked."""
    r = ChainRecorder(); raw = r.raw
    pkg = compile_model(model); m = pkg.manifest
    words, _ = encode_image(pkg.image, m['op_count'])
    raw(Op.MODEL_BEGIN)
    for reg, key in zip(range(0x10, 0x28, 4), ('model_bytes', 'op_count', 'input_base', 'input_bytes', 'output_base', 'output_bytes')):
        raw(2, reg, m[key])
    raw(2, 0x64, int(m['input_dtype'] == 'i32'))
    raw(0xe0, 0x33ff8, 4, error=8)                            # block would leave the coded window
    for i, w in enumerate(words):
        raw(0xf3, 4 * i, w)                                   # host DMA into staging
    raw(0xe0, 0x30000, len(words))                            # one bulk move into the decoder
    raw(Op.MODEL_COMMIT)
    raw(1, 0x84, value=(1 << 30) | (1 << 29) | 4 * len(words))
    payload = encode_tensor(frame, m['input_dtype'])
    raw(Op.INPUT_BEGIN)
    for o in range(0, len(payload), 4):
        raw(2, 0x20000 + m['input_base'] + o, int.from_bytes(payload[o:o + 4].ljust(4, b'\0'), 'little'))
    raw(Op.INPUT_COMMIT); raw(Op.START, mask=0)
    raw(0xf0)
    expected = encode_tensor(reference(model, frame)[model['nodes'][-1]['output']], m['output_dtype'])
    for o in range(0, len(expected), 4):
        chunk = expected[o:o + 4]
        raw(1, 0x20000 + m['output_base'] + o, mask=(1 << (8 * len(chunk))) - 1, value=int.from_bytes(chunk.ljust(4, b'\0'), 'little'))
    raw(Op.ACK)
    return r.rows


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--output', type=Path, default=ROOT / 'build/rice_codec')
    ap.add_argument('--no-jtag', action='store_true')
    args = ap.parse_args()
    out = args.output.resolve(); out.mkdir(parents=True, exist_ok=True)

    for name, st in software_checks():
        print(f"PASS sw {name:32} {st['raw_bytes']:6} -> {st['stream_bytes']:6} B  {st['ratio']:.3f}x")

    cases = [(n, mdl, fr) for n, mdl, fr in fixtures() if n in ('cnn', 'tinycnn', 'strided', 'edges', 'max_k_int4')]
    cases += [('resnet_like0', *resnet_like(0)), ('resnet_like1', *resnet_like(1, h=5, w=5, cin=48, cout=16))]
    if RESNET_PROGRAMS.is_dir():
        for prog in ('0045_p0029', '0050_p0032'):
            d = RESNET_PROGRAMS / prog
            if d.is_dir():
                sub = json.loads((d / 'sub_model.json').read_text())
                r = random.Random(prog)
                n = 1
                for s in sub['input']['shape']:
                    n *= s
                lo, hi = (0, 15) if sub['input'].get('dtype') == 'u4' else (-8, 7)
                cases.append((f'resnet20_{prog}', sub, [r.randint(lo, hi) for _ in range(n)]))
    rec, info = load_infer_trace(cases)
    for name, st in info:
        print(f"  rtl case {name:24} {st['raw_bytes']:6} -> {st['stream_bytes']:6} B  {st['ratio']:.3f}x")
    traces = {'load_infer': rec.rows, 'csr': csr_trace().rows}

    sources = (ROOT / 'hardware/soc/sim/filelists/chipdesign_nocpu.f').read_text().splitlines()
    for jtag in ([False] if args.no_jtag else [False, True]):
        image = out / f'tb_{int(jtag)}.vvp'
        run(['iverilog', '-g2012', '-s', 'tb_npu_program', '-o', image, *(['-DJTAG_TEST'] if jtag else []), *sources,
             'hardware/soc/sim/tb/tb_npu_program.sv'], out / f'compile_{int(jtag)}.log')
        for name, rows in traces.items():
            trace = out / f'{name}.txt'; trace.write_text('\n'.join(rows) + '\n')
            log = run(['vvp', image, f'+TRACE={trace.relative_to(ROOT).as_posix()}'], out / f'{name}_j{int(jtag)}.log')
            if 'PASS program' not in log:
                raise RuntimeError(f'{name} jtag={jtag}: no PASS line')
            print(f'PASS rtl {name} jtag={int(jtag)} ({len(rows)} commands)')
    # VC707 PCIe mailbox + XDMA staging (bulk window for the coded stream)
    image = out / 'tb_pcie.vvp'
    run(['iverilog', '-g2012', '-s', 'tb_npu_pcie_mailbox', '-Ptb_npu_pcie_mailbox.ENABLE_DMA=1', '-o', image, *sources,
         'hardware/fpga/vc707/npu_pcie_mailbox.sv', 'hardware/fpga/vc707/xdma_staging_ram.sv',
         'hardware/fpga/vc707/tb_npu_pcie_mailbox.sv'], out / 'compile_pcie.log')
    trace = out / 'pcie_dma.txt'; trace.write_text('\n'.join(pcie_dma_trace(*resnet_like(4))) + '\n')
    log = run(['vvp', image, f'+TRACE={trace.relative_to(ROOT).as_posix()}'], out / 'pcie_dma.log')
    if 'PASS AXI4-Lite mailbox' not in log:
        raise RuntimeError('pcie dma: no PASS line')
    print('PASS rtl pcie_dma (XDMA staging -> BULK_WRITE 0x30000 -> commit -> inference)')
    print('ALL RICE CODEC TESTS PASSED')


if __name__ == '__main__':
    main()
