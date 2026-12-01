#!/usr/bin/env python3
"""Independent normalized-start RTL/model differential experiment."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import sys

import sim_build
import run_program_regression as regression
from npu_program import compile_model
from npu_cycles.core import simulate_normalized

ROOT=sim_build.ROOT
FIELDS=('cycle pc state m_valid m_addr m_ready m_rsp a_valid a_addr a_ready a_rsp '
        'w_valid w_addr w_mask w_ready issue post slot_busy slot_ready gstate lstate prepare memory_idle').split()


def check(out,*,only=None,memory='fpga_mem',fuse=True,schedule='auto',packaged=False,core_override=None,store_override=None,shared_override=None,candidate=None):
    out=Path(out).resolve();out.mkdir(parents=True,exist_ok=True)
    image=out/'core.vvp'
    if memory not in sim_build.MEMORY:raise ValueError('unsupported memory target')
    defines,extra_sources=sim_build.MEMORY[memory]
    sources=sim_build.sources()+extra_sources
    if core_override:
        sources=[str(Path(core_override).resolve()) if p=='hardware/npu/rtl/npu_program_core.sv' else p for p in sources]
    if store_override:
        sources=[str(Path(store_override).resolve()) if p=='hardware/npu/rtl/npu_activation_store.sv' else p for p in sources]
    if shared_override:
        sources=[str(Path(shared_override).resolve()) if p=='hardware/npu/rtl/npu_model_store.sv' else p for p in sources]
    paths=sources+['hardware/npu/tb/tb_rtl2sim_core.sv',
        'hardware/npu/scripts/rtl2sim_core_check.py','software/host/npu_program.py']
    paths += [str(p.relative_to(ROOT)) for p in (ROOT/'software/host/npu_cycles').glob('*.py')]
    run_model=simulate_normalized
    if candidate:
        candidate=Path(candidate).resolve()
        paths += [str(p) for p in candidate.glob('*.py')]
        identity=str(candidate).encode()+b''.join(p.read_bytes() for p in sorted(candidate.glob('*.py')))
        module_name='_rtl2sim_candidate_'+hashlib.sha256(identity).hexdigest()[:12]
        spec=importlib.util.spec_from_file_location(module_name,candidate/'__init__.py',submodule_search_locations=[str(candidate)])
        module=importlib.util.module_from_spec(spec);sys.modules[module_name]=module;spec.loader.exec_module(module)
        run_model=module.simulate
    hashes={p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in paths}
    flags=['-D'+define for define in defines]
    proc=subprocess.run(['iverilog','-g2012','-s','tb_rtl2sim_core',*flags,'-o',str(image),
        *sources,'hardware/npu/tb/tb_rtl2sim_core.sv'],cwd=ROOT,capture_output=True,text=True)
    (out/'compile.log').write_text(proc.stdout+proc.stderr)
    proc.check_returncode()
    rows=[]
    cases=list(regression.fixtures())
    if packaged:
        for path in sorted((ROOT/'software/zoo/pretrained').glob('*/model.json')):
            cases.append(('packaged_'+path.parent.name,json.loads(path.read_text()),None))
    for name,model,frame in cases:
        if only and name not in only:continue
        folder=out/name;folder.mkdir(exist_ok=True)
        package=compile_model(model,fuse=fuse,schedule=schedule);package.save(folder)
        mem=bytearray(16384);mem[16384-len(package.image):]=package.image
        (folder/'memory.hex').write_text(''.join(f'{v:08x}\n' for v in struct.unpack('<4096I',mem)))
        m=package.manifest
        config=[m[k] for k in ('model_bytes','op_count','input_base','input_bytes','output_base','output_bytes')]+[int(m['input_dtype']=='i32')]
        (folder/'config.hex').write_text(''.join(f'{v:08x}\n' for v in config))
        proc=subprocess.run(['vvp',str(image),f'+MEM={folder/"memory.hex"}',f'+CFG={folder/"config.hex"}'],
                            cwd=ROOT,capture_output=True,text=True,timeout=120)
        (folder/'rtl.log').write_text(proc.stdout+proc.stderr);proc.check_returncode()
        reference=[dict(zip(FIELDS,map(int,l.split()[1:]))) for l in proc.stdout.splitlines() if l.startswith('EVENT ')]
        perf=[int(l.split()[2]) for l in proc.stdout.splitlines() if l.startswith('PERF ')]
        extras={l.split()[1]:int(l.split()[2]) for l in proc.stdout.splitlines() if l.startswith('FEATURE ')}
        pred=run_model(package,memory=memory,trace=True,max_cycles=1000000)
        first=None
        for i,(a,b) in enumerate(zip(reference,pred['events'])):
            diff={k:[a[k],b[k]] for k in FIELDS if a[k]!=b[k]}
            if diff:first=dict(cycle=i,diff=diff);break
        row=dict(case=name,rtl_cycles=len(reference),model_cycles=pred['cycles'],
                 counter_delta=[p-r for p,r in zip(pred['performance'],perf)],first_difference=first,
                 extra_counters=dict(rtl=extras,model=pred.get('extra_counters',{})),
                 exact=first is None and len(reference)==pred['cycles'] and pred['performance']==perf
                       and extras==pred.get('extra_counters',{}))
        # Preserve all RTL samples; keep only the first differing model window.
        events=pred.pop('events')
        pred['event_digest']=hashlib.sha256(json.dumps(events,separators=(',',':')).encode()).hexdigest()
        if first:pred['difference_window']=events[max(0,first['cycle']-8):first['cycle']+9]
        (folder/'prediction.json').write_text(json.dumps(pred,indent=1)+'\n')
        rows.append(row);print(json.dumps(row),flush=True)
    if hashes!={p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in paths}:
        raise RuntimeError('sources changed during differential run')
    (out/'summary.json').write_text(json.dumps(rows,indent=2)+'\n')
    (out/'identity.json').write_text(json.dumps(dict(hashes=hashes,memory=memory,fuse=fuse,schedule=schedule,
        initial_state='resident package, zero activation SRAM, empty cache and queues; no upload/validation'),indent=2)+'\n')
    return rows


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--only');p.add_argument('--memory',choices=tuple(sim_build.MEMORY),default='fpga_mem')
    p.add_argument('--no-fuse',action='store_true');p.add_argument('--schedule',choices=('off','on','auto'),default='auto')
    p.add_argument('--packaged-models',action='store_true')
    p.add_argument('--core-override',type=Path);p.add_argument('--store-override',type=Path);p.add_argument('--candidate',type=Path)
    p.add_argument('--shared-override',type=Path)
    a=p.parse_args();rows=check(a.output,only=set(a.only.split(',')) if a.only else None,memory=a.memory,fuse=not a.no_fuse,schedule=a.schedule,packaged=a.packaged_models,core_override=a.core_override,store_override=a.store_override,shared_override=a.shared_override,candidate=a.candidate)
    sys.exit(0 if rows and all(r['exact'] for r in rows) else 1)
