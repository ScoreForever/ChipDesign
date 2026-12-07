"""Rice-coded model image stream (hardware feature bit 1, write window 0x30000).

The whole model image (descriptors, parameters, weights) is sent as a bit stream of
segments and expanded on chip, in front of the model store, back into the exact image.
Bits are taken LSB first from consecutive little-endian 32-bit words.

Segment header (20 bits): mode[3:0] | (count-1)[15:0]; count = output nibbles.
  mode 0     RAW: each nibble as 4 bits.
  mode 1..4  Rice, k = mode-1: the nibble as signed 4-bit v, zigzag u = 2v (v>=0) or -2v-1,
             then (u>>k) one bits, a zero bit, and the k low bits of u (LSB first).
Output is the image's nibble sequence (low nibble of each byte first); the stream ends
once 2*model_bytes nibbles are produced and the remaining bits of the last word are 0.

``code_length`` is the exact per-weight cost; QAT (plan phase B) uses it so that the
training objective is the number of bits this hardware link actually carries.
"""
from __future__ import annotations

import struct

HEADER_BITS = 20
MODES = 5                     # 0 = RAW, 1..4 = Rice k=0..3
MAX_COUNT = 1 << 16
DESC_BYTES = 64
MAC_OPS = (1, 2)              # Conv, FC: word 7 weight_base, word 8 param_base
PARAM_OPS = (1, 2, 5)         # Requant also carries a parameter vector


def zigzag(v: int) -> int:
    v = ((v & 15) ^ 8) - 8
    return 2 * v if v >= 0 else -2 * v - 1


def code_length(v: int, mode: int) -> int:
    """Bits for one nibble value (signed or its 4-bit pattern) in the given mode."""
    if mode == 0:
        return 4
    k = mode - 1
    return (zigzag(v) >> k) + 1 + k


def nibbles(image: bytes) -> list[int]:
    out = []
    for b in image:
        out.append(b & 15); out.append(b >> 4)
    return out


def segment_bounds(image: bytes, op_count: int) -> list[int]:
    """Nibble offsets where segments start: descriptors, then every weight/parameter vector."""
    n = len(image)
    cuts = {0, min(op_count * DESC_BYTES, n), n}
    for i in range(op_count):
        words = struct.unpack_from('<16I', image, i * DESC_BYTES)
        op = words[0] & 0xff
        bases = ([words[7]] if op in MAC_OPS else []) + ([words[8]] if op in PARAM_OPS else [])
        for b in bases:
            if op_count * DESC_BYTES <= b < n:
                cuts.add(b)
    return sorted(2 * c for c in cuts)


def best_mode(values) -> tuple[int, int]:
    costs = [sum(code_length(v, m) for v in values) for m in range(MODES)]
    m = min(range(MODES), key=lambda i: costs[i])
    return m, costs[m]


def plan_segments(image: bytes, op_count: int):
    """[(start_nibble, count, mode)] covering the image; long runs are split at MAX_COUNT."""
    nib = nibbles(image)
    bounds = segment_bounds(image, op_count)
    segs = []
    for a, b in zip(bounds, bounds[1:]):
        for s in range(a, b, MAX_COUNT):
            e = min(b, s + MAX_COUNT)
            mode, _ = best_mode(nib[s:e])
            segs.append((s, e - s, mode))
    # merge neighbouring RAW segments: one header instead of several
    merged = []
    for s in segs:
        if merged and s[2] == 0 and merged[-1][2] == 0 and merged[-1][1] + s[1] <= MAX_COUNT:
            merged[-1] = (merged[-1][0], merged[-1][1] + s[1], 0)
        else:
            merged.append(s)
    return merged


class _BitWriter:
    def __init__(self):
        self.acc = 0; self.n = 0

    def put(self, value: int, bits: int):
        self.acc |= (value & ((1 << bits) - 1)) << self.n; self.n += bits

    def words(self) -> list[int]:
        nw = (self.n + 31) // 32
        return [(self.acc >> (32 * i)) & 0xffffffff for i in range(nw)]


