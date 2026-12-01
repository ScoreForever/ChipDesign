#!/usr/bin/env python3
"""ResNet-20: baseline TiledPlan vs. resident stage-2 chain, bit-exact against golden logits.

Both flows run through the real host API (nocpu_jtag.Npu) on SramMock, an NPU model whose
16 KiB shared SRAM is tracked byte for byte (model tail, provenance scratch, every
intermediate), so a residency overlap corrupts the logits. Reports the measured
host<->chip traffic of both flows.

Usage: python software/host/run_resident_resnet.py [--plan DIR] [--samples NPZ]
       [--golden JSON] [--rice-matrix] [--rtl] [--frames N] [--output build/resident_resnet]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / 'software/host'))
from nocpu_jtag import Npu  # noqa: E402
from software.compiler.resident import HybridRuntime, SramMock  # noqa: E402
from software.compiler.runtime import NpuBackend, TiledRuntime  # noqa: E402
from software.compiler.tiler import ProgramGroup, TiledPlan  # noqa: E402

DEFAULT = ROOT / 'build/resnet20_public_vc707'


def traffic(stats):
    return dict(model_bytes=stats['model_bytes'], host_write_bytes=stats['host_write_bytes'],
                host_read_bytes=stats['host_read_bytes'], model_loads=stats['model_loads'], starts=stats['starts'],
                model_image_bytes=stats['model_image_bytes'], rice_model_loads=stats['rice_model_loads'],
                total_bytes=stats['model_bytes'] + stats['host_write_bytes'] + stats['host_read_bytes'],
                commands=stats['commands'])


def rtl_stage2(plan, frame, out: Path, jtag: bool, rice='auto'):
    """Replay the stage-2 resident jobs on tb_npu_program; expected reads come from the
    full-graph oracle, never from the mock."""
    import subprocess
    sys.path.insert(0, str(ROOT / 'hardware/npu/scripts'))
    from test_resident_activations import ChainRecorder
    from software.compiler.ir import oracle_reference
    from software.compiler.runtime import encode_tensor_np
    ref = oracle_reference(plan.graph, frame)
    rec = ChainRecorder()
    npu = Npu(rec)
    hy = HybridRuntime(npu, plan, stage='s2', rice=rice)
    jobs = iter(hy.jobs)
    orig = npu.run_resident

    def run_resident(writes=(), reads=(), timeout=10):
        job = next(jobs)
        for (t, dst), (base, n) in zip(job.reads, reads):
            payload = encode_tensor_np(ref[dst].reshape(-1), plan.tensor_descs[dst].dtype)
            assert len(payload) == n
            for k, b in enumerate(payload):
                rec.memory[base + k] = b
        return orig(writes=writes, reads=reads, timeout=timeout)
    npu.run_resident = run_resident
    buffers = {k: v for k, v in ref.items()}      # host-side inputs (stage input, spilled skip)
    hy._run_stage(buffers)
    out.mkdir(parents=True, exist_ok=True)
    trace = out / 'stage2_rtl.txt'; trace.write_text('\n'.join(rec.rows) + '\n')
    sources = (ROOT / 'hardware/soc/sim/filelists/chipdesign_nocpu.f').read_text().splitlines()
    image = out / f'tb_{int(jtag)}.vvp'
    subprocess.run(['iverilog', '-g2012', '-s', 'tb_npu_program', '-o', str(image), *(['-DJTAG_TEST'] if jtag else []),
                    *sources, 'hardware/soc/sim/tb/tb_npu_program.sv'], cwd=ROOT, check=True)
    p = subprocess.run(['vvp', str(image), f'+TRACE={trace.relative_to(ROOT).as_posix()}'], cwd=ROOT, text=True,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (out / f'stage2_rtl_j{int(jtag)}.log').write_text(p.stdout)
    if p.returncode or 'PASS program' not in p.stdout or 'FATAL' in p.stdout:
        sys.exit(f'FAIL: stage-2 resident chain on RTL, see {out}/stage2_rtl_j{int(jtag)}.log')
    print(f'PASS stage-2 resident chain on RTL (jtag={int(jtag)}, {len(hy.jobs)} jobs, {len(rec.rows)} commands)')


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--plan', type=Path, default=DEFAULT / 'tiled_plan')
    ap.add_argument('--samples', type=Path, default=DEFAULT / 'test_samples_10.npz')
    ap.add_argument('--golden', type=Path, default=DEFAULT / 'golden_frames.json')
    ap.add_argument('--frames', type=int, default=10)
    ap.add_argument('--output', type=Path, default=ROOT / 'build/resident_resnet')
    ap.add_argument('--rice-matrix', action='store_true', help='compare plain and Rice-auto loads in both SRAM-mock flows')
    ap.add_argument('--rtl', action='store_true', help='also replay the stage-2 resident chain of frame 0 on the RTL')
    ap.add_argument('--jtag', action='store_true', help='with --rtl: drive the physical JTAG pins')
    args = ap.parse_args()
    if args.frames < 1:
        ap.error('--frames must be positive')
    for path in (args.plan, args.samples, args.golden):
        if not path.exists():
            ap.error(f'missing ResNet-20 artifact: {path}')
    plan = TiledPlan.load(args.plan)
    with np.load(args.samples) as samples:
        frames = samples['inputs'][:args.frames]
    golden = json.loads(args.golden.read_text(encoding='utf-8'))[:args.frames]
    if len(golden) != len(frames) or len(frames) == 0:
        ap.error('sample and golden counts must match and contain at least one frame')

    args.output = args.output.resolve(); args.output.mkdir(parents=True, exist_ok=True)
    rice_modes = (False, 'auto') if args.rice_matrix else (False,)

    rows = []
    if args.rtl:
        if args.rice_matrix:
            rtl_stage2(plan, frames[0], args.output / 'rice_off', args.jtag, False)
            rtl_stage2(plan, frames[0], args.output / 'rice_auto', args.jtag)
        else:
            rtl_stage2(plan, frames[0], args.output, args.jtag)
    for rice, mode in ((rice, mode) for rice in rice_modes for mode in ('baseline', 'resident')):
        mock = SramMock(rice=bool(rice))
        npu = Npu(mock)
        if mode == 'baseline':
            for s in plan.steps:
                if isinstance(s, ProgramGroup):
                    mock.register_package(s.sub_model, s.package)
            rt = TiledRuntime(NpuBackend(npu, read_cycles=False, rice=rice))
            run = lambda f: rt.run(plan, f)[0]
        else:
            hy = HybridRuntime(npu, plan, stage='s2', mock=mock, rice=rice)
            run = lambda f: hy.run(f)[0]
        per_frame = []
        exact = 0
        for g, f in zip(golden, frames):
            before = dict(mock.stats)
            out = np.asarray(run(f)).reshape(-1)
            after = mock.stats
            per_frame.append({k: after[k] - before[k] for k in after})
            ok = out.tolist() == list(g['logits'])
            exact += ok
            if not ok:
                print(f'{mode} frame {g["index"]}: got {out.tolist()} expected {g["logits"]}')
        # first frame includes nothing special (no cross-frame caching across modes); report frame 0
        t = traffic(per_frame[0])
        rows.append(dict(mode=mode, rice='auto' if rice else 'off', frames=len(golden), bit_exact=exact, **t))
        print(f'{mode:9s} rice={"auto" if rice else "off"} bit-exact {exact}/{len(golden)}  per-frame: model {t["model_bytes"]:,} B, '
              f'host write {t["host_write_bytes"]:,} B, host read {t["host_read_bytes"]:,} B, '
              f'total {t["total_bytes"]:,} B, loads {t["model_loads"]}, starts {t["starts"]}')
        if mode == 'resident':
            jobs = [dict(name=j.name, model_bytes=j.package.manifest['model_bytes'],
                         input_span=[j.package.manifest['input_base'], j.package.manifest['input_bytes']],
                         scratch=j.package.manifest['scratch_base'],
                         tensors={k: [v['base'], v['bytes']] for k, v in j.package.manifest['tensors'].items()})
                    for j in hy.jobs]
    base, res = rows[:2]
    summary = dict(rows=rows, stage2_jobs=jobs,
                   traffic_reduction=base['total_bytes'] / res['total_bytes'],
                   bytes_saved=base['total_bytes'] - res['total_bytes'])
    (args.output / 'summary.json').write_text(json.dumps(summary, indent=1) + '\n')
    print(f'traffic {base["total_bytes"]:,} -> {res["total_bytes"]:,} B per frame '
          f'({summary["traffic_reduction"]:.3f}x, saved {summary["bytes_saved"]:,} B)')
    if any(row['bit_exact'] != len(golden) for row in rows):
        sys.exit('FAIL: not bit-exact')
    print('PASS resident ResNet-20 bit-exact')


if __name__ == '__main__':
    main()
