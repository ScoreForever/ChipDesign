"""Build deterministic JTAG pin-level regressions for the cf49408 dual-SRAM design."""
from pathlib import Path
import argparse
import hashlib
import json
import sys

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "hardware/npu/scripts"))
import test_delta_ring as delta
import test_two_stage as stages
import activation_codec as codec
from nocpu_jtag import Op


def unpack_case():
    """Run while the 32-byte input of the ring model is configured and idle."""
    rec = delta.TraceRecorder()
    raw = bytes([0, 0, 1, 0, 0, 0, 0, 0]) * 4
    packed = codec.encode_input(raw)
    if not 1 < len(packed) < len(raw) // 4:
        raise ValueError("Expected a compressed multi-word input")
    rec.raw(Op.WRITE, 0x8c, 0)
    rec.raw(Op.READ, codec.ID, mask=0xffffffff, value=codec.SIGNATURE_UNPACK_ONLY)
    rec.raw(Op.INPUT_BEGIN)
    rec.raw(Op.WRITE, codec.UNPACK, len(raw) << 16)
    rec.raw(Op.INPUT_COMMIT, error=7)  # incomplete
    for i, word in enumerate(packed):
        rec.raw(Op.WRITE, codec.INPUT_WINDOW + 4*i, word)
    rec.raw(Op.INPUT_COMMIT)
    for i in range(0, len(raw), 4):
        rec.raw(Op.READ, 0x20000 + i, mask=0xffffffff,
                value=int.from_bytes(raw[i:i+4], "little"))
    rec.raw(Op.WRITE, codec.PACK, len(raw) << 16, mask=0xffffffff, value=0)
    rec.raw(Op.READ, codec.OUTPUT_WINDOW, error=8)
    return rec.rows


def prefix_through(rows, marker, number):
    for i, row in enumerate(rows):
        if row.startswith(marker):
            number -= 1
            if number == 0:
                return rows[:i+1]
    raise ValueError("Missing trace checkpoint " + marker)


def generate(short, decode):
    video, _ = delta.build_video_delta_trace()
    audio = delta.build_audio_ring_trace()
    staged = stages.StagedTest().trace()
    if short:
        # Two complete input/output pairs per stream. For the staged case,
        # include an early exit and a miss with deep load and shallow restore.
        # Keep the boundary words of each extra shallow-image audit readback.
        video = prefix_through(video, "08 ", 2)
        audio = prefix_through(audio, "08 ", 2)
        staged = prefix_through(staged, "01 00023ffc ", 2)
        shallow_size = len(stages.compile_stages(*stages.graphs()).shallow.image)
        staged = [row for row in staged if not (row.startswith("01 ") and
                  0x24000 - shallow_size < int(row.split()[1], 16) < 0x23ffc)]
    tests = {"video_delta": video, "audio_ring": audio}
    if decode:
        tests["unpack_only"] = unpack_case()
    if not short:
        tests["invalid_inputs"] = delta.build_negative_trace()
    tests["two_stage"] = staged
    trace, cases = [], {}
    for name, rows in tests.items():
        if trace and name != "unpack_only":
            trace.append("09 0 0 0 0 0")  # controller soft reset
        cases[name] = {"first_row": len(trace)+1, **stats(rows)}
        trace += rows
    return trace, cases


def stats(rows):
    rows = [tuple(int(x, 16) for x in row.split()) for row in rows]
    return dict(rows=len(rows), commands=sum(r[0] < 0x80 for r in rows),
                bursts=sum(r[0] in (0x80, 0x81) for r in rows),
                completed_jobs=sum(r[0] == 0xf0 for r in rows),
                expected_errors=sum(r[3] != 0 for r in rows),
                checked_sram_read_bytes=sum(bin(r[4]).count("1") // 8 for r in rows
                    if r[0] in (Op.READ, 0x81) and 0x20000 <= r[1] < 0x24000))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--act-decode", action="store_true")
    parser.add_argument("--short", action="store_true")
    args = parser.parse_args()
    trace, cases = generate(args.short, args.act_decode)
    data = ("\n".join(trace)+"\n").encode("ascii")
    info = dict(sha256=hashlib.sha256(data).hexdigest(), short=args.short,
                act_decode=args.act_decode, total=stats(trace), cases=cases)
    args.trace.parent.mkdir(parents=True, exist_ok=True)
    args.trace.write_bytes(data)
    args.trace.with_suffix(".json").write_bytes((json.dumps(info, indent=2)+"\n").encode())
    print(info["total"])


if __name__ == "__main__":
    main()
