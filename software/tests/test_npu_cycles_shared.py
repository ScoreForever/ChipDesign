"""Full shared-store port timing against three unchanged RTL build variants."""
from dataclasses import astuple
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'software/host'))
from npu_cycles.memory import SharedInputs,SharedStore

FIELDS=('model_read_ready model_rsp_valid model_write_ready read_ready rsp_valid write_ready idle '
        'model_dirty base_ready store_state store_count sram_en sram_we sram_addr side_fire').split()


@unittest.skipUnless(shutil.which('iverilog') and shutil.which('vvp'),'requires Icarus')
class SharedStoreDifferentialTests(unittest.TestCase):
    def test_all_memory_variants(self):
        for memory in ('behavioral','fpga_mem','ra1shd'):
            with self.subTest(memory=memory),tempfile.TemporaryDirectory() as directory:
                folder=Path(directory);image=folder/'shared.vvp'
                flags=['-DCHIPDESIGN_FPGA_MEM'] if memory=='fpga_mem' else []
                if memory=='ra1shd':flags=['-DNPU_USE_RA1SHD_ACTIVATION','hardware/npu/tb/ra1shd_functional_model.sv']
                subprocess.run(['iverilog','-g2012','-s','tb_rtl2sim_shared','-o',str(image),*flags,
                    'hardware/npu/rtl/npu_model_store.sv','hardware/npu/rtl/npu_activation_store.sv',
                    'hardware/npu/tb/tb_rtl2sim_shared.sv'],cwd=ROOT,check=True,capture_output=True,text=True,timeout=30)
                rng=random.Random(47);model=SharedStore(memory);stimuli=[];expected=[]
                pending_r=pending_w=pending_mr=pending_mw=None
                dirty=delayed=0
                for cycle in range(3000):
                    reset=cycle in (0,1231,2501)
                    if reset:pending_r=pending_w=pending_mr=pending_mw=None
                    if pending_r is None and rng.random()<.6:pending_r=rng.choice((0,7,128,16383,16384,16401))
                    if pending_w is None and rng.random()<.6:pending_w=(rng.choice((0,1,7,8,16384)),rng.choice((1,3,255)))
                    if pending_mr is None and rng.random()<.7:pending_mr=rng.randrange(0,64,2)
                    if pending_mw is None and cycle%43==0:pending_mw=rng.randrange(0,64,4)
                    inp=SharedInputs(reset=reset,model_bytes=1024 if cycle<1500 else 2048,
                        model_read=pending_mr is not None,model_read_addr=pending_mr or 0,
                        model_write=pending_mw is not None,model_write_addr=pending_mw or 0,
                        read_valid=pending_r is not None,read_addr=pending_r or 0,rsp_ready=rng.random()<.8,
                        write_valid=pending_w is not None,write_addr=pending_w[0] if pending_w else 0,
                        write_mask=pending_w[1] if pending_w else 0,flush=cycle%29==0)
                    out=model.step(inp);stimuli.append(inp);expected.append(out)
                    dirty+=out['model_dirty'];delayed+=not out['base_ready']
                    if out['read_ready']:pending_r=None
                    if out['write_ready']:pending_w=None
                    if out['model_read_ready']:pending_mr=None
                    if out['model_write_ready']:pending_mw=None
                path=folder/'stim.txt'
                path.write_text(''.join(' '.join(str(int(v)) for v in astuple(i))+'\n' for i in stimuli))
                proc=subprocess.run(['vvp',str(image),f'+STIM={path}'],cwd=ROOT,check=True,capture_output=True,text=True,timeout=30)
                lines=[l for l in proc.stdout.splitlines() if l.startswith('EVENT ')]
                self.assertEqual(len(lines),len(expected))
                for cycle,(line,exp) in enumerate(zip(lines,expected)):
                    actual=dict(zip(FIELDS,map(int,line.split()[2:])))
                    self.assertEqual(actual,exp,f'{memory} edge={cycle} input={stimuli[cycle]}')
                self.assertGreater(dirty,0)
                if memory=='fpga_mem':self.assertGreater(delayed,0)


if __name__=='__main__':unittest.main()
