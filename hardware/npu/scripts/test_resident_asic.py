#!/usr/bin/env python3
"""Build a resident-chain pin replay for RTL, mapped gates and SDF.

Use --full-library on RTL to cross all four model banks, fill the full 32 KiB
image and exercise every directory entry. --directed-s2 uses the EGo1 staged
residual-block fixture and needs NumPy on the trace-generation host. The
default short replay is suitable for gates. All modes use +TRACE and +TCK_NS.
"""
from dataclasses import replace
import hashlib
import json
import struct
import sys

from test_command_sequencer import ROOT, Trace, ID, STATUS, CONTROL, pin_parser, run_trace
from test_resident_activations import Npu, Op, compile_model, encode_tensor, reference
import activation_codec as codec
from nocpu_jtag import LIB_ID, LIB_SIGNATURE, LIB_SELECT, LIB_IMAGE
from npu_sequencer import CHAIN_ID, CHAIN_SIGNATURE, CHAIN_GO, CLEAR, SEQ_SIGNATURE


class ResidentTrace(Trace):
    """Record the actual host library and script installers as pin transactions."""

    fast = True
    write_chunk_words = 2048

    def __init__(self):
        super().__init__()
        self.regs.update({ID: SEQ_SIGNATURE, LIB_ID: LIB_SIGNATURE, CHAIN_ID: CHAIN_SIGNATURE,
                          codec.ID: codec.SIGNATURE, STATUS: 8})

    def write_block(self, addr, words):
        self.raw(0xF5, addr, len(words))
        self.rows.extend(f"{word:08x}" for word in words)

    def select_library_slot(self, token, manifest):
        self.raw(Op.WRITE, LIB_SELECT, token)
        self.raw(Op.READ, 0x10, mask=0xffffffff, value=manifest["model_bytes"])


