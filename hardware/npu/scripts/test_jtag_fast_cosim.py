#!/usr/bin/env python3
"""Host JTAG fast path (FtdiMpsseTransport(fast=True)) co-simulated against the RTL.

The unmodified host code emits MPSSE bytes; mpsse_sim.RtlFtdi turns them into TCK/TMS/TDI
pins for my_soc_top in iverilog (tb_npu_pin_cosim.sv) and returns TDO, with every USB
round trip modeled as simulated idle time while the system clock runs. Packaged zoo
models are loaded and run on both the legacy and the fast protocol; outputs must match
the golden frames, and any overrun / incomplete-window response raises in the host.

Usage: python hardware/npu/scripts/test_jtag_fast_cosim.py [--tck-mhz 10 15] [--models ecg har gtsrb_l] [--frames 3]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'software/host'))
from mpsse_sim import RtlFtdi  # noqa: E402
from nocpu_jtag import Npu, FtdiMpsseTransport  # noqa: E402
from npu_program import Package, encode_tensor, decode_tensor  # noqa: E402


def resnet_steps(args, image, out):
    """First plan steps of ResNet-20 through the fast path; every produced tensor must
    equal the full-graph oracle. Frame 2 exercises the speculative output read."""
    import numpy as np
    sys.path.insert(0, str(ROOT))
    from software.compiler.tiler import TiledPlan, ProgramGroup
    from software.compiler.runtime import NpuBackend, TiledRuntime
    from software.compiler.ir import oracle_reference
    plan = TiledPlan.load(ROOT / 'build/resnet20_public_vc707/tiled_plan')
    frames = np.load(ROOT / 'build/resnet20_public_vc707/test_samples_10.npz')['inputs'][:2]
    f_mhz = args.tck_mhz[0]
    dev = RtlFtdi(image=image, root=ROOT, f_tck=f_mhz * 1e6, sys_mhz=args.sys_mhz, gap_ns=args.gap_us * 1000,
                  workdir=str(out / 'resnet_steps'))
    tr = FtdiMpsseTransport(frequency=int(f_mhz * 1e6), sys_clk_hz=int(args.sys_mhz * 1e6), ftdi_dev=dev, fast=True, timeout=3600)
    rt = TiledRuntime(NpuBackend(Npu(tr), read_cycles=True, timeout=3600))
    steps = plan.steps[:args.resnet_steps]
    exact = True; per = []
    for x in frames:
        ref = oracle_reference(plan.graph, x)
        buffers = {plan.graph.input.name: np.asarray(x, dtype=np.int64).reshape(plan.graph.input.shape)}
        a = dev.snapshot()
        for st in steps:
            rt._run_step(plan, st, buffers)
        b = dev.snapshot()
        for st in steps:
            outs = {c.dst_name for c in st.calls} if isinstance(st, ProgramGroup) else {st.output}
            for t in outs:
                exact &= bool(np.array_equal(buffers[t], ref[t]))
        per.append(dict(ms=(b['time'] - a['time']) * 1e3, rtts=b['rtts'] - a['rtts'], tcks=b['tcks'] - a['tcks']))
    dev.close()
    row = dict(resnet_steps=args.resnet_steps, exact=exact, frames=per, speculation_misses=getattr(tr, 'speculation_misses', 0))
    print(f"ResNet-20 first {args.resnet_steps} steps: exact {exact}  frame1 {per[0]}  frame2 {per[1]}  spec-miss {row['speculation_misses']}")
    if not exact:
        sys.exit('FAIL: ResNet steps not bit-exact on RTL')
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--tck-mhz', type=float, nargs='+', default=[10.0])
    ap.add_argument('--sys-mhz', type=float, default=57.143)
    ap.add_argument('--models', nargs='+', default=['ecg', 'har', 'gtsrb_l'])
    ap.add_argument('--frames', type=int, default=3)
    ap.add_argument('--modes', nargs='+', default=['old', 'fast'])
    ap.add_argument('--gap-us', type=float, default=650.0, help='simulated USB round trip')
    ap.add_argument('--output', type=Path, default=ROOT / 'build/jtag_fast_cosim')
    ap.add_argument('--resnet-steps', type=int, default=0,
                    help='also run the first N ResNet-20 plan steps (large multi-chunk outputs) on the fast path')
    args = ap.parse_args()
    out = args.output.resolve(); out.mkdir(parents=True, exist_ok=True)
    sources = (ROOT / 'hardware/soc/sim/filelists/chipdesign_nocpu.f').read_text().splitlines()
    image = out / 'cosim.vvp'
    subprocess.run(['iverilog', '-g2012', '-s', 'tb_npu_pin_cosim', '-o', str(image), *sources,
                    'hardware/soc/sim/tb/tb_npu_pin_cosim.sv'], cwd=ROOT, check=True)
    rows = []
    for f_mhz in args.tck_mhz:
        for name in args.models:
            d = ROOT / 'software/zoo/pretrained' / name
            pkg = Package.load(d / 'c8'); gold = json.loads((d / 'golden.json').read_text())
            m = pkg.manifest
            for mode in args.modes:
                dev = RtlFtdi(image=image, root=ROOT, f_tck=f_mhz * 1e6, sys_mhz=args.sys_mhz,
                              gap_ns=args.gap_us * 1000, workdir=str(out / f'{name}_{mode}_{f_mhz:g}'.replace('.', 'p')))
                Path(dev.workdir).mkdir(exist_ok=True)
                # host timeouts are wall-clock: a simulated round trip takes seconds, not 0.65 ms
                tr = FtdiMpsseTransport(frequency=int(f_mhz * 1e6), sys_clk_hz=int(args.sys_mhz * 1e6), ftdi_dev=dev,
                                        fast=(mode == 'fast'), timeout=3600)
                npu = Npu(tr)
                a = dev.snapshot(); npu.load_model(pkg); b = dev.snapshot()
                exact = 0; warm = None
                for fr in gold['frames'][:args.frames]:
                    c = dev.snapshot()
                    got = decode_tensor(npu.infer(encode_tensor(fr['input'], m['input_dtype']), timeout=3600), m['output_dtype'], m['output_elements'])
                    e = dev.snapshot(); warm = {k: e[k] - c[k] for k in e}
                    exp = fr.get('output') or fr.get('expected') or fr.get('logits')
                    exact += list(got) == list(exp)
                log = dev.close()
                row = dict(tck_mhz=f_mhz, model=name, mode=mode, exact=exact, frames=args.frames,
                           speculation_misses=getattr(tr, 'speculation_misses', 0), commit_misses=getattr(tr, 'commit_misses', 0),
                           load_rtts=b['rtts'] - a['rtts'], load_tcks=b['tcks'] - a['tcks'], load_ms=(b['time'] - a['time']) * 1e3,
                           warm_rtts=warm['rtts'], warm_tcks=warm['tcks'], warm_ms=warm['time'] * 1e3)
                rows.append(row)
                print(f"{f_mhz:4g} MHz {name:10s} {mode:4s} exact {exact}/{args.frames}  load {row['load_ms']:6.1f} ms "
                      f"({row['load_rtts']} rtt, {row['load_tcks']} tck)  warm {row['warm_ms']:6.2f} ms ({row['warm_rtts']} rtt, {row['warm_tcks']} tck)"
                      + (f"  spec-miss {row['speculation_misses']} commit-miss {row['commit_misses']}" if mode == 'fast' else '')
                      + ('' if 'COSIM done' in log else '  [simulator did not finish cleanly]'))
                if exact != args.frames:
                    sys.exit(f'FAIL: {name} {mode} at {f_mhz} MHz not bit-exact')
    if args.resnet_steps:
        rows.append(resnet_steps(args, image, out))
    (out / 'summary.json').write_text(json.dumps(rows, indent=1) + '\n')
    print('PASS JTAG host protocols co-simulated on RTL')


if __name__ == '__main__':
    main()
