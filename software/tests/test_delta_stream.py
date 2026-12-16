import random
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'software/host'))

import delta_stream


class DeltaStreamTests(unittest.TestCase):
    def test_identical_frame_encodes_to_single_noop_word(self):
        frame = bytes(range(64))
        words, stats = delta_stream.encode_sparse_delta(frame, frame)
        self.assertEqual(words, [0])
        self.assertEqual(stats['wire_bytes'], 4)
        self.assertEqual(stats['changed_words'], 0)
        self.assertEqual(delta_stream.decode_sparse_delta(frame, words), frame)

    def test_scattered_patches_roundtrip_and_merge_gap(self):
        rng = random.Random(42)
        base = bytearray(rng.getrandbits(8) for _ in range(512))
        curr = bytearray(base)
        # Modify two patches separated by 1 unchanged word (should coalesce with merge_gap=1),
        # plus one distant patch.
        curr[16:20] = b'\x11\x22\x33\x44'
        curr[24:28] = b'\x55\x66\x77\x88'
        curr[400:412] = bytes(range(12))
        words, stats = delta_stream.encode_sparse_delta(bytes(base), bytes(curr), merge_gap=1)
        self.assertIsNotNone(words)
        self.assertEqual(stats['runs'], 2)
        self.assertGreater(stats['savings_ratio'], 0.90)
        self.assertEqual(delta_stream.decode_sparse_delta(bytes(base), words), bytes(curr))

    def test_dense_change_falls_back_to_none(self):
        base = bytes(64)
        curr = bytes([0xAA] * 64)
        words, stats = delta_stream.encode_sparse_delta(base, curr)
        self.assertIsNone(words)
        self.assertLessEqual(stats['savings_ratio'], 0.0)

    def test_unaligned_tail_bytes_preserve_exact_length(self):
        base = bytes(range(19))
        curr = bytearray(base)
        curr[18] ^= 0xFF
        words, _ = delta_stream.encode_sparse_delta(base, bytes(curr))
        self.assertIsNotNone(words)
        self.assertEqual(delta_stream.decode_sparse_delta(base, words, len(base)), bytes(curr))

    def test_ring_input_stream_progression_and_column_delta(self):
        ring = delta_stream.RingInputStream(input_bytes=32, col_bytes=4)
        init_off, init_data = ring.initial_frame(bytes(range(32)))
        self.assertEqual(init_off, 0)
        self.assertEqual(len(init_data), 32)
        phys = bytearray(init_data)
        logical_history = [bytes(range(i * 4, (i + 1) * 4)) for i in range(8)]
        for step in range(12):
            new_col = bytes([0x80 + step, 1, 2, 3])
            write_off, next_ring, col = ring.push_column(new_col)
            words = delta_stream.ring_column_delta_words(write_off, col)
            phys = bytearray(delta_stream.decode_sparse_delta(bytes(phys), words))
            logical_history = logical_history[1:] + [new_col]
            expected_logical = b''.join(logical_history)
            actual_logical = bytes(phys[next_ring:] + phys[:next_ring])
            self.assertEqual(actual_logical, expected_logical)


if __name__ == '__main__':
    unittest.main()
