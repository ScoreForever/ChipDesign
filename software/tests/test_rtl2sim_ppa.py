import sys
from pathlib import Path
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'hardware/npu/scripts'))
from rtl2sim_cells import analyze
from rtl2sim_ppa_report import classify,timing


class PhysicalScreenTests(unittest.TestCase):
    def test_period_includes_setup_and_uncertainty(self):
        report=(ROOT/'docs/validation/eda_latest_20261111/reports/synthesis_timing.rpt').read_text()
        metrics=timing(report)
        self.assertAlmostEqual(metrics['data_path_ns'],11.771)
        self.assertAlmostEqual(metrics['period_proxy_ns'],12.481)
        with self.assertRaises(ValueError):timing(report.replace('Group: core_clk','Group: jtag_clk'))
        with self.assertRaises(ValueError):timing(report.replace('7519 ps','7519 ns'))

    def test_leaf_count_follows_hierarchy_and_exact_library_cells(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory);lib=folder/'test.lib';net=folder/'mapped.v'
            lib.write_text('cell (BUF) { area : 2; }\ncell (DFF) { area : 5; ff (IQ,IQN) {} }')
            net.write_text('module my_soc_top (clk);\n child u0 (clk);\n child u1 (clk);\nendmodule\n'
                           'module child (clk);\n BUF b (clk);\n DFF q (clk);\nendmodule\n')
            result=analyze(net,[lib])
            self.assertEqual(result['mapped_leaf_count'],4)
            self.assertEqual(result['library_cell_area_um2'],14)
            self.assertEqual(result['sequential_count'],2)
            self.assertEqual(result['sequential_area_um2'],10)

    def test_cycles_alone_do_not_pass_physical_gate(self):
        self.assertEqual(classify(1.1,1.2,.02,.02)[0],'reject')
        self.assertEqual(classify(1.1,1,.02,.26)[0],'reject')
        self.assertEqual(classify(1.003,1,.001,.001)[0],'reject')
        self.assertEqual(classify(1.1,1.095,.02,.02)[0],'timing_rework')
        self.assertEqual(classify(1.1,1.02,.02,.02)[0],'direct_net_gain')


if __name__=='__main__':unittest.main()
