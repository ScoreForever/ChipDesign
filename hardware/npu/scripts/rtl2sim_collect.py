#!/usr/bin/env python3
"""Prepare, seal and evaluate RTL2Sim references using the checked program bench.

The seal detects changes; it is NOT access isolation from a same-user agent.
Keep evaluator/seal/validation data outside the candidate agent's writable mount.
Only collect training data in its visible workspace. See docs/RTL2SIM_DESIGN.md.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

import run_program_regression as regression
import sim_build
from npu_program import Package, compile_model
from nocpu_jtag import PERF_NAMES

ROOT = sim_build.ROOT
TRAIN = ('mlp', 'edges', 'long_k', 'max_k_int4', 'odd_packed_relu',
         'host_i32_quant', 'host_i32_pool', 'tiny_padded', 'tiny_strided_asymmetric',
         'one_mac', 'negative_pool', 'slot_pressure', 'dwconv', 'dw_rect_pool',
         'conv1d', 'rect_kernels', 'pool_general', 'gap_head', 'rowpad_kernels', 'rowpad_4x2')
VALIDATION = ('cnn', 'strided', 'residual_add', 'spill_residual', 'full_activation_12k')


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def family(model):
    """Group topology variants together, ignoring names, values and geometry."""
    ids = {model['input']['name']: 0}
    graph = []
    for n in model['nodes']:
        sources = [ids[n['input']]]
        if 'input2' in n:
            sources.append(ids[n['input2']])
        graph.append((n['op'], bool(n.get('depthwise')), sources))
        ids[n['output']] = len(ids)
    return canonical_hash(graph)


def prepare(directory):
    directory = Path(directory).resolve()
    if directory.exists():
        raise ValueError('suite output must be a new directory')
    fixtures = {n: (m, f) for n, m, f in regression.fixtures()}
    requested = [(n, 'train') for n in TRAIN] + [(n, 'validation') for n in VALIDATION] + [('tinycnn', 'holdout')]
    candidates = [(n, s, *fixtures[n]) for n, s in requested]
    for path in sorted((ROOT / 'software/zoo/pretrained').glob('*/model.json')):
        golden = path.parent / 'golden.json'
        if golden.exists():
            candidates.append(('packaged_' + path.parent.name, 'holdout',
                               json.loads(path.read_text()), json.loads(golden.read_text())['frames'][0]['input']))
    # A topology already in the public training data cannot become a hidden test
    # by changing weights or shape. Entire families follow their earliest split.
    family_split = {}
    directory.mkdir(parents=True)
    cases = []
    for name, proposed_split, model, frame in candidates:
        group = family(model)
        split = family_split.setdefault(group, proposed_split)
        # Released networks are certified with fusion; un-fusing can exceed
        # the fixed 8 KiB image/activation budget (as in the existing runner).
        variants = (False, True) if split != 'train' and not name.startswith('packaged_') else (True,)
        for fuse in variants:
            case_id = f'{name}_f{int(fuse)}'
            folder = directory / case_id
            folder.mkdir()
            options = dict(fuse=fuse, schedule='auto')
            package = compile_model(model, **options)
            package.save(folder)
            write_json(folder / 'case.json', dict(model=model, input=frame, compile=options))
            cases.append(dict(id=case_id, split=split, proposed_split=proposed_split,
                              family=group, directory=case_id))
    manifest = dict(schema=1, visibility='public-repo-derived; not a secret holdout',
                    split_policy='same logical topology stays in one split; first assignment wins',
                    cases=cases)
    validate_splits(manifest)
    write_json(directory / 'suite.json', manifest)
    return manifest


def validate_splits(manifest):
    seen, groups = set(), {}
    for row in manifest['cases']:
        if not re.fullmatch(r'[a-zA-Z0-9_]+', row['id']) or row['id'] in seen:
            raise ValueError('invalid/duplicate case id')
        seen.add(row['id'])
        if row['split'] not in ('train', 'validation', 'holdout'):
            raise ValueError('invalid split')
        if row['directory'] != row['id']:
            raise ValueError('case directory must match its id')
        if groups.setdefault(row['family'], row['split']) != row['split']:
            raise ValueError('topology family leaked across splits')


def evaluator_paths(memory):
    # Hash the whole Python host surface, including the compiler's helper imports.
    paths = set(sim_build.watched_sources(memory))
    paths.update(str(p.relative_to(ROOT)) for p in (ROOT / 'software/host').glob('*.py'))
    paths.update(f'hardware/npu/scripts/{name}' for name in
                 ('rtl2sim_collect.py', 'run_program_regression.py', 'sim_build.py','rtl2sim_verilator.py'))
    # HDL includes are currently resolved through these source directories.
    paths.update(str(p.relative_to(ROOT)) for base in ('hardware/npu/rtl', 'hardware/soc/rtl')
                 for p in (ROOT / base).rglob('*.vh'))
    paths.add(str(sim_build.FILELIST.relative_to(ROOT)))
    return sorted(paths)


def snapshot(suite, memory, core_override=None, store_override=None, shared_override=None):
    suite = Path(suite).resolve()
    manifest = json.loads((suite / 'suite.json').read_text())
    validate_splits(manifest)
    for case in manifest['cases']:
        data = json.loads((suite / case['directory'] / 'case.json').read_text())
        if family(data['model']) != case['family']:
            raise ValueError('case topology does not match its family identity')
    inputs = ['suite.json'] + [f'{c["directory"]}/{f}' for c in manifest['cases']
                               for f in ('case.json', 'model.bin', 'manifest.json')]
    result=dict(evaluator={p: digest(ROOT / p) for p in evaluator_paths(memory)},
                suite={p: digest(suite / p) for p in inputs})
    if core_override is not None:
        result['rtl_override']={str(Path(core_override).resolve()):digest(core_override)}
    if store_override is not None:
        result.setdefault('rtl_override',{})[str(Path(store_override).resolve())]=digest(store_override)
    if shared_override is not None:
        result.setdefault('rtl_override',{})[str(Path(shared_override).resolve())]=digest(shared_override)
    return result


def seal(suite, memory, destination, core_override=None, store_override=None,backend='icarus',shared_override=None):
    destination = Path(destination)
    if destination.exists():
        raise ValueError('refusing to overwrite an existing seal')
    if backend not in ('icarus','verilator'):raise ValueError('unsupported RTL backend')
    record = dict(schema=1, memory=memory, tile=16,backend=backend, hashes=snapshot(suite, memory, core_override,store_override,shared_override))
    if core_override is not None:record['core_override']=str(Path(core_override).resolve())
    if store_override is not None:record['store_override']=str(Path(store_override).resolve())
    if shared_override is not None:record['shared_override']=str(Path(shared_override).resolve())
    record['seal_id'] = canonical_hash(record)
    destination.parent.mkdir(parents=True, exist_ok=True)
    write_json(destination, record)
    return record


def verify_seal(suite, seal_path):
    record = json.loads(Path(seal_path).read_text())
    if record.get('schema') != 1 or record.get('tile') != 16:
        raise ValueError('unsupported seal configuration')
    identity = dict(record)
    claimed = identity.pop('seal_id')
    if canonical_hash(identity) != claimed:
        raise ValueError('seal content hash mismatch')
    if snapshot(suite, record['memory'], record.get('core_override'),record.get('store_override'),record.get('shared_override')) != record['hashes']:
        raise ValueError('evaluation substrate or suite changed since sealing')
    return record


def load_case(folder):
    data = json.loads((folder / 'case.json').read_text())
    model = data['model']
    if model.get('resident') or any(n['op'] == 'Exit' for n in model['nodes']):
        raise ValueError('resident tensors and Exit require a dedicated evaluator')
    package = Package.load(folder)
    expected = compile_model(model, **data['compile'])
    if package.image != expected.image or canonical_hash(package.manifest) != canonical_hash(expected.manifest):
        raise ValueError('package does not match the independent logical model and compilation options')
    return data, package


def collect(suite, seal_path, split, output):
    if not __debug__:
        raise RuntimeError('evaluation requires Python assertions enabled (no -O)')
    suite, output = Path(suite).resolve(), Path(output).resolve()
    if not output.is_relative_to(ROOT / 'build') or output.exists():
        raise ValueError('output must be a new directory under the repository build/')
    record = verify_seal(suite, seal_path)
    seal_hash = digest(seal_path)
    manifest = json.loads((suite / 'suite.json').read_text())
    selected = [c for c in manifest['cases'] if c['split'] == split]
    if not selected:
        raise ValueError('requested split has no cases')
    # Validate all packages before spending time compiling RTL.
    loaded = [(c, *load_case(suite / c['directory'])) for c in selected]
    output.mkdir(parents=True)
    start = time.monotonic()
    backend=record.get('backend','icarus')
    if backend=='verilator':
        from rtl2sim_verilator import build
        image,_=build(output,memory=record['memory'],core_override=record.get('core_override'),store_override=record.get('store_override'),shared_override=record.get('shared_override'))
    elif backend=='icarus':
        image = output / 'program.vvp'
        command=sim_build.program_tb_command(image,memory=record['memory'],tile=16)
        for key,original in [('core_override','hardware/npu/rtl/npu_program_core.sv'),
                             ('store_override','hardware/npu/rtl/npu_activation_store.sv'),
                             ('shared_override','hardware/npu/rtl/npu_model_store.sv')]:
            if not record.get(key):continue
            if command.count(original)!=1:raise ValueError('expected exactly one overridden source')
            command[command.index(original)]=record[key]
        regression.run(command,output/'compile.log')
    else:raise ValueError('unsupported sealed backend')
    build_seconds = time.monotonic() - start
    results = []
    try:
        for case, data, package in loaded:
            started = time.monotonic()
            row = regression.simulate(output, image, case['id'], data['model'], data['input'],
                                      8, data['compile'].get('fuse', True), False, True, package=package,
                                      simulator='native' if backend=='verilator' else 'vvp')
            log_path = output / row['case'] / 'rtl.log'
            log = log_path.read_text()
            result = dict(id=case['id'], family=case['family'], split=split, status='pass',
                          case_hash=canonical_hash(data), image_hash=hashlib.sha256(package.image).hexdigest(),
                          run_seconds=time.monotonic()-started, cycles=row['cycles'],
                          counters=[dict(zip(PERF_NAMES, p)) for p in row['performance']],
                          performance=row['performance'], operator_trace=row['operator_trace'],
                          checked_write_events=row['checked_write_events'],
                          coverage={k: int(v) for k, v in re.findall(r'^COVER (\w+) (\d+)$', log, re.M)},
                          log=str(log_path.relative_to(output)), log_sha256=digest(log_path))
            results.append(result)
            with (output / 'results.jsonl').open('a') as stream:
                stream.write(json.dumps(result, sort_keys=True) + '\n')
            print(f'PASS {case["id"]}: {row["cycles"]}', flush=True)
        verify_seal(suite, seal_path)
        if digest(seal_path) != seal_hash:
            raise ValueError('seal changed during evaluation')
    except Exception as exc:
        write_json(output / 'failure.json', dict(status='invalid', error=str(exc)))
        raise
    report = dict(schema=1, status='pass', seal_id=record['seal_id'], split=split,
                  visibility=manifest['visibility'], memory=record['memory'], tile=16,backend=backend,
                  counter_names=list(PERF_NAMES), build_seconds=build_seconds,
                  total_seconds=time.monotonic()-start, count=len(results),
                  python=sys.version, simulator_version=subprocess.run(['verilator','--version'] if backend=='verilator' else ['iverilog', '-V'], capture_output=True,
                     text=True, check=True).stdout.splitlines()[0],
                  results_sha256=digest(output / 'results.jsonl'))
    write_json(output / 'summary.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    p = commands.add_parser('prepare'); p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('seal'); p.add_argument('--suite', type=Path, required=True)
    p.add_argument('--memory', choices=sim_build.MEMORY, default='fpga_mem')
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--core-override',type=Path,help='isolated experimental core RTL, included in the seal')
    p.add_argument('--store-override',type=Path,help='isolated experimental activation-store RTL')
    p.add_argument('--shared-override',type=Path,help='isolated experimental shared/model-store RTL')
    p.add_argument('--backend',choices=('icarus','verilator'),default='icarus')
    p = commands.add_parser('collect'); p.add_argument('--suite', type=Path, required=True)
    p.add_argument('--seal', type=Path, required=True)
    p.add_argument('--split', choices=('train', 'validation', 'holdout'), required=True)
    p.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'prepare':
        value = prepare(args.output)
        print({s: sum(c['split']==s for c in value['cases']) for s in ('train','validation','holdout')})
    elif args.command == 'seal':
        print(seal(args.suite, args.memory, args.output,args.core_override,args.store_override,args.backend,args.shared_override)['seal_id'])
    else:
        print(json.dumps(collect(args.suite, args.seal, args.split, args.output), indent=2))


if __name__ == '__main__':
    main()
