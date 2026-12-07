"""Physical descriptor decoding and honest incomplete-model reporting."""
from pathlib import Path
import copy
import sys
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'software/host'),str(ROOT/'hardware/npu/scripts')]
from npu_program import compile_model
from npu_cycles import simulate_baseline as simulate
from rtl2sim_compare import compare, summarize


class CycleBaselineTests(unittest.TestCase):
    def test_fc_k_tail_and_channel_tail(self):
        model=dict(input=dict(name='x',shape=[1,1,9]),nodes=[
            dict(op='FC',input='x',output='y',channels=9,weights=[1]*81,bias=[0]*9)])
        result=simulate(compile_model(model))
        self.assertEqual(result['performance'][12],4)  # two K groups, two OC tiles
        self.assertEqual(result['performance'][20],9)  # nine i32 outputs
        self.assertEqual(result['cycles'],9)
        self.assertIsNone(result['performance'][14])
        self.assertEqual(result['fidelity'],'uncalibrated-service-estimate')

    def test_rowpad_uses_one_group_per_kernel_row(self):
        model=dict(input=dict(name='x',shape=[3,3,1]),nodes=[
            dict(op='Conv',input='x',output='y',channels=1,kernel=3,weights=[1]*9,bias=[0])])
        self.assertEqual(simulate(compile_model(model))['performance'][12],3)

    def test_packed_post_count_is_pairs_not_lanes(self):
        model=dict(input=dict(name='x',shape=[1,1,9]),nodes=[dict(op='ReLU',input='x',output='y')])
        self.assertEqual(simulate(compile_model(model))['performance'][20],5)

    def test_unknown_events_and_subpercent_error_remain_visible(self):
        pred=dict(image_hash='same',cycles=100,performance=[100]+[None]*23)
        ref=dict(image_hash='same',cycles=[101],performance=[[101]+[0]*23])
        row=compare(pred,ref)[0]
        self.assertGreater(row['absolute_error'],0)
        self.assertFalse(row['counters_complete'])
        self.assertIsNone(row['counter_delta']['writes'])
        self.assertFalse(summarize([row])['cycle_exact_certified'])

    def test_mismatched_identity_and_truncated_reference_fail(self):
        pred=dict(image_hash='a',cycles=10,performance=[10]+[None]*23)
        ref=dict(image_hash='b',cycles=[10],performance=[[10]+[0]*23])
        with self.assertRaisesRegex(ValueError,'identity'):
            compare(pred,ref)
        ref['image_hash']='a';ref['performance']=[]
        with self.assertRaisesRegex(ValueError,'reference runs'):
            compare(pred,ref)


if __name__=='__main__':
    unittest.main()
