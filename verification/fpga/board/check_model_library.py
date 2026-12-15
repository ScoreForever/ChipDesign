"""Exercise model library boundaries, recovery and controller errors on Verilated pins."""
import argparse
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmark_resident_chain import ROOT, FtdiMpsseTransport, Npu, residual_cases, run_jobs
from mpsse_sim import RtlFtdi
from nocpu_jtag import LIB_OPEN, LIB_SEAL, LIB_IMAGE, LIB_DIRECTORY, LIB_SELECT, Op
from npu_sequencer import (CHAIN_OPEN, CHAIN_PUSH, CHAIN_SEAL, CHAIN_GO, CHAIN_CYCLES,
                           SEQ_PUSH, SEQ_CONTROL, SEQ_STATUS, CLEAR, SequencerFault, SequencerStatus)


class LibraryTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        dev = RtlFtdi(image=IMAGE, root=ROOT, workdir=work.name, runner=None,
                      f_tck=args.tck_khz * 1000, sys_mhz=50, gap_ns=180000)
        tr = FtdiMpsseTransport(ftdi_dev=dev, fast=True, frequency=args.tck_khz * 1000,
                                batch_stream=args.batch_stream, timeout=60)
        self.addCleanup(tr.close)
        self.n = Npu(tr)
        self.case = next(residual_cases(8, 1))

    def rejected(self, addr, data, code):
        with self.assertRaisesRegex(RuntimeError, f'NPU error {code}:'):
            self.n.write(addr, data)

    def test_transaction(self):
        self.rejected(LIB_SELECT, 16, 5)
        self.n.write(LIB_OPEN, 1)
        self.rejected(LIB_IMAGE+4, 0, 6)
        self.rejected(LIB_IMAGE+1, 0, 3)
        self.n.write(LIB_IMAGE, 1)
        self.rejected(LIB_SEAL, 0x10001, 7)
        # Selection checks both descriptor and parameter extents before BEGIN.
        for ptr in [1, 16 << 16]:
            self.n.write(LIB_OPEN, 1)
            self.n.write_block(LIB_IMAGE, [0]*16)
            self.n.write_block(LIB_DIRECTORY, [68,1,0,4,0,4,0,ptr])
            self.n.write(LIB_SEAL, 0x10010)
            self.rejected(LIB_IMAGE, 0, 5)
            self.rejected(LIB_SELECT, 16, 7)
        self.n.write(LIB_OPEN, 2)
        self.rejected(LIB_SELECT, 16, 5)

    def test_validation_and_reset(self):
        pkg = self.case.packages[0]
        bad = replace(pkg, image=bytes(len(pkg.image)))
        self.n.install_model_library([bad])
        with self.assertRaisesRegex(RuntimeError, 'NPU error 1[78]:'):
            self.n.select_model(0)
        self.assertFalse(self.n.read(4) & 2)
        stats = self.n.install_model_library(self.case.packages)
        self.assertEqual(run_jobs(self.n, self.case, False, 'library')[0], self.case.expected)
        token = stats['tag'] << 4
        self.rejected(LIB_SELECT, token ^ 16, 5)
        self.rejected(LIB_SELECT, token | 4, 5)
        self.n.command(Op.RESET)
        self.rejected(LIB_SELECT, token, 5)
        with self.assertRaisesRegex(RuntimeError, 'install model library'):
            self.n.select_model(0)

    def test_capacity_and_sharing(self):
        pkg = self.case.packages[0]
        # Exactly 32 KiB of distinct data, and all sixteen directory entries.
        def expanded(i):
            length = 2048
            return replace(pkg, image=pkg.image.ljust(length, bytes([i])),
                           manifest={**pkg.manifest, 'model_bytes':length})
        full = [expanded(i) for i in range(16)]
        stats = self.n.install_model_library(full)
        self.assertEqual((stats['model_bytes'],stats['directory_bytes']), (32768,512))
        self.n.select_model(15)
        self.assertEqual(self.n.read(0x10), 2048)
        over = replace(full[0], image=full[0].image+bytes(4),
                       manifest={**full[0].manifest, 'model_bytes':2052})
        with self.assertRaisesRegex(ValueError, 'capacity'):
            self.n.install_model_library([over]+full[1:])
        with self.assertRaises(ValueError):
            self.n.install_model_library(full+[pkg])
        self.n.select_model(0, expected_tag=stats['tag'])
        shared = self.n.install_model_library([pkg,pkg])
        self.assertEqual(shared['model_bytes'], len(pkg.image)+64*pkg.manifest['op_count'])
        with self.assertRaisesRegex(RuntimeError, 'replaced'):
            self.n.select_model(0, expected_tag=stats['tag'])
        self.n.select_model(1)
        self.assertTrue(self.n.read(4) & 2)

    def test_script_transactions(self):
        n = self.n
        self.rejected(CHAIN_OPEN, 123, 4)
        tag = n.install_model_library(self.case.packages)['tag']
        for slots in ([], [0]*17, [4], [-1]):
            with self.assertRaises(ValueError):
                n.install_resident_chain(slots)
        self.rejected(CHAIN_OPEN, 0, 8)
        n.write(CHAIN_OPEN, 123)
        self.rejected(CHAIN_PUSH+4, 1, 8)
        self.rejected(CHAIN_PUSH, 4, 8)
        self.rejected(CHAIN_SEAL, tag << 4, 8)
        n.write(CHAIN_PUSH, 0)
        self.rejected(CHAIN_SEAL, tag << 4 | 1, 8)
        self.rejected(CHAIN_SEAL, (tag ^ 1) << 4, 8)
        self.rejected(CHAIN_GO, 123, 8)
        n.write(CHAIN_SEAL, tag << 4)
        self.rejected(CHAIN_PUSH+4, 1, 8)
        n.select_model(1)
        self.rejected(CHAIN_GO, 123, 8)
        n.select_model(0)
        self.rejected(CHAIN_GO, 124, 8)
        # A missing INPUT_COMMIT must not launch the first job.
        n.write(CHAIN_GO, 123)
        st = SequencerStatus.decode(n.read(SEQ_STATUS))
        self.assertTrue(st.faulted)
        self.assertEqual((st.word_count, st.error_code, n.read(0x2c)), (0, 5, 0))
        self.rejected(CHAIN_GO, 123, 4)
        n.write(SEQ_CONTROL, CLEAR)
        chain = n.install_resident_chain()
        n.select_model(0)
        self.rejected(CHAIN_GO, 123, 8)
        # Reopening even an identical library invalidates its sealed script.
        n.install_model_library(self.case.packages)
        n.select_model(0)
        self.rejected(CHAIN_GO, chain.script_id, 8)
        n.command(Op.RESET)
        self.rejected(CHAIN_GO, chain.script_id, 4)
        with self.assertRaisesRegex(RuntimeError, 'missing or replaced'):
            n.run_resident_chain(chain, self.case.payload)

    def test_one_go_replay(self):
        n = self.n
        n.install_model_library(self.case.packages)
        chain = n.install_resident_chain()
        with self.assertRaisesRegex(ValueError, 'complete first input'):
            n.run_resident_chain(chain, self.case.payload[:-1])
        with self.assertRaisesRegex(ValueError, 'activation range'):
            n.run_resident_chain(chain, self.case.payload, readback=(2, 4))
        for frame, case in enumerate(residual_cases(8, 2), 1):
            with patch.object(n.transport, '_cmd_bytes', wraps=n.transport._cmd_bytes) as trace:
                self.assertEqual(n.run_resident_chain(chain, case.payload), case.expected)
            cmds = [c.args[:3] for c in trace.call_args_list]
            self.assertEqual(cmds.count((Op.WRITE, CHAIN_GO, chain.script_id)), 1)
            self.assertFalse(any(op in (Op.START, Op.ACK) or SEQ_PUSH <= addr < CHAIN_PUSH+64
                                 or addr in (CHAIN_OPEN, CHAIN_SEAL) for op, addr, _ in cmds))
            self.assertEqual((n.read(0x2c), n.read(0x30)), (4*frame, 4*frame))
            self.assertGreater(n.read(CHAIN_CYCLES), n.read(0x38))
        full = n.install_resident_chain([0]*16)
        with self.assertRaisesRegex(RuntimeError, 'script missing or replaced'):
            n.run_resident_chain(chain, self.case.payload)
        n.run_resident_chain(full, self.case.payload)
        self.assertEqual((n.read(0x2c), n.read(0x30)), (24, 24))

    def test_fault_stops_script(self):
        packages = list(self.case.packages)
        packages[1] = replace(packages[1], image=bytes(len(packages[1].image)))
        self.n.install_model_library(packages)
        chain = self.n.install_resident_chain()
        with self.assertRaises(SequencerFault) as err:
            self.n.run_resident_chain(chain, self.case.payload)
        self.assertEqual(err.exception.status.word_count, 1)
        self.assertIn(err.exception.status.error_code, (17, 18))
        self.assertEqual((self.n.read(0x2c), self.n.read(0x30)), (1, 1))
        self.rejected(CHAIN_GO, chain.script_id, 4)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verilated', type=Path, required=True)
    parser.add_argument('--tck-khz', type=int, default=1000)
    parser.add_argument('--batch-stream', action='store_true')
    args = parser.parse_args()
    IMAGE = args.verilated.resolve()
    unittest.main(argv=['check_model_library'], verbosity=2)
