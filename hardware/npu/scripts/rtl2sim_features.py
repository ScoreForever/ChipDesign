#!/usr/bin/env python3
"""Screen isolated timing-model features before spending effort on RTL/PPA.

These candidates are experimental. Their model predictions alone are never
accepted as hardware speedups. Each snapshot must pass independent RTL checks.
"""
import argparse
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import sys
import time

import run_program_regression  # establishes the host import path
from npu_program import compile_model
from rtl2sim_sandbox import candidate_sources,source_identity
from rtl2sim_collect import write_json,ROOT


def replace_once(source,old,new):
    if source.count(old)!=1:raise ValueError('model structure changed: '+old)
    return source.replace(old,new,1)


def proposals(sources):
    credit=dict(sources);core=credit['core.py'].decode()
    core=replace_once(core,'self.lout+self.lqueue<3',
        '(self.lout+self.lqueue<3 or (self.lstate==1 and not loadzero and not hold and '
        '(self.lqueue!=0 or (mresp and self.lout!=0)) and self.inflight[self.lseq%2]==0))')
    core=replace_once(core,'self.counters=[0]*24;',"self.extra={'credit_reuse':0};self.counters=[0]*24;")
    anchor="pmac=execute and d.mac and self.issue_more and not self.prepare"
    core=replace_once(core,anchor,"self.extra['credit_reuse']+=int(load_req and mf and self.lout+self.lqueue>=3)\n        "+anchor)
    core=replace_once(core,'performance=core.counters,operators=', 'extra_counters=core.extra,performance=core.counters,operators=')
    credit['core.py']=core.encode()
    yield 'credit_return',credit
    slots=dict(sources);core=slots['core.py'].decode()
    core=replace_once(core,'slotavail=not last or not reserve or not self.slot_busy[islot]',
        'slotavail=not last or not reserve or not self.slot_busy[islot] or (post and postlast and self.read_slot==islot)')
    core=replace_once(core,'self.counters=[0]*24;',"self.extra={'slot_reuse':0};self.counters=[0]*24;")
    core=replace_once(core,anchor,"self.extra['slot_reuse']+=int(issue and last and reserve and self.slot_busy[islot])\n        "+anchor)
    core=replace_once(core,'performance=core.counters,operators=', 'extra_counters=core.extra,performance=core.counters,operators=')
    slots['core.py']=core.encode()
    yield 'slot_reuse',slots
    for cache_bytes in (128,256):
        cache=dict(sources);memory=cache['memory.py'].decode();words=cache_bytes//4
        memory=replace_once(memory,'self.cache = [None]*16',f'self.cache = [None]*{words}')
        for at in ('word0','word1','fill'):
            memory=replace_once(memory,f'self.cache[{at} & 15]',f'self.cache[{at} & {words-1}]')
        cache['memory.py']=memory.encode()
        yield f'cache_{cache_bytes}',cache


def load_model(folder):
    name='_rtl2sim_screen_'+hashlib.sha256(str(folder).encode()).hexdigest()[:12]
    spec=importlib.util.spec_from_file_location(name,folder/'__init__.py',submodule_search_locations=[str(folder)])
    module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module)
    return module.simulate


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();out=a.output.resolve()
    if out.exists() or not out.is_relative_to(ROOT/'build'):p.error('use a new build/ output')
    out.mkdir(parents=True);sources=candidate_sources(ROOT/'software/host/npu_cycles')
    packages={p.parent.name:compile_model(json.loads(p.read_text())) for p in sorted((ROOT/'software/zoo/pretrained').glob('*/model.json'))}
    rows=[];baseline=None
    for name,candidate in [('baseline',sources),*proposals(sources)]:
        folder=out/name;folder.mkdir();package_dir=folder/'npu_cycles';package_dir.mkdir()
        for filename,data in candidate.items():(package_dir/filename).write_bytes(data)
        run=load_model(package_dir);before=time.monotonic();measurements={}
        for model,package in packages.items():
            pred=run(package)
            measurements[model]=dict(cycles=pred['cycles'],performance=pred['performance'],
                extra_counters=pred.get('extra_counters',{}),image_sha256=hashlib.sha256(package.image).hexdigest())
        if baseline is None:baseline=measurements
        speedups={model:baseline[model]['cycles']/m['cycles'] for model,m in measurements.items()}
        row=dict(feature=name,candidate=source_identity(candidate),measurements=measurements,speedups=speedups,
            geomean_speedup=math.exp(sum(math.log(v) for v in speedups.values())/len(speedups)),
            max_regression=max(1/v-1 for v in speedups.values()),wall_seconds=time.monotonic()-before)
        rows.append(row);write_json(folder/'prediction.json',row)
        print(json.dumps(dict(feature=name,speedups=speedups,geomean=row['geomean_speedup'])),flush=True)
    write_json(out/'summary.json',dict(status='model-screen-only',cases=rows,
        driver_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        initial_state='normalized empty cache; public released networks, no numerical or physical validation yet'))


if __name__=='__main__':main()
