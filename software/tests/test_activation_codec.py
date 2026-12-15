"""Independent bit-at-a-time checks of the FPGA transport profile."""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'host'))
import activation_codec as codec


def reference(data, groups, tables):
    bits = []
    for i in range(2*len(data)):
        symbol = (data[i//2] >> (4*(i % 2))) & 15
        code, length = tables[groups[i % len(groups)]][symbol]
        bits.extend((code >> b) & 1 for b in range(length))
    return [sum(v << i for i, v in enumerate(bits[j:j+32])) for j in range(0, len(bits), 32)]


class ProfileTests(unittest.TestCase):
    def test_all_symbols_and_alignment(self):
        rng = random.Random(331)
        rows = [bytes([17*i])*64 for i in range(16)]
        rows.extend(bytes(rng.randrange(256) for _ in range(n)) for n in (4, 8, 60, 512, 4096))
        for data in rows:
            self.assertEqual(codec.encode_input(data),
                             reference(data, codec.INPUT_GROUP, codec.INPUT_CODES))
            words = reference(data, codec.OUTPUT_GROUP, codec.OUTPUT_CODES)
            self.assertEqual(codec.decode_output(words, len(data)), data)
            with self.assertRaises(ValueError):
                codec.decode_output(words + [0], len(data))
            with self.assertRaises(ValueError):
                codec.decode_output(words[:-1], len(data))

    def test_padding_and_lengths(self):
        for data in (b'', b'x', b'x'*7):
            with self.assertRaises(ValueError):
                codec.encode_input(data)
        for size in (0, 3, 4100):
            with self.assertRaises(ValueError):
                codec.decode_output([0], size)
        words = reference(bytes(4), codec.OUTPUT_GROUP, codec.OUTPUT_CODES)
        words[-1] |= 1 << 31
        with self.assertRaisesRegex(ValueError, 'tail'):
            codec.decode_output(words, 4)
