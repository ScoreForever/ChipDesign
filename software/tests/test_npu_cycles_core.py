"""Independent RTL checks for masks, same-edge slot release and schedule variants."""
import contextlib
import io
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'hardware/npu/scripts'))
from rtl2sim_core_check import check


@unittest.skipUnless(shutil.which('iverilog') and shutil.which('vvp'),'Icarus RTL tools required')
class CoreDifferentialTests(unittest.TestCase):
    def test_boundary_cases_and_distinct_targets(self):
        with tempfile.TemporaryDirectory() as temporary, contextlib.redirect_stdout(io.StringIO()):
            rows=[]
            for memory,fuse,schedule in [('fpga_mem',True,'on'),('behavioral',False,'off')]:
                rows.extend(check(Path(temporary)/memory,only={'strided','residual_add','dwconv','tiny_padded'},
                                  memory=memory,fuse=fuse,schedule=schedule))
            self.assertEqual(len(rows),8)
            self.assertTrue(all(r['exact'] for r in rows),[r for r in rows if not r['exact']])


if __name__=='__main__':unittest.main()
