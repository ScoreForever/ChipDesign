"""Compare all memory handshake/control edges against unchanged production RTL."""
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
from npu_cycles.memory import ActivationStore, MemoryInputs

FIELDS=('state count head tail read_ready write_ready side_ready rsp_valid '
        'side_rsp_valid idle sram_en sram_we sram_addr side_fire side_wait hit0 hit1').split()


@unittest.skipUnless(shutil.which('iverilog') and shutil.which('vvp'), 'requires Icarus')
class MemoryDifferentialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.directory=Path(cls.tmp.name)
        cls.image=cls.directory/'memory.vvp'
        subprocess.run(['iverilog','-g2012','-s','tb_rtl2sim_memory','-o',str(cls.image),
                        'hardware/npu/rtl/npu_activation_store.sv','hardware/npu/tb/tb_rtl2sim_memory.sv'],
                       cwd=ROOT,check=True,capture_output=True,text=True,timeout=30)

    def test_seeded_backpressure_cache_rmw_and_side_port(self):
        observed=set(); both_macros=0; conflicts=0; held=0
        for seed in (7,31,113):
            with self.subTest(seed=seed):
                rng=random.Random(seed);model=ActivationStore(); stimuli=[]; expected=[]
                pending_r=pending_w=pending_s=None
                for cycle in range(2500):
                    reset=cycle in (0,911,1901)
                    if reset:pending_r=pending_w=pending_s=None
                    # Hold requests under backpressure. The realized stimulus
                    # table is fixed before the independent RTL run.
                    addresses=(0,1,7,8,15,16,127,128,16376,16383,16384,16391,16400)
                    if pending_r is None and rng.random()<.7:pending_r=rng.choice(addresses)
                    if pending_w is None and rng.random()<.75:
                        pending_w=(rng.choice(addresses),rng.choice((1,2,3,15,85,255)))
                    if pending_s is None and rng.random()<.6:pending_s=rng.choice((0,8,16384,16400))
                    inp=MemoryInputs(reset=reset,read_valid=pending_r is not None,read_addr=pending_r or 0,
                        rsp_ready=rng.random()<.8,write_valid=pending_w is not None,
                        write_addr=pending_w[0] if pending_w else 0,write_mask=pending_w[1] if pending_w else 0,
                        flush=cycle%37==0,side_valid=pending_s is not None,side_addr=pending_s or 0)
                    out=model.step(inp);stimuli.append(inp);expected.append(out)
                    observed.add(out['state']);held+=out['state']==model.HELD
                    both_macros+=out['sram_en'] and out['side_fire']
                    conflicts+=inp.side_valid and not out['side_ready']
                    if out['read_ready']:pending_r=None
                    if out['write_ready']:pending_w=None
                    if out['side_ready']:pending_s=None
                path=self.directory/f'stim{seed}.txt'
                path.write_text(''.join(' '.join(str(int(v)) for v in astuple(i))+'\n' for i in stimuli))
                proc=subprocess.run(['vvp',str(self.image),f'+STIM={path}'],cwd=ROOT,check=True,
                                    capture_output=True,text=True,timeout=30)
                lines=[l for l in proc.stdout.splitlines() if l.startswith('EVENT ')]
                self.assertEqual(len(lines),len(expected))
                for cycle,(line,exp) in enumerate(zip(lines,expected)):
                    values=list(map(int,line.split()[2:]))
                    actual=dict(zip(FIELDS,values))
                    self.assertEqual(actual,exp,f'seed={seed} edge={cycle} input={stimuli[cycle]}')
        self.assertEqual(observed,set(range(6)))
        self.assertGreater(both_macros,0)
        self.assertGreater(conflicts,0)
        self.assertGreater(held,0)


if __name__=='__main__':unittest.main()
