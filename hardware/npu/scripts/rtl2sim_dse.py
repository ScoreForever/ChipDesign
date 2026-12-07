#!/usr/bin/env python3
"""Search compiler choices, then independently validate finalists through RTL."""
import argparse
import hashlib
import json
from pathlib import Path
import time

import run_program_regression as regression
import sim_build
from npu_dse import search
from rtl2sim_sandbox import candidate_sources,source_identity


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--fixtures',default='strided,slot_pressure,dwconv,residual_add')
    p.add_argument('--models',help='comma-separated released model names')
    p.add_argument('--budget',type=int,default=32)
    p.add_argument('--top',type=int,default=2,help='RTL-check this many ranked finalists, plus baseline')
    p.add_argument('--memory',choices=('fpga_mem','behavioral','ra1shd'),default='fpga_mem')
    a=p.parse_args()
    if a.top<1:p.error('--top must be positive')
    output=a.output.resolve()
    if output.exists() or not output.is_relative_to(sim_build.ROOT/'build'):
        p.error('output must be a new build/ directory')
    fixtures={n:(m,f) for n,m,f in regression.fixtures()}
    cases=[(n,*fixtures[n]) for n in a.fixtures.split(',') if n]
    for name in a.models.split(',') if a.models else ():
        if Path(name).name!=name:p.error('invalid released model name')
        folder=sim_build.ROOT/'software/zoo/pretrained'/name
        cases.append((name,json.loads((folder/'model.json').read_text()),json.loads((folder/'golden.json').read_text())['frames'][0]['input']))
    if not cases:p.error('no cases selected')
    if not __debug__:raise RuntimeError('RTL numerical validation requires Python assertions')
    paths=sim_build.watched_sources(a.memory)+['hardware/npu/scripts/rtl2sim_dse.py',
        'hardware/npu/scripts/run_program_regression.py','software/host/npu_dse.py','software/host/npu_program.py']
    paths += [str(p.relative_to(sim_build.ROOT)) for p in (sim_build.ROOT/'software/host/npu_cycles').glob('*.py')]
    hashes={p:hashlib.sha256((sim_build.ROOT/p).read_bytes()).hexdigest() for p in paths}
    output.mkdir(parents=True);image=output/'program.vvp'
    before=time.monotonic();sim_build.compile_program_tb(image,output/'compile.log',memory=a.memory,tile=16)
    build_seconds=time.monotonic()-before;reports=[]
    for name,model,frame in cases:
        folder=output/name;folder.mkdir()
        result=search(model,budget=a.budget,memory=a.memory);report=result['report']
        report['case']=name
        (folder/'search.json').write_text(json.dumps(report,indent=2)+'\n')
        ranked=sorted(report['candidates'],key=lambda r:(r['cycles'],r['model_bytes'],r['id']))
        selected={r['id'] for r in ranked[:a.top]}|{report['baseline']}
        measurements={}
        for row in report['candidates']:
            package=result['packages'][row['id']];destination=folder/row['id'];destination.mkdir();package.save(destination)
            if row['id'] not in selected:continue
            before=time.monotonic()
            actual=regression.simulate(folder,image,row['id'],model,frame,8,row['spec']['fuse'],False,True,package=package)
            measurements[row['id']]=dict(cycles=actual['cycles'],performance=actual['performance'],
                checked_write_events=actual['checked_write_events'],wall_seconds=time.monotonic()-before,
                max_prediction_error=max(abs(row['cycles']-c)/c for c in actual['cycles']))
        baseline=measurements[report['baseline']];winner=measurements[report['selected']]
        report.update(rtl=measurements,rtl_speedup=[a/b for a,b in zip(baseline['cycles'],winner['cycles'])],
            verified_subset_regret=[winner['cycles'][i]/min(v['cycles'][i] for v in measurements.values())-1 for i in (0,1)],
            note='regret is only against RTL-verified finalists; FPGA not measured')
        (folder/'report.json').write_text(json.dumps(report,indent=2)+'\n')
        reports.append(report)
        print(json.dumps(dict(case=name,candidates=len(report['candidates']),selected=report['selected'],
            predicted_speedup=report['predicted_speedup'],rtl_speedup=report['rtl_speedup'],
            max_error=max(v['max_prediction_error'] for v in measurements.values()))),flush=True)
    if hashes!={p:hashlib.sha256((sim_build.ROOT/p).read_bytes()).hexdigest() for p in paths}:
        raise RuntimeError('source changed during DSE/RTL validation')
    summary=dict(status='pass',memory=a.memory,build_seconds=build_seconds,hashes=hashes,
        candidate=source_identity(candidate_sources(sim_build.ROOT/'software/host/npu_cycles')),cases=reports)
    (output/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')


if __name__=='__main__':main()
