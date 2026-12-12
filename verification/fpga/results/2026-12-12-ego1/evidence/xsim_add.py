"""Run existing hardware Add test with Vivado XSim as simulator, preserving all checks."""
from pathlib import Path
import os,sys,tempfile,shutil,subprocess,unittest
root=Path.cwd()
out=Path(__file__).resolve().parent
sys.path[:0]=[str(root),str(root/'hardware/npu/scripts')]
from software.tests.test_compiler_coopt import HardwareAddAndFusionTests
import run_program_regression as reg
v=Path('D:/Project/Vivado/2025.2/Vivado/bin')
stage=Path(tempfile.mkdtemp(prefix='ego1_add_xsim_'))
def run(name,*args):
    command = ' '.join([str(v/(name+'.bat')), *['"'+a+'"' if '=' in a else a for a in args]])
    p=subprocess.run(command,cwd=stage,stdout=subprocess.PIPE,stderr=subprocess.STDOUT, text=True,errors='replace',timeout=180)
    print(p.stdout)
    if p.returncode or 'Fatal:' in p.stdout or 'FATAL:' in p.stdout: raise RuntimeError(p.stdout[-2500:])
    return p.stdout
idx=0
def simulator(cmd,log):
    global idx
    if cmd[0]=='iverilog':
        if idx==0:
            files=[]
            for s in cmd[cmd.index('-o')+2:]:
                shutil.copy2(root/s,stage)
                files.append(Path(s).name)
            run('xvlog','-sv','-d','CHIPDESIGN_FPGA_MEM',*files)
            run('xelab','tb_npu_program','-s','add_tb')
        return
    assert cmd[0]=='vvp'
    idx+=1
    args=[]
    for opt in cmd[2:]:
        k,x=opt[1:].split('=',1)
        if k in ('TRACE','EVENTS'):
            shutil.copy2(root/x,stage)
            x=Path(x).name
        args+=['-testplusarg',k+'='+x]
    result=run('xsim','add_tb',*args,'-runall')
    (out/f'add_{idx}.log').write_text(result)
    return result
reg.run=simulator
result=unittest.TextTestRunner(verbosity=2).run(HardwareAddAndFusionTests('test_hardware_add_rtl_bit_exact'))
sys.exit(0 if result.wasSuccessful() and idx==3 else 1)
