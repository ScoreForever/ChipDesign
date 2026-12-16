"""Check the ASIC-profile ABI and directed inference on the EGo1 JTAG port."""
import argparse
import hashlib
import json
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "software/host"), str(ROOT / "hardware/npu/scripts")]

import activation_codec
from delta_stream import RingInputStream
from nocpu_jtag import LIB_ID, Npu, Op, create_transport
from npu_program import compile_model, encode_tensor, reference
from npu_sequencer import CHAIN_ID, Sequencer
from test_delta_ring import build_negative_trace, make_conv_model, unpack_i4
from test_two_stage import graphs
from two_stage import STAGE, STAGE_SIGNATURE, TwoStage, compile_stages


def require(condition, description):
    if not condition:
        raise AssertionError(description)


def exchange(npu, op, addr, value, expected_error=0):
    try:
        actual = npu.command(op, addr, value)
    except RuntimeError as exc:
        if expected_error and str(exc).startswith(f"NPU error {expected_error}:"):
            return None
        raise
    require(not expected_error, f"Expected NPU error {expected_error} at {addr:#x}")
    return actual


def check_stages(npu):
    shallow, deep = graphs()
    pair = compile_stages(shallow, deep)
    session = TwoStage(npu, pair)
    start = npu.read(0x2c)
    rows = []
    for left, right in [(6, 1), (3, 3), (1, 3), (1, 4), (2, 1), (7, 0)]:
        inputs = [1, 2, -3, 4, 5, 6, right, left]
        ref = reference(shallow, inputs)
        margin = abs(left - right)
        early = margin >= pair.threshold
        expected = ref["head"] if early else reference(deep, ref["h"])["out"]
        result = session.infer(encode_tensor(inputs, "i4"))
        require((result.output, result.early, result.margin) ==
                (encode_tensor(expected, "i32"), early, margin), "Two-stage result mismatch")
        require(result.model_payload_bytes == (0 if early else 4 * len(session.words)),
                "Unexpected deep payload size")
        address = 16384 - len(pair.shallow.image)
        require(npu.read_activation(address, len(pair.shallow.image)) == pair.shallow.image,
                "Pinned shallow image changed")
        rows.append(dict(margin=margin, early=early, output=expected,
                         model_payload_bytes=result.model_payload_bytes))
    end = (start + sum(1 if row["early"] else 2 for row in rows)) & 0xffffffff
    require((npu.read(0x2c), npu.read(0x30)) == (end, end), "Two-stage job counter mismatch")
    return rows


def expected_conv(model, package, frame):
    values = unpack_i4(frame, package.manifest["input_elements"])
    return encode_tensor(reference(model, values)["y"], package.manifest["output_dtype"])


def check_sparse(npu):
    model = make_conv_model(h=8, w=8, c=8, kh=3, kw=3, seed=101)
    package = compile_model(model, placement={"x": 0, "y": 256})
    npu.load_model(package)
    rng = random.Random(202)
    first = bytes(rng.getrandbits(8) for _ in range(256))
    patched = bytearray(first)
    for i in range(16):
        patched[20 + i] ^= 0x35
        patched[180 + i] ^= 0x5a
    second = bytes(patched)
    third = second[:100] + b"\x12\x34\x56\x78" + second[104:]
    previous = None
    rows = []
    for frame, wire_bytes in zip((first, second, third, third), (256, 40, 8, 4)):
        actual = npu.infer_delta(frame, prev_frame=previous)
        require(actual == expected_conv(model, package, frame), "Sparse inference mismatch")
        require(npu.last_delta_stats["wire_bytes"] == wire_bytes, "Unexpected delta payload size")
        rows.append(dict(wire_bytes=wire_bytes, output_sha256=hashlib.sha256(actual).hexdigest()))
        previous = frame
    return rows


def check_ring(npu):
    model = make_conv_model(h=1, w=8, c=8, kh=1, kw=3, seed=303)
    package = compile_model(model, placement={"x": 0, "y": 32})
    npu.load_model(package)
    rng = random.Random(404)
    cols = [bytes(rng.getrandbits(8) for _ in range(4)) for _ in range(8)]
    ring = RingInputStream(input_bytes=32, col_bytes=4)
    offset, window = ring.initial_frame(b"".join(cols))
    npu.set_input_ring(offset)
    actual = npu.infer(window)
    require(actual == expected_conv(model, package, window), "Initial ring output mismatch")
    rows = [dict(offset=offset, output_sha256=hashlib.sha256(actual).hexdigest())]
    for step in range(1, 11):
        column = bytes(rng.getrandbits(8) for _ in range(4))
        cols = cols[1:] + [column]
        actual = npu.infer_ring_step(ring, column)
        require(actual == expected_conv(model, package, b"".join(cols)), f"Ring output mismatch at step {step}")
        offset = npu.read(0x8c)
        require(offset == (4 * step) % 32, f"Ring offset mismatch at step {step}")
        rows.append(dict(offset=offset, output_sha256=hashlib.sha256(actual).hexdigest()))
    return rows


def check_negative(npu):
    errors = []
    for row in build_negative_trace():
        op, addr, value, expected_error, mask, expected = (int(field, 16) for field in row.split())
        # The direct RTL trace's 0x80 operation represents one data write to
        # the explicit address. The positive board cases exercise real bursts.
        if op == 0x80:
            op = Op.WRITE
        actual = exchange(npu, op, addr, value, expected_error)
        if expected_error:
            errors.append(dict(address=hex(addr), error=expected_error))
        elif mask:
            require(actual & mask == expected & mask, f"Unexpected readback at {addr:#x}")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ftdi-url", required=True)
    parser.add_argument("--tck-khz", type=int, choices=(1000, 7500), default=1000)
    parser.add_argument("--sys-clk-mhz", type=float, default=50)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    transport, close = create_transport("mpsse", ftdi_url=args.ftdi_url, tck_khz=args.tck_khz,
                                        sys_clk_mhz=args.sys_clk_mhz, fast=True)
    result = dict(passed=False, tck_hz=transport.frequency, sys_clk_mhz=args.sys_clk_mhz)
    try:
        npu = Npu(transport)
        npu.command(Op.RESET)
        Sequencer(transport).clear()
        require(npu.features() == 0xf, "Unexpected protocol capability bits")
        require(npu.read(STAGE) == STAGE_SIGNATURE, "Two-stage signature missing")
        for register in (LIB_ID, CHAIN_ID, activation_codec.ID):
            # A missing extension must return the controller's unknown-address response.
            exchange(npu, Op.READ, register, 0, expected_error=2)
        result.update(features=npu.features(), stage_signature=hex(STAGE_SIGNATURE),
                      absent_extensions=["model_library", "resident_script", "activation_codec"],
                      two_stage=check_stages(npu), sparse=check_sparse(npu), ring=check_ring(npu),
                      negative=check_negative(npu), passed=True)
        print(f"PASS ASIC profile at {transport.frequency:g} Hz")
    except Exception as exc:
        result["error"] = repr(exc)
        raise
    finally:
        close()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
