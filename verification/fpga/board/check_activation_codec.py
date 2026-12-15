"""Check losslessness, fallback, malformed streams and recovery on Verilated JTAG pins."""
import argparse
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

from benchmark_resident_chain import ROOT, FtdiMpsseTransport, Npu, residual_cases, resnet_cases
import activation_codec as codec
from mpsse_sim import RtlFtdi
from nocpu_jtag import Op
from npu_sequencer import CHAIN_GO


class ActivationTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        dev = RtlFtdi(image=IMAGE, root=ROOT, workdir=work.name, runner=None,
                      f_tck=args.tck_khz * 1000, sys_mhz=50, gap_ns=180000)
        tr = FtdiMpsseTransport(ftdi_dev=dev, fast=True, frequency=args.tck_khz * 1000,
                                batch_stream=args.batch_stream, timeout=60)
        self.addCleanup(tr.close)
        self.n = Npu(tr)
        self.case = next(residual_cases(16, 1))
        self.n.install_model_library(self.case.packages)
        self.chain = self.n.install_resident_chain()
        self.n.select_model(0)
        self.base = self.n.read(0x18)
        self.size = self.n.read(0x1c)
        self.assertEqual(self.n.read(codec.ID), codec.SIGNATURE)

    def begin(self):
        self.n.command(Op.INPUT_BEGIN)
        self.n.write(codec.UNPACK, (self.size << 16) | self.base)

    def test_wire_roundtrip(self):
        rng = random.Random(222)
        for raw, compressed in [(bytes(self.size), True),
                                (bytes([255])*self.size, False),
                                (bytes(rng.randrange(256) for _ in range(self.size)), False)]:
            self.begin()
            words = codec.encode_input(raw)
            self.n.write_block(codec.INPUT_WINDOW, words)
            self.n.command(Op.INPUT_COMMIT)
            self.assertEqual(self.n.read_activation(self.base, self.size), raw)
            size = self.n.write(codec.PACK, (self.size << 16) | self.base)
            self.assertEqual(bool(size), compressed)
            if size:
                self.assertLess(size, self.size)
                out = self.n.read_block(codec.OUTPUT_WINDOW, size//4)
                self.assertEqual(codec.decode_output(out, self.size), raw)
            with self.assertRaises(RuntimeError):
                self.n.read(codec.OUTPUT_WINDOW+size)
            self.assertEqual(self.n.read_activation(self.base, self.size), raw)
        self.assertEqual(self.n.read(0x2c), 0)

    def test_s2_input_bytes(self):
        if not FIXTURES:
            self.skipTest('supply --fixtures for S2 input SRAM readback')
        for i, case in enumerate(resnet_cases(FIXTURES, 10)):
            if not i:
                self.n.install_model_library(case.packages)
                self.n.select_model(0)
                base = self.n.read(0x18)
            words = codec.encode_input(case.payload)
            self.n.transport._prepare_sequenced_frame(
                0x20000 + base, words, (1 << 31) | (len(case.payload) << 16),
                resident_script=True, unpack_size=len(case.payload))
            self.assertEqual(self.n.read_activation(base, len(case.payload)), case.payload)
        self.assertEqual(i+1, 10)
        self.assertEqual(self.n.read(0x2c), 0)

    def test_invalid_streams(self):
        for value in (0, 1 << 16, (4 << 16) | 1, (4096 << 16) | 16380, 4100 << 16):
            with self.assertRaisesRegex(RuntimeError, 'NPU error 7'):
                self.n.write(codec.PACK, value)
        self.begin()
        with self.assertRaisesRegex(RuntimeError, 'NPU error 6'):
            self.n.write(codec.INPUT_WINDOW+4, 0)
        with self.assertRaisesRegex(RuntimeError, 'NPU error 7'):
            self.n.command(Op.INPUT_COMMIT)
        self.begin()
        words = codec.encode_input(bytes(self.size))
        self.n.write_block(codec.INPUT_WINDOW, words[:-1])
        with self.assertRaisesRegex(RuntimeError, 'NPU error 7'):
            self.n.command(Op.INPUT_COMMIT)
        self.n.write(codec.INPUT_WINDOW+4*(len(words)-1), words[-1])
        with self.assertRaisesRegex(RuntimeError, 'NPU error 6'):
            self.n.write(codec.INPUT_WINDOW+4*len(words), 0)
        with self.assertRaisesRegex(RuntimeError, 'NPU error 7'):
            self.n.command(Op.INPUT_COMMIT)
        self.begin()
        # Change one symbol to force a non-word-aligned bit count.
        words = codec.encode_input(b'\x02' + bytes(self.size-1))
        self.n.write_block(codec.INPUT_WINDOW, words[:-1])
        with self.assertRaisesRegex(RuntimeError, 'NPU error 7'):
            self.n.write(codec.INPUT_WINDOW+4*(len(words)-1), words[-1] | (1 << 31))
        with self.assertRaisesRegex(RuntimeError, 'NPU error 7'):
            self.n.command(Op.INPUT_COMMIT)
        self.assertEqual(self.n.read(0x2c), 0)
        self.n.command(Op.RESET)
        with self.assertRaises(RuntimeError):
            self.n.read(codec.OUTPUT_WINDOW)

    def test_chain_and_bypass(self):
        raw = bytes(self.size)
        expected = self.n.run_resident_chain(self.chain, raw)
        tr = self.n.transport
        with patch.object(tr, '_cmd_bytes', wraps=tr._cmd_bytes) as capture:
            actual = self.n.run_resident_chain(self.chain, raw, activation_compression=True)
        self.assertEqual(actual, expected)
        self.assertTrue(tr.last_activation_transfer['input_packed'])
        self.assertFalse(tr.last_activation_transfer['output_packed'])
        commands = [c.args[:3] for c in capture.call_args_list]
        self.assertEqual(commands.count((Op.WRITE, CHAIN_GO, self.chain.script_id)), 1)
        self.assertEqual(self.n.run_resident_chain(self.chain, self.case.payload,
                                                  activation_compression=True), self.case.expected)
        self.assertFalse(tr.last_activation_transfer['input_packed'])
        self.assertEqual((self.n.read(0x2c), self.n.read(0x30)), (12, 12))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verilated', type=Path, required=True)
    parser.add_argument('--fixtures', type=Path, help='optional S2 fixture directory')
    parser.add_argument('--tck-khz', type=int, default=1000)
    parser.add_argument('--batch-stream', action='store_true')
    args = parser.parse_args()
    IMAGE = args.verilated.resolve()
    FIXTURES = args.fixtures
    unittest.main(argv=['check_activation_codec'], verbosity=2)