def encode_image(image: bytes, op_count: int):
    """Returns (stream words, stats)."""
    if len(image) % 4:
        raise ValueError('model image length must be a multiple of 4')
    nib = nibbles(image)
    w = _BitWriter()
    segs = plan_segments(image, op_count)
    for start, count, mode in segs:
        w.put(mode | ((count - 1) << 4), HEADER_BITS)
        k = mode - 1
        for v in nib[start:start + count]:
            if mode == 0:
                w.put(v, 4)
            else:
                u = zigzag(v)
                q = u >> k
                w.put((1 << q) - 1, q + 1)          # q ones, then the zero terminator
                if k:
                    w.put(u & ((1 << k) - 1), k)
    words = w.words()
    stats = dict(raw_bytes=len(image), stream_bytes=4 * len(words), stream_bits=w.n, segments=len(segs),
                 ratio=len(image) / (4 * len(words)) if words else 1.0,
                 modes=[m for _, _, m in segs])
    return words, stats


class RiceError(ValueError):
    pass


def decode_stream(words, model_bytes: int) -> bytes:
    """Bit-exact software model of npu_rice_decoder (same error rules)."""
    acc = 0
    for i, wd in enumerate(words):
        acc |= (wd & 0xffffffff) << (32 * i)
    total_bits = 32 * len(words)
    pos = 0
    need = 2 * model_bytes
    out = []

    def take(bits):
        nonlocal pos
        if pos + bits > total_bits:
            raise RiceError('stream ended inside a code')
        v = (acc >> pos) & ((1 << bits) - 1); pos += bits
        return v

    while len(out) < need:
        hdr = take(HEADER_BITS)
        mode, count = hdr & 15, (hdr >> 4) + 1
        if mode >= MODES:
            raise RiceError(f'invalid segment mode {mode}')
        if len(out) + count > need:
            raise RiceError('segment exceeds the model image')
        k = mode - 1
        for _ in range(count):
            if mode == 0:
                out.append(take(4)); continue
            q = 0
            while take(1):
                q += 1
                if q > (15 >> k):
                    raise RiceError('Rice quotient out of range')
            u = (q << k) | (take(k) if k else 0)
            if u > 15:
                raise RiceError('Rice value out of range')
            v = (u >> 1) if not (u & 1) else -((u + 1) >> 1)
            out.append(v & 15)
    if acc >> pos:
        raise RiceError('nonzero bits after the last nibble')
    if total_bits - pos >= 32:
        raise RiceError('extra words after the last nibble')
    return bytes(out[i] | (out[i + 1] << 4) for i in range(0, need, 2))


def weight_bits(weights, mode: int | None = None) -> int:
    """Rice bits of one layer's signed INT4 weights (best k when mode is None), header excluded."""
    if mode is None:
        return min(sum(code_length(v, m) for v in weights) for m in range(1, MODES))
    return sum(code_length(v, mode) for v in weights)


if __name__ == '__main__':
    import argparse
    import json
    from pathlib import Path
    ap = argparse.ArgumentParser(description='Rice-encode compiled model packages and report the ratio.')
    ap.add_argument('packages', nargs='+', type=Path, help='package directories (model.bin + manifest.json)')
    args = ap.parse_args()
    tr = ts = 0
    for p in args.packages:
        image = (p / 'model.bin').read_bytes(); m = json.loads((p / 'manifest.json').read_text())
        words, st = encode_image(image, m['op_count'])
        assert decode_stream(words, len(image)) == image
        tr += st['raw_bytes']; ts += st['stream_bytes']
        print(f"{p.name:24} {st['raw_bytes']:6} -> {st['stream_bytes']:6} B  {st['ratio']:.3f}x  modes={st['modes']}")
    print(f'TOTAL {tr} -> {ts} B  {tr / ts:.3f}x')
