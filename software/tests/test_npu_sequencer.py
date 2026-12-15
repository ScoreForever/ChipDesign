import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'host'))
from nocpu_jtag import Op
from npu_sequencer import (CLEAR, END, FIFO_DEPTH, GO, SEQ_CONTROL, SEQ_ID, SEQ_PUSH,
                           SEQ_SIGNATURE, SEQ_STATUS, WAIT, Sequencer, SequencerFault,
                           cmd, wblk)


class Mailbox:
    """The sequencer consumes at most two words between credit checks."""

    def __init__(self, program, fault_at=None):
        self.program = list(program)
        self.fault_at = fault_at
        self.commands = []
        self.burst_batches = []
        self.push_addresses = []
        self.rate = 2
        self.clear()

    def clear(self):
        self.pending = []
        self.consumed = []
        self.busy = False
        self.done = False
        self.faulted = False

    def exchange(self, op, addr, data):
        self.commands.append((op, addr, data))
        if op == Op.READ and addr == SEQ_ID:
            return SEQ_SIGNATURE
        if op == Op.READ and addr == SEQ_STATUS:
            for _ in range(self.rate):
                if not self.busy or not self.pending:
                    break
                self.consumed.append(self.pending.pop(0))
                if len(self.consumed) == self.fault_at:
                    self.faulted = True
                    self.busy = False
                elif len(self.consumed) == len(self.program):
                    self.done = True
                    self.busy = False
            return (FIFO_DEPTH - len(self.pending) | (int(self.busy) << 4) |
                    (int(self.done) << 5) | (int(self.faulted) << 6) |
                    (7 << 8 if self.faulted else 0) | (len(self.consumed) << 16))
        if op == Op.WRITE and addr == SEQ_CONTROL:
            if data == GO and not self.busy and self.pending:
                self.busy = True
            elif data == CLEAR and not self.busy:
                self.clear()
            else:
                raise AssertionError('invalid control write')
            return 0
        if op == Op.WRITE and SEQ_PUSH <= addr < SEQ_PUSH + 0x1000 and addr % 4 == 0:
            if len(self.pending) == FIFO_DEPTH or self.faulted or self.done:
                raise AssertionError('FIFO overfill or write after terminal state')
            self.push_addresses.append(addr)
            self.pending.append(data)
            return 0
        raise AssertionError('unexpected mailbox request')

    def burst_write(self, words):
        self.burst_batches.append(tuple(words))
        for offset, word in enumerate(words, 1):
            self.exchange(Op.WRITE, SEQ_PUSH + 4 * offset, word)


class SequencerTests(unittest.TestCase):
    def test_word_format(self):
        self.assertEqual(cmd(Op.START), (0x01000007, 0, 0))
        self.assertEqual(cmd(Op.WRITE, 0x78, 16), (0x01000002, 0x78, 16))
        self.assertEqual(wblk(0x30000, (1, END, WAIT)), (0x03000003, 0x30000, 1, END, WAIT))
        for op in (Op.READ, Op.RESET, Op.CLEAR_ERROR):
            with self.assertRaises(ValueError):
                cmd(op)
        with self.assertRaises(ValueError):
            wblk(0xFFFFFFFC, (1, 2))
        with self.assertRaises(ValueError):
            wblk(0x30000, ())

    def test_prefill_and_refill_with_credit_limited_bursts(self):
        program = [*wblk(0x10000, range(21)), *cmd(Op.START), WAIT, *cmd(Op.ACK), END]
        mailbox = Mailbox(program)
        seq = Sequencer(mailbox)
        self.assertTrue(seq.run(iter(program), burst=True, poll_interval=0).done)
        self.assertEqual(mailbox.consumed, program)
        go_index = mailbox.commands.index((Op.WRITE, SEQ_CONTROL, GO))
        self.assertEqual(mailbox.commands[2:go_index], [
            (Op.WRITE, SEQ_PUSH + 4 * index, word) for index, word in enumerate(program[:FIFO_DEPTH])])
        self.assertEqual(len(mailbox.burst_batches[0]), FIFO_DEPTH - 1)
        self.assertTrue(all(len(batch) == 1 for batch in mailbox.burst_batches[1:]))
        with self.assertRaisesRegex(RuntimeError, 'clear it explicitly'):
            seq.run(program)
        seq.clear()
        self.assertTrue(seq.run(program, poll_interval=0).done)

    def test_mpsse_batched_refills_keep_credit_and_verify_faults(self):
        from mpsse_sim import VirtualFtdi
        from nocpu_jtag import FtdiMpsseTransport
        program = [*wblk(0x10000, range(22)), END]
        for rate, fault_at in [(8, None), (2, None), (1, None), (8, 12)]:
            with self.subTest(rate=rate, fault=fault_at):
                mailbox = Mailbox(program, fault_at=fault_at)
                mailbox.rate = rate
                dev = VirtualFtdi(mailbox, f_tck=1e6)
                transport = FtdiMpsseTransport(ftdi_dev=dev, fast=True)
                self.addCleanup(transport.close)
                seq = Sequencer(transport)
                if fault_at:
                    with self.assertRaises(SequencerFault):
                        seq.run(program, burst=True, batch_refills=True, poll_interval=0)
                    self.assertEqual(mailbox.consumed, program[:fault_at])
                else:
                    result = seq.run(program, burst=True, batch_refills=True, poll_interval=0)
                    self.assertTrue(result.done)
                    self.assertEqual(mailbox.consumed, program)
                self.assertEqual(mailbox.commands.count((Op.WRITE, SEQ_CONTROL, GO)), 1)
                self.assertNotIn((Op.WRITE, SEQ_CONTROL, CLEAR), mailbox.commands)

    def test_fault_preserves_status_and_stops_upload(self):
        program = [*wblk(0x10000, range(21)), END]
        mailbox = Mailbox(program, fault_at=3)
        seq = Sequencer(mailbox)
        with self.assertRaises(SequencerFault) as failure:
            seq.run(program, poll_interval=0)
        self.assertEqual(failure.exception.status.error_code, 7)
        self.assertEqual(failure.exception.status.word_count, 3)
        self.assertLess(len(mailbox.push_addresses), len(program))
        self.assertTrue(seq.status().faulted)
        self.assertNotIn((Op.WRITE, SEQ_CONTROL, CLEAR), mailbox.commands)

    def test_deadline_does_not_retry_or_clear(self):
        program = [*cmd(Op.START), WAIT, END]
        mailbox = Mailbox(program)
        mailbox.rate = 0
        seq = Sequencer(mailbox)
        with patch('npu_sequencer.time.monotonic', side_effect=[0, 0, 0, 0.5, 1]):
            with self.assertRaises(TimeoutError):
                seq.run(program, timeout=1, poll_interval=0)
        self.assertEqual(mailbox.commands.count((Op.WRITE, SEQ_CONTROL, GO)), 1)
        self.assertTrue(seq.status().busy)
        self.assertNotIn((Op.WRITE, SEQ_CONTROL, CLEAR), mailbox.commands)

    def test_malformed_program_never_writes_to_hardware(self):
        mailbox = Mailbox([END])
        seq = Sequencer(mailbox)
        for invalid in ([WAIT, END], [*cmd(Op.START), END],
                        [*cmd(Op.START), *cmd(Op.ACK), WAIT, END],
                        [END, END], [0x01000001, 0, 0, END],
                        [0x03000002, 0x10000, 1], [0x03000000, 0x10000, END]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                seq.run(invalid)
        self.assertEqual(mailbox.commands, [(Op.READ, SEQ_ID, 0)])


if __name__ == '__main__':
    unittest.main()