def pack_expected(raw):
    """Apply the host's output code table to independently computed activations."""
    bits = count = 0
    for index in range(2 * len(raw)):
        symbol = (raw[index // 2] >> (4 * (index % 2))) & 15
        code, size = codec.OUTPUT_CODES[codec.OUTPUT_GROUP[index % 32]][symbol]
        bits |= code << count
        count += size
    words = [(bits >> offset) & 0xffffffff for offset in range(0, count, 32)]
    assert 4 * len(words) < len(raw)
    assert codec.decode_output(words, len(raw)) == raw
    return words


def models(full_library):
    shape = [1, 8, 8]
    relu = dict(input=dict(name="x", shape=shape),
                nodes=[dict(op="ReLU", input="x", output="y")])
    requant = dict(input=dict(name="x", shape=shape),
                   nodes=[dict(op="Requant", input="x", output="y", multiplier=[0x4000], shift=[0])])
    programs = [relu, requant] * (8 if full_library else 1)
    packages = []
    for slot, program in enumerate(programs):
        placement = {"x": 32 * (slot % 2), "y": 32 * (1 - slot % 2)}
        pkg = compile_model(program, placement=placement, persist=["y"])
        if full_library:
            # Slots 4, 8 and 12 start one word before each macro boundary.
            # Unique tails prevent host interning from removing the padding.
            size = 2048 + {0: -4, 15: 4}.get(slot, 0)
            image = pkg.image.ljust(size, bytes([slot + 1]))
            pkg = replace(pkg, image=image, manifest={**pkg.manifest, "model_bytes": size})
        packages.append(pkg)
    return programs, packages


def small_cases(full_library):
    programs, packages = models(full_library)
    frames = []
    for seed in (7, 3):
        frame = [seed, -2, 0, 0, 0, 0, -1, 0, 0, 0, 0, seed - 1, 0, 0, 1, 0] * 4
        expected = frame
        for program in programs:
            expected = reference(program, expected)["y"]
        frames.append((encode_tensor(frame, "i4"), encode_tensor(expected, "i4")))
    return packages, 0, frames


def directed_s2_cases():
    """Reuse the board fixture and verify the independently regenerated golden hashes."""
    board = ROOT / "verification/fpga/results/2026-12-16-resident-chain"
    sys.path[:0] = [str(ROOT), str(board / "reproduce")]
    from directed_s2_fixture import fixture
    from software.compiler.ir import oracle_reference
    from software.compiler.resident import HybridRuntime, SramMock
    from software.compiler.runtime import encode_tensor_np

    plan, inputs = fixture()
    runner = HybridRuntime(Npu(SramMock()), plan)
    jobs = runner.jobs
    output_base, output_size, name = jobs[-1].stage_out
    assert len(jobs) == 5 and output_size == 4096
    golden = json.loads((board / "evidence/s2-chain-7500.json").read_text())["frames"]
    frames = []
    # One dense frame and one sparse frame with data on both sides of the split.
    for index, frame in enumerate(inputs[:2]):
        tensors = oracle_reference(plan.graph, frame)
        offset, raw = runner._payload(jobs[0], *jobs[0].writes[0], tensors)
        expected = encode_tensor_np(tensors[name].ravel(), plan.tensor_descs[name].dtype)
        assert offset == 0 and len(raw) == 8192 and len(expected) == output_size
        assert hashlib.sha256(expected).hexdigest() == golden[index]["output_sha256"]
        frames.append((raw, expected))
    return [job.package for job in jobs], output_base, frames


def generate_resident(out, *, full_library=False, directed_s2=False):
    trace = ResidentTrace()
    npu = Npu(trace)
    npu.read(ID)
    npu.read(codec.ID)
    trace.raw(Op.WRITE, LIB_SELECT, 16, error=5)
    packages, output_base, cases = directed_s2_cases() if directed_s2 else small_cases(full_library)
    input_base = packages[0].manifest["input_base"]
    library = npu.install_model_library(packages)
    if full_library:
        assert (library["slots"], library["model_bytes"]) == (16, 32768)
    chain = npu.install_resident_chain()
    trace.raw(Op.WRITE, LIB_IMAGE, 0, error=5)
    trace.raw(Op.WRITE, CHAIN_GO, chain.script_id, error=8)
    frames = []
    for phase, (raw, expected_raw) in enumerate(cases, 1):
        encoded = codec.encode_input(raw)
        packed = pack_expected(expected_raw)

        npu.select_model(0, expected_tag=library["tag"])
        npu.write(0x7c, 0x80000000 | len(raw) << 16)
        npu.command(Op.INPUT_BEGIN)
        if directed_s2 and 4 * len(encoded) >= len(raw):
            # Dense inputs take the same raw fallback as the board driver.
            npu.write_block(0x20000 + input_base, struct.unpack(f"<{len(raw) // 4}I", raw))
            encoded = None
        else:
            npu.write(codec.UNPACK, (len(raw) << 16) | input_base)
            npu.write_block(codec.INPUT_WINDOW, encoded)
        npu.command(Op.INPUT_COMMIT)
        npu.write(CHAIN_GO, chain.script_id)
        if directed_s2:
            # This five-program chain is longer than 80 immediate status polls
            # at fast TCK. Pause at idle before normal terminal polling.
            trace.raw(0xF1, data=80000)
        trace.terminal(len(packages))
        for reg in (0x2c, 0x30):
            trace.raw(Op.READ, reg, mask=0xffffffff, value=phase * len(packages))

        for index, (word,) in enumerate(struct.iter_unpack("<I", expected_raw)):
            trace.raw(Op.READ, 0x20000 + output_base + 4 * index, mask=0xffffffff, value=word)
        trace.raw(Op.WRITE, codec.PACK, (len(expected_raw) << 16) | output_base,
                  mask=0xffffffff, value=4 * len(packed))
        for index, word in enumerate(packed):
            trace.raw(Op.READ, codec.OUTPUT_WINDOW + 4 * index, mask=0xffffffff, value=word)
        npu.write(CONTROL, CLEAR)
        trace.raw(0xF2, data=phase)
        frames.append({"raw_input_bytes": len(raw), "raw_output_bytes": len(expected_raw),
                       "input_sha256": hashlib.sha256(raw).hexdigest(),
                       "output_sha256": hashlib.sha256(expected_raw).hexdigest(),
                       "input_packed": encoded is not None,
                       "wire_input_bytes": 4 * len(encoded) if encoded else len(raw),
                       "packed_output_bytes": 4 * len(packed),
                       "started_and_completed": phase * len(packages)})
    trace.raw(Op.RESET)
    trace.raw(Op.WRITE, CHAIN_GO, chain.script_id, error=4)
    trace.raw(Op.WRITE, LIB_SELECT, library["tag"] << 4, error=5)
    trace.raw(0xF2, data=3)
    path = out / "sequencer.trace"
    path.write_bytes(("\n".join(trace.rows) + "\n").encode("ascii"))
    (out / "vector.json").write_text(json.dumps({"library": library, "script_id": chain.script_id,
                                                  "slots": chain.slots, "frames": frames}, indent=2) + "\n")
    return path


def main():
    parser = pin_parser(__doc__, "build/resident_asic", ("ra1shd", "fpga_mem"))
    case = parser.add_mutually_exclusive_group()
    case.add_argument("--full-library", action="store_true")
    case.add_argument("--directed-s2", action="store_true")
    parser.set_defaults(simulator="xrun", tck_ns=132.0)
    args = parser.parse_args()
    if not args.generate_only and (args.memory == "ra1shd") != (args.macro_model is not None):
        parser.error("--macro-model is required only for --memory ra1shd")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    trace = generate_resident(out, full_library=args.full_library, directed_s2=args.directed_s2)
    run_trace(args, trace, resident=True)


if __name__ == "__main__":
    main()
