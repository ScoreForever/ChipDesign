#!/usr/bin/env python3
"""Independent metrics for RTL2Sim. Raw errors are never hidden by the deadband."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/'software/host'))
from nocpu_jtag import PERF_NAMES
from rtl2sim_sandbox import candidate_sources, run_candidate, source_identity


def compare(prediction, reference):
    if prediction['image_hash'] != reference['image_hash']:
        raise ValueError('prediction/reference package identity differs')
    cycles = prediction['cycles']
    counters = prediction['performance']
    if not isinstance(cycles, int) or isinstance(cycles, bool) or cycles <= 0 or len(counters) != 24:
        raise ValueError('invalid prediction cycle/counter shape')
    if counters[0] != cycles:
        raise ValueError('prediction active_cycles must equal cycles')
    if any(v is not None and (type(v) is not int or v < 0) for v in counters):
        raise ValueError('invalid predicted counters')
    if not reference['cycles'] or len(reference['cycles']) != len(reference['performance']):
        raise ValueError('invalid reference runs')
    for actual, perf in zip(reference['cycles'], reference['performance']):
        if type(actual) is not int or actual <= 0 or len(perf) != 24 or perf[0] != actual:
            raise ValueError('invalid reference counters')
    rows = []
    for run, (actual, perf) in enumerate(zip(reference['cycles'], reference['performance'])):
        ratio = max(cycles/actual, actual/cycles)
        errors = {name: None if value is None else value-perf[i]
                  for i,(name,value) in enumerate(zip(PERF_NAMES,counters))}
        rows.append(dict(run=run, predicted=cycles, rtl=actual, ratio=ratio,
                         absolute_error=abs(cycles-actual)/actual,
                         # Search-only deadband; raw errors above remain visible.
                         search_error=0 if ratio-1 < .01 else ratio-1,
                         counter_delta=errors,
                         counters_complete=all(v is not None for v in counters)))
    return rows


def summarize(rows):
    if not rows:
        raise ValueError('empty comparison')
    errors = sorted(row['absolute_error'] for row in rows)
    n = len(errors)
    return dict(count=n, geomean_ratio=math.exp(sum(math.log(r['ratio']) for r in rows)/n),
                search_geomean_ratio=math.exp(sum(math.log1p(r['search_error']) for r in rows)/n),
                search_max_error=max(r['search_error'] for r in rows),
                median_error=(errors[(n-1)//2]+errors[n//2])/2,
                p95_error=errors[math.ceil(.95*n)-1], max_error=errors[-1],
                complete_counter_runs=sum(r['counters_complete'] for r in rows),
                cycle_exact_runs=sum(r['predicted']==r['rtl'] for r in rows),
                # No event stream exists in this comparison; counter equality
                # alone must never be reported as cycle-exact certification.
                cycle_exact_certified=False)


def evaluate(suite, reference, *, memory='fpga_mem', engine='cycle', candidate=None):
    suite,reference=Path(suite),Path(reference)
    ref_meta=json.loads(reference.with_name('summary.json').read_text())
    if ref_meta['status']!='pass' or ref_meta['memory']!=memory:
        raise ValueError('reference failed or uses a different memory target')
    if hashlib.sha256(reference.read_bytes()).hexdigest()!=ref_meta['results_sha256']:
        raise ValueError('reference content hash mismatch')
    cases={c['id']:c for c in json.loads((suite/'suite.json').read_text())['cases']}
    sources=candidate_sources(candidate or ROOT/'software/host/npu_cycles')
    results=[]
    started=time.monotonic()
    for line in reference.read_text().splitlines():
        ref=json.loads(line); case=cases[ref['id']]
        before=time.monotonic()
        pred=run_candidate(sources,suite/case['directory'],memory=memory,engine=engine)
        rows=compare(pred,ref)
        results.extend(dict(r,id=ref['id'],model_process_seconds=time.monotonic()-before) for r in rows)
    return dict(summary=summarize(results),rows=results,wall_seconds=time.monotonic()-started,
                reference_seal_id=ref_meta['seal_id'],memory=memory,engine=engine,
                candidate=source_identity(sources),
                evaluator_sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in
                    (Path(__file__),Path(__file__).with_name('rtl2sim_sandbox.py'))},
                initial_state_comparison='normalized model versus host-sequence reference; approximation only',
                isolation='macOS deny-default sandbox, read-only staged package/candidate; controller outside sandbox')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite',type=Path,required=True)
    parser.add_argument('--reference',type=Path,required=True,help='collector results.jsonl')
    parser.add_argument('--memory',choices=('fpga_mem','ra1shd','behavioral'),default='fpga_mem')
    parser.add_argument('--engine',choices=('cycle','baseline'),default='cycle')
    parser.add_argument('--candidate',type=Path,help='candidate npu_cycles package directory')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists():
        parser.error('output already exists')
    report=evaluate(args.suite,args.reference,memory=args.memory,engine=args.engine,candidate=args.candidate)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report['summary'],indent=2))


if __name__=='__main__':
    main()
