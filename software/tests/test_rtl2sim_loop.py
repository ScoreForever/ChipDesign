"""Selection must not use holdout scores, and history edits must be detectable."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'hardware/npu/scripts'))
from rtl2sim_loop import append,read_ledger,best,audit,record
from rtl2sim_compare import summarize


class ControllerTests(unittest.TestCase):
    def test_deadband_keeps_parent_and_raw_outlier_still_fails_gate(self):
        def candidate(name,errors):
            summary=summarize([dict(absolute_error=e,ratio=1+e,search_error=0 if e<.01 else e,
                counters_complete=True,predicted=100*(1+e),rtl=100) for e in errors])
            return dict(kind='candidate',name=name,status='pass',validation=summary)
        parent=candidate('parent',[.009,.008]);noise=candidate('noise',[.001,.001])
        self.assertGreater(parent['validation']['geomean_ratio'],noise['validation']['geomean_ratio'])
        self.assertEqual(best([parent,noise])['name'],'parent')
        passing=candidate('passing',[.02]*20)
        outlier=candidate('outlier',[0]*19+[.04])
        self.assertLess(outlier['validation']['search_geomean_ratio'],passing['validation']['search_geomean_ratio'])
        self.assertEqual(best([outlier,passing])['name'],'passing')

    def test_parent_requires_all_counters_and_ignores_holdout(self):
        def candidate(name,ratio,complete):
            return dict(kind='candidate',name=name,status='pass',validation=dict(
                geomean_ratio=ratio,max_error=ratio-1,count=4,complete_counter_runs=complete))
        records=[candidate('incomplete',1,0),candidate('winner',1.01,4),candidate('slower',1.02,4),
                 dict(kind='holdout',name='slower',status='pass',validation={'geomean_ratio':1})]
        self.assertEqual(best(records)['name'],'winner')

    def test_edit_or_removal_breaks_hash_chain(self):
        with tempfile.TemporaryDirectory() as t:
            path=Path(t)/'ledger.jsonl'
            a=append(path,[],dict(kind='candidate',name='a'))
            append(path,[a],dict(kind='candidate',name='b'))
            self.assertEqual(len(read_ledger(path)),2)
            original=path.read_text()
            rows=original.splitlines();data=json.loads(rows[0]);data['name']='edited'
            path.write_text(json.dumps(data)+'\n'+rows[1]+'\n')
            with self.assertRaisesRegex(ValueError,'hash chain'):read_ledger(path)
            path.write_text(rows[1]+'\n')
            with self.assertRaisesRegex(ValueError,'hash chain'):read_ledger(path)

    def test_holdout_consumption_closes_search_even_after_failure(self):
        rows=[dict(kind='holdout',status='consumed')]
        with self.assertRaisesRegex(ValueError,'already consumed'):audit(SimpleNamespace(),rows,{})
        with self.assertRaisesRegex(ValueError,'closed after holdout'):record(SimpleNamespace(),rows,{})


if __name__=='__main__':unittest.main()
