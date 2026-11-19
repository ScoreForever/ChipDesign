#!/usr/bin/env python3
"""A/B the K-group schedule (compile_model schedule=off vs auto/on) on packaged models.

Each released zoo/demo model runs its first golden frame through the real
compiler, host API and RTL (every tensor write checked), once per schedule,
and the script prints per-model and per-layer cycles and wait reasons.

  python hardware/npu/scripts/profile_schedule.py --output build/schedule_ab
  python hardware/npu/scripts/profile_schedule.py --output build/schedule_ab --memory ra1shd --b on
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'hardware/npu/scripts'), str(ROOT / 'software/host')]
import npu_program  # noqa: E402
import run_program_regression as regression  # noqa: E402
import sim_build  # noqa: E402

MODEL_DIRS = ('software/zoo/pretrained', 'software/host/demos/models')


def cases(only):
    for base in MODEL_DIRS:
        for path in sorted((ROOT / base).glob('*/model.json')):
            golden = path.parent / 'golden.json'
            if golden.exists() and (not only or path.parent.name in only):
                yield (path.parent.name, json.loads(path.read_text()),
                       json.loads(golden.read_text())['frames'][0]['input'])


def measure(out, memory, schedule, jobs, only):
    out.mkdir(parents=True, exist_ok=True)
    image = out / 'program.vvp'
    sim_build.compile_program_tb(image, out / 'compile.log', memory=memory, tile=16)
    # simulate() compiles through regression.compile_model; one schedule per process.
    regression.compile_model = lambda model, **kw: npu_program.compile_model(model, schedule=schedule, **kw)

    def one(case):
        name, model, frame = case
        row = regression.simulate(out, image, name, model, frame, 8, True, False, True)
        return dict(model=name, cycles=row['cycles'][0], ops=row['operator_trace'][0], perf=row['performance'][0])
    with ThreadPoolExecutor(jobs) as pool:
        return {r['model']: r for r in pool.map(one, list(cases(only)))}


def layers(model):
    """(name, K groups, output positions) for each physical MAC descriptor, else None."""
    tensors, nodes = npu_program.analyze(model)
    it = iter(nodes)
    for kinds in npu_program.compile_model(model, schedule='off').manifest['groups']:
        group = [next(it) for _ in kinds]
        head = group[0]
        if head['op'] in ('Conv', 'FC'):
            h, w, _ = tensors[group[-1]['output']].shape
            yield head['output'], npu_program.k_groups(head), h * w, 'MaxPool' in kinds
        else:
            yield None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--memory', choices=sorted(sim_build.MEMORY), default='fpga_mem')
    ap.add_argument('--a', default='off', choices=('off', 'on', 'auto'))
    ap.add_argument('--b', default='auto', choices=('off', 'on', 'auto'))
    ap.add_argument('--jobs', type=int, default=8)
    ap.add_argument('--models', help='comma-separated subset')
    args = ap.parse_args()
    only = set(args.models.split(',')) if args.models else None
    out = args.output.resolve()
    res = {s: measure(out / s, args.memory, s, args.jobs, only) for s in (args.a, args.b)}
    a, b = res[args.a], res[args.b]
    models = {name: model for name, model, _ in cases(only)}
    total_a = total_b = 0
    for name in sorted(a):
        ca, cb = a[name]['cycles'], b[name]['cycles']
        total_a += ca
        total_b += cb
        print(f'{name:12} {ca:7} -> {cb:7} {100 * (cb - ca) / ca:+6.1f}%   '
              f'wait_slot {a[name]["perf"][15]} -> {b[name]["perf"][15]}')
        for layer, oa, ob in zip(layers(models[name]), a[name]['ops'], b[name]['ops']):
            if layer:
                da, db = oa[1] - oa[0], ob[1] - ob[0]
                print(f'   {layer[0]:10} G={layer[1]:2} N={layer[2]:5}{" pool" if layer[3] else "     "} '
                      f'{da:6} -> {db:6} {100 * (db - da) / da:+6.1f}%')
    print(f'TOTAL {total_a} -> {total_b} {100 * (total_b - total_a) / total_a:+.2f}%')
    (out / 'summary.json').write_text(json.dumps(res, indent=1) + '\n')


if __name__ == '__main__':
    main()
