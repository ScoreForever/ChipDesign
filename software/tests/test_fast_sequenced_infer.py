"""Drive the actual MPSSE encoder with a single-segment, fixed-control FIFO."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'host'))
from mpsse_sim import VirtualFtdi
from nocpu_jtag import FtdiMpsseTransport, Npu, Op
from npu_program import compile_model
from npu_sequencer import (CLEAR, END, GO, SEQ_CONTROL, SEQ_ID, SEQ_PUSH, SEQ_SIGNATURE,
                           SEQ_STATUS, WAIT, SequencerFault, cmd)
from software.compiler.resident import SramMock


class ControlMailbox(SramMock):
    def __init__(self):
        super().__init__()
        self.fifo = []
        self.status = 8
        self.controls = []
        self.fail_commit = self.fault = False
        self.busy_reads = 0

    def exchange(self, op, addr=0, data=0):
        if op == Op.READ and addr == SEQ_ID:
            return SEQ_SIGNATURE
        if op == Op.READ and addr == SEQ_STATUS:
            if self.status & 32 and self.busy_reads:
                self.busy_reads -= 1
                return 0x18
            return self.status
        if op == Op.WRITE and SEQ_PUSH <= addr < SEQ_PUSH + 32:
            self.fifo.append(data)
            self.status = 8 - len(self.fifo)
            return 0
        if op == Op.WRITE and addr == SEQ_CONTROL:
            self.controls.append(data)
            if data == GO:
                if self.fifo != [*cmd(Op.START), WAIT, *cmd(Op.ACK), END]:
                    raise ValueError('unexpected control program')
                self.fifo.clear()
                super().exchange(Op.START)
                if self.fault:
                    self.status = 4 << 16 | 10 << 8 | 0x48
                else:
                    super().exchange(Op.ACK)
                    self.status = 8 << 16 | 0x28
            elif data == CLEAR:
                self.status = 8
            return 0
        if op == Op.INPUT_COMMIT and self.fail_commit:
            raise ValueError('failed input commit')
        if op in (Op.START, Op.ACK):
            raise ValueError('host tried to START/ACK directly')
        return super().exchange(op, addr, data)


class FastSequencedTests(unittest.TestCase):
    def setup_model(self, width=32, channels=4):
        model = dict(input=dict(name='x', shape=[1, 1, width], dtype='i4'),
                     nodes=[dict(op='FC', input='x', output='y', channels=channels,
                                 weights=[1]*(width*channels), bias=[0]*channels)])
        pkg = compile_model(model)
        self.backend = ControlMailbox()
        self.backend.register_package(model, pkg)
        self.dev = VirtualFtdi(self.backend, f_tck=1e6)
        self.tr = FtdiMpsseTransport(ftdi_dev=self.dev, fast=True)
        self.addCleanup(self.tr.close)
        self.npu = Npu(self.tr)
        self.npu.load_model(pkg)
        self.frame = bytes([0x11] * (width//2))
        self.expected = width.to_bytes(4, 'little') * channels

    def test_only_control_in_fifo_and_warm_budget(self):
        self.setup_model()
        self.assertEqual(self.npu.infer_sequenced(self.frame), self.expected)
        start = self.dev.rtts
        self.assertEqual(self.npu.infer_sequenced(bytes(len(self.frame))), bytes(len(self.expected)))
        self.assertLessEqual(self.dev.rtts - start, 3)
        self.assertEqual(self.backend.controls, [GO, CLEAR, GO, CLEAR])
        self.assertEqual(self.backend.stats['starts'], 2)
        self.assertEqual(self.backend.stats['host_write_bytes'], 2*len(self.frame))

    def test_short_input_single_output_and_late_done(self):
        self.setup_model(8, 1)
        self.backend.busy_reads = 2
        self.assertEqual(self.npu.infer_sequenced(self.frame), self.expected)
        self.assertEqual(self.backend.controls, [GO, CLEAR])

    def test_failed_upload_never_starts(self):
        self.setup_model()
        self.backend.fail_commit = True
        with self.assertRaises(RuntimeError):
            self.npu.infer_sequenced(self.frame)
        self.assertEqual(self.backend.controls, [])

    def test_fault_is_sticky_and_not_retried(self):
        self.setup_model()
        self.backend.fault = True
        for _ in range(2):
            with self.assertRaises(SequencerFault) as cm:
                self.npu.infer_sequenced(self.frame)
            self.assertEqual(cm.exception.status.error_code, 10)
        self.assertEqual(self.backend.controls, [GO])

    def test_dirty_fifo_and_invalid_length(self):
        self.setup_model()
        self.npu.infer_sequenced(self.frame)
        with self.assertRaises(ValueError):
            self.npu.infer_sequenced(b'')
        self.npu.write(SEQ_PUSH, END)
        with self.assertRaises(RuntimeError):
            self.npu.infer_sequenced(self.frame)
        self.assertEqual(self.backend.fifo, [END])

    def test_large_input_and_chunked_output(self):
        for width, channels in [(1024, 1), (16, 120)]:
            with self.subTest(width=width, channels=channels):
                self.setup_model(width, channels)
                self.tr.write_chunk_words = 32
                self.assertEqual(self.npu.infer_sequenced(self.frame), self.expected)
                self.assertEqual(self.backend.controls, [GO, CLEAR])

    def test_bounded_input_packet_includes_command_overhead(self):
        self.setup_model(512, 1)
        self.tr.MODEL_BATCH_BYTES = 400
        write = self.dev.write_data
        sizes = []

        def capture(data):
            sizes.append(len(data))
            return write(data)

        self.dev.write_data = capture
        self.assertEqual(self.npu.infer_sequenced(self.frame), self.expected)
        self.assertLessEqual(max(sizes), self.tr.MODEL_BATCH_BYTES)

    def test_restore_full_span_and_validate_packed_input(self):
        self.setup_model(7, 1)
        self.npu.write(0x7c, 1 << 31)
        with self.assertRaises(ValueError):
            self.npu.infer_sequenced(b'\x11'*4)
        self.assertEqual(self.npu.infer_sequenced(b'\x11\x11\x11\x01'), self.expected)
        self.assertEqual(self.npu.read(0x7c), 0)

    def test_expired_deadline_does_not_clear_or_reissue_go(self):
        from unittest.mock import patch
        self.setup_model()
        self.backend.busy_reads = 2
        with patch('nocpu_jtag.time.monotonic', side_effect=lambda: 100 if self.backend.controls else 0):
            with self.assertRaises(TimeoutError):
                self.npu.infer_sequenced(self.frame, timeout=1)
        self.assertEqual(self.backend.controls, [GO])

    def test_busy_or_missing_sequencer(self):
        self.setup_model()
        self.backend.status = 0x18
        with self.assertRaisesRegex(RuntimeError, 'busy'):
            self.npu.infer_sequenced(self.frame)
        self.assertEqual(self.backend.controls, [])
        self.tr.fast = False
        with self.assertRaisesRegex(ValueError, 'fast=True'):
            self.npu.infer_sequenced(self.frame)

    def test_chain_keeps_skip_and_reads_only_final_logits(self):
        from hardware.npu.scripts.test_resident_activations import residual_block_chain
        from npu_program import encode_tensor, reference
        full, frame, jobs = residual_block_chain()
        backend = ControlMailbox()
        tr = FtdiMpsseTransport(ftdi_dev=VirtualFtdi(backend, f_tck=1e6), fast=True)
        self.addCleanup(tr.close)
        npu = Npu(tr)
        payload = encode_tensor(frame, 'i4')
        for i, job in enumerate(jobs):
            pkg = compile_model(job['model'], placement=job['placement'], persist=job.get('persist', ()))
            backend.register_package(job['model'], pkg)
            npu.load_model(pkg)
            result = npu.run_resident([(0, payload)] if i == 0 else [],
                                      [(pkg.manifest['output_base'], 20)] if i == 3 else [],
                                      sequenced=True)
            if i < 3:
                self.assertEqual(result, [])
                self.assertEqual(backend.stats['host_read_bytes'], 0)
        self.assertEqual(result, [encode_tensor(reference(full, frame)['logits'], 'i32')])
        self.assertEqual(backend.stats['host_write_bytes'], len(payload))
        self.assertEqual(backend.stats['host_read_bytes'], 20)
        self.assertEqual(backend.controls, [GO, CLEAR]*4)

    def test_resident_multiple_regions_and_full_input_recovery(self):
        self.setup_model()
        out = self.npu.manifest['output_base']
        result = self.npu.run_resident([(0, self.frame[:4]), (4, self.frame[4:])],
                                       [(out, 4), (out+4, 12)], sequenced=True)
        self.assertEqual(b''.join(result), self.expected)
        self.assertEqual(self.backend.controls, [GO, CLEAR])
        self.assertEqual(self.npu.infer_sequenced(bytes(len(self.frame))), bytes(16))
        self.assertEqual(self.npu.read(0x7c), 0)

    def test_resident_invalid_ranges_before_any_submission(self):
        self.setup_model()
        for writes, reads in [([(0, self.frame), (4, self.frame)], []), ([], [(0x4000, 4)]),
                              ([(-4, b'')], []), ([], [(1, 4)])]:
            with self.assertRaises(ValueError):
                self.npu.run_resident(writes, reads, sequenced=True)
        self.assertEqual(self.backend.controls, [])
        self.assertEqual(self.backend.stats['host_write_bytes'], 0)

    def test_resident_failed_commit_blocks_go(self):
        self.setup_model()
        self.backend.fail_commit = True
        with self.assertRaises(RuntimeError):
            self.npu.run_resident(sequenced=True)
        self.assertEqual(self.backend.controls, [])
