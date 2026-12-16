"""Lossless FPGA activation transport, fixed four-group profile v1.

Tables index raw nibbles (low first), independent of signedness. Start at
channel zero for each transfer. Both endpoints require full 32-bit words.
"""
import struct
from functools import lru_cache

from activation_tables import INPUT_CODES, INPUT_GROUP, OUTPUT_CODES, OUTPUT_GROUP

ID, UNPACK, PACK = 0x3F034, 0x3F038, 0x3F03C
SIGNATURE = 0x41430101
SIGNATURE_UNPACK_ONLY = 0x41430100
INPUT_WINDOW, OUTPUT_WINDOW = 0x60000, 0x64000


@lru_cache(maxsize=1)
def _pairs():
    def join(a, b):
        return a[0] | (b[0] << a[1]), a[1] + b[1]

    return tuple(tuple(join(INPUT_CODES[INPUT_GROUP[i]][x & 15],
                            INPUT_CODES[INPUT_GROUP[i+1]][x >> 4]) for x in range(256))
                 for i in range(0, 16, 2))


def encode_input(raw):
    """Return LSB-first words with zero tail padding, even for expanding data."""
    if not raw or len(raw) % 4:
        raise ValueError('expected aligned nonempty activation')
    pairs = _pairs()
    bits = used = 0
    words = []
    for i, byte in enumerate(raw):
        code, size = pairs[i & 7][byte]
        bits |= code << used
        used += size
        if used >= 32:
            words.append(bits & 0xffffffff)
            bits >>= 32
            used -= 32
    if used:
        words.append(bits)
    return words


@lru_cache(maxsize=1)
def _inverse():
    tables = []
    for codes in OUTPUT_CODES:
        table = [None]*256
        for symbol, (code, n) in enumerate(codes):
            for i in range(code, 256, 1 << n):
                if table[i] is not None:
                    raise ValueError('ambiguous output code')
                table[i] = symbol, n
        if None in table:
            raise ValueError('incomplete output code')
        tables.append(table)
    return tuple(tables[group] for group in OUTPUT_GROUP)


def decode_output(words, size):
    """Reject missing words, extra words and nonzero padding."""
    if not words or not 0 < size <= 4096 or size % 4:
        raise ValueError('invalid packed output size')
    tables = _inverse()
    data = struct.pack(f'<{len(words)}I', *words) + b'\0'
    result = bytearray(size)
    pos = 0
    for i in range(size*2):
        index, shift = divmod(pos, 8)
        if index >= len(data)-1:
            raise ValueError('truncated packed output')
        prefix = ((data[index] | (data[index+1] << 8)) >> shift) & 255
        symbol, n = tables[i & 31][prefix]
        result[i >> 1] |= symbol << (4*(i & 1))
        pos += n
    if (pos+31)//32 != len(words) or (pos % 32 and words[-1] >> (pos % 32)):
        raise ValueError('invalid packed output tail')
    return bytes(result)
