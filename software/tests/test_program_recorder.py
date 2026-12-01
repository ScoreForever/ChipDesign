"""The host command recorder must cover the complete 16 KiB shared SRAM."""
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'hardware/npu/scripts'),str(ROOT/'software/host')]
from npu_program import Package
from nocpu_jtag import Npu
from run_program_regression import Recorder


class ProgramRecorderTests(unittest.TestCase):
    def test_output_at_and_across_second_sram_boundary(self):
        for base in (8188,8192,12288,16376):
            with self.subTest(base=base):
                package=Package(b'',dict(cols=8,output_base=base))
                recorder=Recorder(package,b'\x12\x34\x56\x78\xef\xcd\xab\x09')
                self.assertEqual(Npu(recorder).read_block(0x20000+base,2),[0x78563412,0x09abcdef])


if __name__=='__main__':unittest.main()
