"""Evaluator integrity and independent-package checks; no simulator under test."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'hardware/npu/scripts'))
import rtl2sim_collect as c


class ReferenceCollectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.suite = Path(self.temp.name) / 'suite'
        self.manifest = c.prepare(self.suite)

    def test_split_grouping_and_training_size(self):
        c.validate_splits(self.manifest)
        self.assertGreaterEqual(sum(x['split']=='train' for x in self.manifest['cases']), 15)
        self.assertLessEqual(sum(x['split']=='train' for x in self.manifest['cases']), 30)
        for split in ('validation', 'holdout'):
            self.assertTrue(any(x['split']==split for x in self.manifest['cases']))
        broken = copy.deepcopy(self.manifest)
        first = broken['cases'][0]
        broken['cases'].append(dict(first, id='leak', directory='leak', split='holdout'))
        with self.assertRaisesRegex(ValueError, 'leaked'):
            c.validate_splits(broken)

    def test_geometry_and_weights_do_not_create_new_family(self):
        model = json.loads((self.suite/'one_mac_f1/case.json').read_text())['model']
        changed = copy.deepcopy(model)
        changed['input']['shape'] = [2, 2, 1]
        changed['nodes'][0]['weights'][0] += 1
        self.assertEqual(c.family(model), c.family(changed))

    def test_package_mutation_rejected(self):
        folder = self.suite / 'one_mac_f1'
        c.load_case(folder)
        path = folder / 'model.bin'
        image = bytearray(path.read_bytes()); image[-1] ^= 1; path.write_bytes(image)
        with self.assertRaisesRegex(ValueError, 'does not match'):
            c.load_case(folder)

    def test_seal_detects_input_mutation(self):
        path = Path(self.temp.name)/'seal.json'
        c.seal(self.suite, 'fpga_mem', path)
        c.verify_seal(self.suite, path)
        case = self.suite/'one_mac_f1/case.json'
        data=json.loads(case.read_text()); data['input'][0] ^= 1; c.write_json(case, data)
        with self.assertRaisesRegex(ValueError, 'changed since sealing'):
            c.verify_seal(self.suite, path)

    def test_seal_itself_cannot_be_silently_changed(self):
        path = Path(self.temp.name)/'seal.json'
        c.seal(self.suite, 'fpga_mem', path)
        data=json.loads(path.read_text()); data['memory']='ra1shd'; c.write_json(path,data)
        with self.assertRaisesRegex(ValueError, 'seal content hash'):
            c.verify_seal(self.suite, path)
        with self.assertRaisesRegex(ValueError, 'overwrite'):
            c.seal(self.suite, 'fpga_mem', path)

    def test_forged_topology_identity_rejected(self):
        self.manifest['cases'][0]['family']='forged'
        c.write_json(self.suite/'suite.json', self.manifest)
        with self.assertRaisesRegex(ValueError, 'topology does not match'):
            c.snapshot(self.suite, 'fpga_mem')

    def test_experimental_target_is_part_of_seal(self):
        root=Path(self.temp.name);target=root/'variant.sv'
        target.write_text('module variant; endmodule\n')
        sealed=c.seal(self.suite,'fpga_mem',root/'seal.json',target)
        self.assertEqual(sealed['core_override'],str(target.resolve()))
        c.verify_seal(self.suite,root/'seal.json')
        target.write_text('module changed; endmodule\n')
        with self.assertRaisesRegex(ValueError,'changed since sealing'):
            c.verify_seal(self.suite,root/'seal.json')

    def test_core_and_store_overrides_are_both_frozen(self):
        root=Path(self.temp.name);core=root/'core.sv';store=root/'store.sv'
        core.write_text('module core; endmodule\n');store.write_text('module store; endmodule\n')
        sealed=c.seal(self.suite,'fpga_mem',root/'both.json',core,store)
        self.assertEqual(len(sealed['hashes']['rtl_override']),2)
        c.verify_seal(self.suite,root/'both.json')
        store.write_text('module different_store; endmodule\n')
        with self.assertRaisesRegex(ValueError,'changed since sealing'):
            c.verify_seal(self.suite,root/'both.json')

    def test_shared_store_retiming_is_sealed(self):
        root=Path(self.temp.name);shared=root/'shared.sv'
        shared.write_text('module shared; endmodule\n')
        sealed=c.seal(self.suite,'ra1shd',root/'shared.json',shared_override=shared)
        self.assertEqual(sealed['shared_override'],str(shared.resolve()))
        c.verify_seal(self.suite,root/'shared.json')
        shared.write_text('module changed; endmodule\n')
        with self.assertRaisesRegex(ValueError,'changed since sealing'):
            c.verify_seal(self.suite,root/'shared.json')


if __name__ == '__main__':
    unittest.main()
