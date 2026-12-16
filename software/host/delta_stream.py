"""Sparse delta-frame input encoding (SKIP_AND_WRITE) and ring input buffer helpers.

Hardware contract (npu_command_controller.sv + npu_control_subsystem.sv):
- Feature bit 2 (0x80 & 4): sequential 32-bit writes to 0x38000+4*i during
  INPUT_BEGIN..INPUT_COMMIT. Each run starts with header
  (skip_words << 16) | run_words followed by run_words data words.
- Feature bit 3 (0x80 & 8): CSR 0x8c (INPUT_RING) sets a 4-byte aligned byte
  offset (< input_bytes) added modulo input_bytes to NPU reads inside
  [input_base, input_base + input_bytes).
"""
from __future__ import annotations

import struct

try:
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None

DELTA_WINDOW = 0x38000
INPUT_RING_CSR = 0x8C
FEATURE_DELTA_INPUT = 1 << 2
FEATURE_RING_INPUT = 1 << 3


def _pad4(data: bytes) -> bytes:
    rem = len(data) & 3
    return data if rem == 0 else data + b'\x00' * (4 - rem)


def encode_sparse_delta(prev_bytes: bytes, curr_bytes: bytes, *, merge_gap: int = 1):
    """Encode word-level differences between prev_bytes and curr_bytes.

    Returns (words, stats). `words` is None when the delta stream is not
    strictly smaller than sending the raw aligned payload.
    """
    if len(prev_bytes) != len(curr_bytes):
        raise ValueError('prev_bytes and curr_bytes must have identical length')
    if not curr_bytes:
        raise ValueError('empty activation payload')
    raw_len = len(curr_bytes)
    p = _pad4(prev_bytes)
    c = _pad4(curr_bytes)
    n_words = len(c) // 4

    if _np is not None:
        pa = _np.frombuffer(p, dtype='<u4')
        ca = _np.frombuffer(c, dtype='<u4')
        diff_idx = _np.flatnonzero(pa != ca).tolist()
        curr_words = ca.tolist()
    else:
        pw = struct.unpack(f'<{n_words}I', p)
        curr_words = list(struct.unpack(f'<{n_words}I', c))
        diff_idx = [i for i, (a, b) in enumerate(zip(pw, curr_words)) if a != b]

    if not diff_idx:
        words = [0]
        return words, dict(raw_bytes=raw_len, wire_bytes=4, changed_words=0,
                           runs=1, savings_ratio=1.0 - 4.0 / (n_words * 4))

    # Coalesce adjacent changed runs separated by <= merge_gap unchanged words.
    runs = []
    start = end = diff_idx[0]
    for idx in diff_idx[1:]:
        if idx - end - 1 <= merge_gap:
            end = idx
        else:
            runs.append((start, end + 1))
            start = end = idx
    runs.append((start, end + 1))

    words = []
    cursor = 0
    for r_start, r_end in runs:
        skip = r_start - cursor
        run_len = r_end - r_start
        words.append((skip << 16) | run_len)
        words.extend(curr_words[r_start:r_end])
        cursor = r_end

    wire_bytes = len(words) * 4
    padded_bytes = n_words * 4
    stats = dict(raw_bytes=raw_len, wire_bytes=wire_bytes,
                 changed_words=len(diff_idx), runs=len(runs),
                 savings_ratio=1.0 - wire_bytes / padded_bytes)
    if wire_bytes >= padded_bytes:
        return None, stats
    return words, stats


def decode_sparse_delta(prev_bytes: bytes, words: list[int], total_bytes: int | None = None) -> bytes:
    """Reference software decoder matching hardware SKIP_AND_WRITE semantics."""
    if total_bytes is None:
        total_bytes = len(prev_bytes)
    buf = bytearray(_pad4(prev_bytes))
    n_words = len(buf) // 4
    cursor = 0
    i = 0
    while i < len(words):
        hdr = words[i]
        i += 1
        skip = (hdr >> 16) & 0xFFFF
        run = hdr & 0xFFFF
        cursor += skip
        if cursor + run > n_words or i + run > len(words):
            raise ValueError('delta stream out of bounds or truncated')
        for _ in range(run):
            buf[cursor * 4:(cursor + 1) * 4] = struct.pack('<I', words[i])
            cursor += 1
            i += 1
    return bytes(buf[:total_bytes])


def ring_column_delta_words(write_offset_bytes: int, column_bytes: bytes) -> list[int]:
    """Encode a single ring-buffer column update as a 1-run SKIP_AND_WRITE stream."""
    if write_offset_bytes < 0 or (write_offset_bytes & 3) != 0:
        raise ValueError('write_offset_bytes must be 4-byte aligned')
    padded = _pad4(column_bytes)
    n_words = len(padded) // 4
    skip_words = write_offset_bytes // 4
    return [(skip_words << 16) | n_words, *struct.unpack(f'<{n_words}I', padded)]


class RingInputStream:
    """Host-side sliding-window ring buffer state for 1D/audio streaming models."""

    def __init__(self, input_bytes: int, col_bytes: int):
        if input_bytes <= 0 or (input_bytes & 3) != 0:
            raise ValueError('input_bytes must be positive and 4-byte aligned')
        if col_bytes <= 0 or (col_bytes & 3) != 0 or input_bytes % col_bytes != 0:
            raise ValueError('col_bytes must be 4-byte aligned and divide input_bytes')
        self.input_bytes = input_bytes
        self.col_bytes = col_bytes
        self.ring_offset = 0
        self.initialized = False

    def reset(self):
        self.ring_offset = 0
        self.initialized = False

    def initial_frame(self, full_window: bytes) -> tuple[int, bytes]:
        if len(full_window) != self.input_bytes:
            raise ValueError(f'expected {self.input_bytes} bytes, got {len(full_window)}')
        self.ring_offset = 0
        self.initialized = True
        return 0, full_window

    def push_column(self, new_column: bytes) -> tuple[int, int, bytes]:
        """Return (physical_write_offset, next_ring_offset, new_column)."""
        if not self.initialized:
            raise RuntimeError('RingInputStream must be initialized with initial_frame first')
        if len(new_column) != self.col_bytes:
            raise ValueError(f'expected {self.col_bytes} bytes, got {len(new_column)}')
        write_offset = self.ring_offset
        self.ring_offset = (self.ring_offset + self.col_bytes) % self.input_bytes
        return write_offset, self.ring_offset, new_column
