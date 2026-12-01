"""Search budgets, legal schedules and lifetime-constrained placements."""
import copy
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'hardware/npu/scripts'),str(ROOT/'software/host')]
from npu_dse import search,compile_candidate
from run_program_regression import fixtures


class CompilerSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.model=next(m for n,m,_ in fixtures() if n=='strided')

    def test_budget_and_input_immutability(self):
        original=copy.deepcopy(self.model)
        result=search(self.model,budget=4)
        rows=result['report']['candidates']
        self.assertLessEqual(len(rows),4)
        self.assertGreaterEqual(result['report']['predicted_speedup'],1)
        self.assertEqual(self.model,original)
        self.assertEqual(len({r['image_hash'] for r in rows}),len(rows))

    def test_schedule_and_live_overlap_rejection(self):
        spec=dict(fuse=True,schedule='off',skew={'0':[1,2,3,4,5]})
        package=compile_candidate(self.model,spec)
        self.assertEqual(struct.unpack_from('<II',package.image,52),(0x54321,1<<31))
        spec['skew']['0']=[1,2,3,4,16]
        with self.assertRaisesRegex(ValueError,'offsets'):compile_candidate(self.model,spec)
        with self.assertRaisesRegex(ValueError,'overlaps live'):
            compile_candidate(self.model,dict(fuse=True,schedule='auto',placement={'x':0,'b':0}))

    def test_cli_exports_report_and_rejects_unmodeled_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder=Path(temporary);model=folder/'model.json';model.write_text(json.dumps(self.model))
            command=[sys.executable,str(ROOT/'software/host/npu_program.py'),str(model),
                     '--output',str(folder/'package'),'--dse-budget','1']
            subprocess.run(command,check=True,capture_output=True,text=True)
            report=json.loads((folder/'package/dse_report.json').read_text())
            self.assertEqual(report['selected'],report['baseline'])
            self.assertEqual(report['candidates'][0]['image_hash'],__import__('hashlib').sha256((folder/'package/model.bin').read_bytes()).hexdigest())
            rejected=subprocess.run(command+['--cols','4'],capture_output=True,text=True)
            self.assertNotEqual(rejected.returncode,0)
            self.assertIn('DSE requires the 8x8',rejected.stderr)


if __name__=='__main__':unittest.main()
