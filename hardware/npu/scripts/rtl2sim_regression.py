#!/usr/bin/env python3
"""Run the existing full regression against isolated Sim2RTL source overrides.

Only compiler source arguments and the optional program-simulator launcher are
substituted. Existing numerical, protocol, negative and stress checks stay intact.
Block benches retain Icarus; Verilator accelerates the two full program builds.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

import run_program_regression as regression
import sim_build

ROOT=sim_build.ROOT


def run(out,*,core=None,store=None,shared=None,memory='fpga_mem',backend='verilator'):
    out=Path(out).resolve()
    if out.exists() or not out.is_relative_to(ROOT/'build'):raise ValueError('use a new build/ output')
    if backend=='verilator' and memory=='ra1shd':raise ValueError('macro tristates require Icarus')
    out.mkdir(parents=True)
    overrides={key:str(Path(value).resolve()) for key,value in
        [('hardware/npu/rtl/npu_program_core.sv',core),('hardware/npu/rtl/npu_activation_store.sv',store),
         ('hardware/npu/rtl/npu_model_store.sv',shared)] if value}
    paths=set(sim_build.watched_sources(memory)+list(overrides.values()))
    paths.update(str(p) for base in ('software/host','hardware/npu/tb','hardware/soc/sim/tb')
                 for p in (ROOT/base).rglob('*') if p.suffix in ('.py','.sv','.vh'))
    paths.update(str(p) for p in (ROOT/'hardware/npu/scripts').glob('*.py'))
    paths.update(str(p) for p in (ROOT/'software/zoo/pretrained').glob('*/*.json'))
    def hashes():return {p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in sorted(paths)}
    before=hashes();original=regression.run;launchers={};commands=[]
    def launch(command,log):
        command=list(map(str,command))
        if command[0]=='iverilog':
            command=[overrides.get(v,v) for v in command]
            if backend=='verilator' and command[command.index('-s')+1]=='tb_npu_program':
                image=command[command.index('-o')+1];native=image+'.native'
                command=['verilator','--binary','--timing','--assert','--top-module','tb_npu_program',
                    '-Wno-fatal','-j','4','--Mdir',image+'.obj','-o',native,*command[6:]]
                launchers[image]=native
        elif command[0]=='vvp' and command[1] in launchers:command=[launchers[command[1]],*command[2:]]
        commands.append(dict(command=command,log=str(log)))
        return original(command,log)
    regression.run=launch;argv=sys.argv;started=time.monotonic();status='failed';error=None
    try:
        sys.argv=['run_program_regression.py','--output',str(out),'--packaged-models','--jobs','2']
        if memory=='fpga_mem':sys.argv+=['--define','CHIPDESIGN_FPGA_MEM']
        elif memory=='ra1shd':sys.argv+=['--macro-model',str(ROOT/sim_build.RA1SHD_MODEL)]
        regression.main()
        # Remaining released golden inputs exercise data changes after the first
        # frame. Each call independently checks every numerical write twice.
        frames=[];image=out/'program_8_False.vvp'
        for path in sorted((ROOT/'software/zoo/pretrained').glob('*/model.json')):
            model=json.loads(path.read_text());gold=json.loads((path.parent/'golden.json').read_text())
            for index,frame in enumerate(gold['frames'][1:],1):
                frames.append(regression.simulate(out,image,f'packaged_{path.parent.name}_frame{index}',model,frame['input'],8,True,False))
        (out/'remaining_frames.json').write_text(json.dumps(frames,indent=2)+'\n')
        if hashes()!=before:raise RuntimeError('sources changed during full regression')
        status='pass'
    except Exception as exc:
        error=repr(exc);raise
    finally:
        regression.run=original;sys.argv=argv
        result=dict(status=status,error=error,memory=memory,backend=backend,
            seconds=time.monotonic()-started,overrides=overrides,sources_sha256=before,commands=commands)
        (out/'receipt.json').write_text(json.dumps(result,indent=2)+'\n')
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--core',type=Path);p.add_argument('--store',type=Path);p.add_argument('--shared',type=Path)
    p.add_argument('--memory',choices=('fpga_mem','behavioral','ra1shd'),default='fpga_mem')
    p.add_argument('--backend',choices=('icarus','verilator'),default='verilator')
    a=p.parse_args();result=run(a.output,core=a.core,store=a.store,shared=a.shared,memory=a.memory,backend=a.backend)
    print(json.dumps({k:result[k] for k in ('status','memory','backend','seconds')}))
