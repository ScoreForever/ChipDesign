#!/usr/bin/env python3
"""Prepare an isolated, hashed source bundle for the project's Genus flow.

Only prepares local files. Upload/run on the configured course node explicitly;
never reuse historical area/timing results as evidence for a new RTL target.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

import sim_build

ROOT=sim_build.ROOT
FLOW=('flow.py','cdc_check.py','tool_worker.py','synth.tcl','npu_jtag_cdc.tcl')
RUNNER='''from pathlib import Path
import hashlib, json, socket, sys, time
root=Path(__file__).resolve().parent
source=root/'source'
sys.path.insert(0,str(source/'hardware/asic/optimize'))
from flow import libraries,synth,rtl_fingerprint,save
record=json.loads((root/'manifest.json').read_text())
for name,digest in record['files'].items():
    if hashlib.sha256((source/name).read_bytes()).hexdigest()!=digest:raise RuntimeError('staged source changed: '+name)
libs=libraries();out=root/'results';out.mkdir()
for key in ('std_lib','macro_lib'):
    if not libs[key].is_file():raise RuntimeError('missing library: '+key)
save(out/'inputs.json',dict(host=socket.gethostname(),started=time.time(),source=record,
    library_sha256={k:hashlib.sha256(libs[k].read_bytes()).hexdigest() for k in ('std_lib','macro_lib')},
    timing='TT 1.8V 25C, ideal 20ns core clock, scoped JTAG CDC, synthesis estimate only',
    debug='unconnected internal experimental debug counters may be optimized away'))
synth(out,libs)
if rtl_fingerprint()!=json.loads((out/'synthesis/rtl_sources.json').read_text())['sources_sha256']:
    raise RuntimeError('sources changed during synthesis')
save(out/'complete.json',dict(status='pass',finished=time.time()))
'''


def prepare(out,*,core=None,store=None,shared=None,label='baseline'):
    out=Path(out).resolve()
    if out.exists():raise ValueError('bundle output must be new')
    source=out/'source';source.mkdir(parents=True)
    files=set(sim_build.sources()+['hardware/soc/sim/filelists/chipdesign_nocpu.f',
        'hardware/soc/synth/scripts/soc_constraints.tcl'])
    files.update('hardware/asic/optimize/'+name for name in FLOW)
    files.update(str(p.relative_to(ROOT)) for base in ('hardware/npu/rtl','hardware/soc/rtl') for p in (ROOT/base).rglob('*.vh'))
    overrides={key:Path(value).resolve() for key,value in
        [('hardware/npu/rtl/npu_program_core.sv',core),('hardware/npu/rtl/npu_activation_store.sv',store),
         ('hardware/npu/rtl/npu_model_store.sv',shared)] if value}
    hashes={}
    for name in sorted(files):
        target=source/name;target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(overrides.get(name,ROOT/name),target)
        hashes[name]=hashlib.sha256(target.read_bytes()).hexdigest()
    manifest=dict(schema=1,label=label,files=hashes,top='my_soc_top',array='8x8',macros=2,
        memory='ra1shd',global_counters=True,operator_trace=False,wave_trace=False,clock_gating=False,
        note='synthesis screening; physical signoff and FPGA validation are separate gates')
    (out/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    (out/'run_synthesis.py').write_text(RUNNER)
    (out/'run_synthesis.sh').write_text('''#!/bin/bash
set -euo pipefail
. /home/s2400012892/chip-fullstack-2026/ChipDesign_main_eda_20261024_5204d3f/env.sh
cd -- "$(dirname -- "$0")"
exec python3 run_synthesis.py
''')
    return manifest


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--core',type=Path);p.add_argument('--store',type=Path);p.add_argument('--shared',type=Path);p.add_argument('--label',default='baseline')
    a=p.parse_args();m=prepare(a.output,core=a.core,store=a.store,shared=a.shared,label=a.label)
    print(json.dumps(dict(label=m['label'],files=len(m['files']),bundle=str(a.output.resolve()))))
