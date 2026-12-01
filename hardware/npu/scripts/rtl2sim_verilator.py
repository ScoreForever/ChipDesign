#!/usr/bin/env python3
"""Compile the real program bench with Verilator and replay checked host traces.

Every inference keeps the existing numerical write checks. Optional Icarus A/B
uses the exact same command trace, expected writes, defines and source snapshot.
Build time and simulation time are reported separately.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

import sim_build
from rtl2sim_collect import canonical_hash,digest,write_json

ROOT=sim_build.ROOT


def metrics(stdout):
    if 'PASS program' not in stdout or 'FATAL:' in stdout:raise RuntimeError('numerical RTL replay did not pass')
    cycles=[int(v) for addr,v in re.findall(r'METRIC reg=([0-9a-f]+) value=(\d+)',stdout) if int(addr,16)==0x38]
    counters=[int(v) for _,v in re.findall(r'PERF reg=([0-9a-f]+) value=(\d+)',stdout)]
    if len(cycles)!=2 or len(counters)!=48:raise ValueError('incomplete cycle/counter capture')
    return cycles,[counters[:24],counters[24:]]


def build(out,*,memory='fpga_mem',core_override=None,store_override=None,shared_override=None,icarus=False):
    out=Path(out).resolve();out.mkdir(parents=True,exist_ok=True)
    executable=out/('program.vvp' if icarus else 'program_sim')
    command=sim_build.program_tb_command(executable,memory=memory,tile=16)
    for original,replacement in [('hardware/npu/rtl/npu_program_core.sv',core_override),
                                 ('hardware/npu/rtl/npu_activation_store.sv',store_override),
                                 ('hardware/npu/rtl/npu_model_store.sv',shared_override)]:
        if replacement:
            command[command.index(original)]=str(Path(replacement).resolve())
    if not icarus:
        command=['verilator','--binary','--timing','--assert','--top-module','tb_npu_program',
            '-Wno-fatal','-j','4','--Mdir',str(out/'obj'),'-o',str(executable),*command[6:]]
    before=time.monotonic()
    with (out/'compile.log').open('w') as log:
        subprocess.run(command,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,check=True,timeout=240)
    return executable,dict(seconds=time.monotonic()-before,command=command)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--reference',required=True,type=Path,help='root with collected split directories')
    p.add_argument('--seal',required=True,type=Path);p.add_argument('--output',required=True,type=Path)
    p.add_argument('--only',help='comma-separated case ids');p.add_argument('--compare-icarus',action='store_true')
    a=p.parse_args();out=a.output.resolve()
    if out.exists() or not out.is_relative_to(ROOT/'build'):p.error('use a new build/ output')
    seal=json.loads(a.seal.read_text());body={k:v for k,v in seal.items() if k!='seal_id'}
    if canonical_hash(body)!=seal['seal_id']:raise ValueError('seal hash mismatch')
    memory=seal['memory'];paths=sim_build.watched_sources(memory)
    # Replay can use a historical collector version, but never changed RTL/TB.
    if any(digest(ROOT/name)!=seal['hashes']['evaluator'][name] for name in paths):
        raise ValueError('RTL or program testbench differs from reference seal')
    overrides=seal.get('rtl_override',seal['hashes'].get('rtl_override',{}))
    if any(digest(name)!=value for name,value in overrides.items()):raise ValueError('experimental RTL changed')
    hashes={str(ROOT/name):digest(ROOT/name) for name in paths};hashes.update(overrides)
    out.mkdir(parents=True);engines={};builds={}
    for engine in (['verilator','icarus'] if a.compare_icarus else ['verilator']):
        engines[engine],builds[engine]=build(out/engine,memory=memory,
            core_override=seal.get('core_override'),store_override=seal.get('store_override'),shared_override=seal.get('shared_override'),icarus=engine=='icarus')
    selected=set(a.only.split(',')) if a.only else None;rows=[]
    for split in ('train','validation','holdout'):
        reference=a.reference/split
        if not (reference/'summary.json').is_file():continue
        meta=json.loads((reference/'summary.json').read_text())
        if meta['status']!='pass' or meta['seal_id']!=seal['seal_id'] or digest(reference/'results.jsonl')!=meta['results_sha256']:
            raise ValueError('reference receipt mismatch')
        for line in (reference/'results.jsonl').read_text().splitlines():
            case=json.loads(line)
            if selected and case['id'] not in selected:continue
            folder=(reference/case['log']).resolve().parent
            trace,events=folder/'commands.txt',folder/'writes.hex'
            inputs={str(path):digest(path) for path in (trace,events)}
            args=[f'+TRACE={trace.relative_to(ROOT)}',f'+EVENTS={events.relative_to(ROOT)}',f'+EVENT_COUNT={case["checked_write_events"]}']
            row=dict(id=case['id'],split=split,cycles=case['cycles'],input_sha256=inputs,engines={})
            for engine,executable in engines.items():
                command=(['vvp',str(executable)] if engine=='icarus' else [str(executable)])+args
                before=time.monotonic();proc=subprocess.run(command,cwd=ROOT,capture_output=True,text=True,check=True,timeout=180)
                elapsed=time.monotonic()-before
                (out/f'{case["id"]}_{engine}.log').write_text(proc.stdout+proc.stderr)
                if metrics(proc.stdout)!=(case['cycles'],case['performance']):raise ValueError('engine disagrees with sealed counters: '+case['id'])
                row['engines'][engine]=dict(seconds=elapsed,checked_write_events=case['checked_write_events'])
            if any(digest(path)!=value for path,value in inputs.items()):raise ValueError('trace inputs changed')
            rows.append(row);print(json.dumps(row),flush=True)
    if not rows:raise ValueError('no replay cases')
    if any(digest(path)!=value for path,value in hashes.items()):raise ValueError('sources changed during replay')
    times={engine:sum(row['engines'][engine]['seconds'] for row in rows) for engine in engines}
    report=dict(status='pass',builds=builds,simulation_seconds=times,cases=rows,sources_sha256=hashes,
                reference_seal_id=seal['seal_id'],memory=memory)
    if a.compare_icarus:
        report['simulation_speedup']=times['icarus']/times['verilator']
        report['build_plus_simulation_speedup']=(times['icarus']+builds['icarus']['seconds'])/(times['verilator']+builds['verilator']['seconds'])
    write_json(out/'summary.json',report)
    print(json.dumps({k:v for k,v in report.items() if k not in ('cases','sources_sha256','builds')},indent=2))


if __name__=='__main__':main()
