"""Known structural changes are translated narrowly, unsupported edits fail closed."""
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'hardware/npu/scripts'))
from rtl2sim_incremental import adapt_credit_guard
from rtl2sim_sandbox import candidate_sources


class IncrementalAdapterTests(unittest.TestCase):
    def test_real_sources_change_only_the_credit_guard(self):
        sources=candidate_sources(ROOT/'software/host/npu_cycles')
        rtl=(ROOT/'hardware/npu/rtl/npu_program_core.sv').read_text().replace('localparam LQ=3;','localparam LQ=1;')
        updated,decision=adapt_credit_guard(sources,rtl)
        self.assertEqual(decision['new_model_depth'],1)
        self.assertEqual([k for k in sources if sources[k]!=updated[k]],['core.py'])
        self.assertIn(b'self.lout+self.lqueue<3',sources['core.py'])
        self.assertIn(b'self.lout+self.lqueue<1',updated['core.py'])

    def test_ambiguous_and_wider_queue_edits_rejected(self):
        sources=candidate_sources(ROOT/'software/host/npu_cycles')
        for rtl in ('localparam LQ=4;','localparam LQ=1; localparam LQ=2;','localparam LQ=DEPTH;'):
            with self.assertRaises(ValueError):adapt_credit_guard(sources,rtl)


if __name__=='__main__':unittest.main()
