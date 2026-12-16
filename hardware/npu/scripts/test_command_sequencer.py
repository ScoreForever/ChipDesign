#!/usr/bin/env python3
"""Exercise the sequencer through the real JTAG pins on RTL or a gate netlist.

Generate the same vector for RTL/SDF: add --generate-only, then compile
tb_npu_sequencer_jtag.sv with the chosen implementation and run +TRACE=<path>.
"""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from test_resident_activations import ChainRecorder, Op, chain_trace, residual_block_chain


ROOT = Path(__file__).resolve().parents[3]
TB = "hardware/soc/sim/tb/tb_npu_sequencer_jtag.sv"
ID = 0x3F000
STATUS = 0x3F004
CONTROL = 0x3F008
PUSH = 0x40000
STATUS_MASK = 0xFFFF1F7F
WAIT = 0x02000000
END = 0xFF000000


class Trace(ChainRecorder):
    """Packet trace and reserved opcodes handled only by the pin testbench."""

    def push_words(self, words):
        for start in range(0, len(words), 8):
            group = words[start:start + 8]
            self.raw(0xF3, data=len(group))
            self.rows.extend(f"{word:08x}" for word in group)

    def terminal(self, consumed, error=0):
        value = (consumed << 16) | ((error << 8 | 0x40) if error else 0x20) | 8
        self.raw(0xF0, mask=STATUS_MASK, value=value)


def error_scenarios(trace):
    trace.raw(1, 0, mask=0xFFFFFFFF, value=0x00050000)  # legacy wire ABI
    trace.raw(1, ID, mask=0xFFFFFFFF, value=0x53455101)
    trace.raw(1, STATUS, mask=STATUS_MASK, value=8)
    trace.raw(2, CONTROL, 1, error=4)  # empty GO
    trace.push_words([END] * 8)
    trace.raw(1, STATUS, mask=STATUS_MASK, value=0)
    trace.raw(2, PUSH + 32, END, error=4)  # reject ninth word, don't overwrite first
    trace.raw(2, CONTROL, 2)
    trace.raw(1, STATUS, mask=STATUS_MASK, value=8)

    for word in (0x01000001, WAIT, 0x03000000, END):
        trace.push_words([word, END])
        trace.raw(2, CONTROL, 1)
        trace.terminal(1, 8)  # bad opcode, unmatched WAIT, zero block, or trailing data
        trace.raw(2, CONTROL, 1, error=4)  # sticky fault requires explicit CLEAR
        trace.raw(2, CONTROL, 2)

    # Leave the parser waiting for an address. The host can query status but a
    # competing legacy request and CLEAR are both rejected during execution.
    trace.push_words([0x01000007])
    trace.raw(2, CONTROL, 1)
    trace.raw(1, STATUS, mask=STATUS_MASK, value=0x00010018)
    trace.raw(1, 0, error=4)
    trace.raw(2, CONTROL, 2, error=4)
    trace.push_words([0, 0])
    trace.terminal(3, 5)  # START failed: no validated model or input
    trace.raw(2, CONTROL, 2)
    trace.raw(9)
    trace.raw(1, 0, mask=0xFFFFFFFF, value=0x00050000)
    trace.raw(0xF2, data=1)


def sequence_words(rows, *, jobs=4, output_words=5):
    """Encode the legacy recorder's commands; check final reads after END."""
    words, output_reads, writes = [], [], []
    waits = 0

    def flush_writes():
        if writes:
            words.extend((0x03000000 | len(writes), writes[0][0]))
            words.extend(data for _, data in writes)
            writes.clear()

    for row in rows:
        op, addr, data, error, mask, value = map(lambda field: int(field, 16), row.split())
        if error:
            raise AssertionError("legacy chain contains a failing command")
        if op == Op.WRITE or op == 0x80:
            if writes and addr != writes[-1][0] + 4:
                flush_writes()
            writes.append((addr, data))
        else:
            flush_writes()
            if op == 0xF0:
                waits += 1  # payload words may also equal the WAIT opcode
                words.append(WAIT)
            elif op == Op.READ or op == 0x81:
                if 0x20000 <= addr < 0x24000:
                    output_reads.append((addr, mask, value))
            elif Op.MODEL_BEGIN <= op <= Op.ACK:
                words.extend((0x01000000 | op, addr, data))
            else:
                raise AssertionError(f"unexpected chain op: {op:#x}")
    flush_writes()
    words.append(END)
    if waits != jobs or len(output_reads) != output_words:
        raise AssertionError(f"expected {jobs} jobs and {output_words} output words")
    return words, output_reads


def generate(out, rice_modes):
    trace = Trace()
    error_scenarios(trace)
    full, frame, jobs = residual_block_chain()
    details = []
    for phase, rice in enumerate(rice_modes, start=2):
        kind = "rice" if rice else "raw"
        recorded, loads = chain_trace(full, frame, jobs, out / kind, rice=rice,
                                      resident=True, check_intermediates=False)
        assert all(load["rice_used"] == rice for load in loads)
        words, output_reads = sequence_words(recorded.rows)
        (out / f"{kind}_program.json").write_text(json.dumps(words) + "\n")

        trace.raw(9)
        trace.push_words(words[:8])
        trace.raw(2, CONTROL, 1)
        trace.push_words(words[8:])
        trace.terminal(len(words))
        trace.raw(1, 0x2C, mask=0xFFFFFFFF, value=4 * (phase - 1))  # four STARTs per chain
        trace.raw(1, 0x30, mask=0xFFFFFFFF, value=4 * (phase - 1))  # last task completed
        for addr, mask, value in output_reads:
            trace.raw(1, addr, mask=mask, value=value)
        trace.raw(2, CONTROL, 2)
        trace.raw(0xF2, data=phase)
        details.append({"mode": kind, "programs": 4, "words": len(words),
                        "logits": [value for _, _, value in output_reads],
                        "logit_addresses": [addr for addr, _, _ in output_reads],
                        "model_payload_bytes": sum(load["payload_bytes"] for load in loads),
                        "activation_write_bytes": sum(load["host_bytes"] for load in loads)})

    # Replay the first loaded job with a five-cycle runtime budget. A START
    # command can succeed while the executing job later fails. WAIT must
    # propagate that asynchronous job fault, not merely the command reply.
    start = words.index(0x01000007)
    assert words[start:start + 4] == [0x01000007, 0, 0, WAIT]
    bad_job = words[:start] + [0x01000002, 0x28, 5] + words[start:start + 4]
    trace.raw(9)
    trace.push_words(bad_job[:8])
    trace.raw(2, CONTROL, 1)
    trace.push_words(bad_job[8:])
    trace.terminal(len(bad_job), 10)
    trace.raw(1, 4, mask=0x49, value=0x40)
    trace.raw(2, CONTROL, 2)
    trace.raw(9)
    trace.raw(1, 4, mask=0x49, value=0)
    trace.raw(0xF2, data=4)

    # A completed job still needs its WAIT boundary. If premature ACK were
    # dispatched, it could clear DONE before WAIT observed it.
    no_wait = words[:start] + words[start:start + 3] + [0x01000008]
    trace.push_words(no_wait[:8])
    trace.raw(2, CONTROL, 1)
    trace.push_words(no_wait[8:])
    trace.terminal(len(no_wait), 8)
    trace.raw(0xF1, data=3000)
    trace.raw(1, 4, mask=0x49, value=8)
    trace.raw(9)
    trace.raw(1, 4, mask=0x49, value=0)
    trace.raw(2, CONTROL, 2)
    trace.push_words([END])
    trace.raw(2, CONTROL, 1)
    trace.terminal(1)
    trace.raw(2, CONTROL, 2)
    trace.raw(0xF2, data=5)

    # A real reset also recovers a segment stalled for a missing address.
    trace.push_words([0x01000002])
    trace.raw(2, CONTROL, 1)
    trace.raw(1, STATUS, mask=STATUS_MASK, value=0x00010018)
    trace.raw(0xF4)
    trace.raw(1, ID, mask=0xFFFFFFFF, value=0x53455101)
    trace.raw(1, STATUS, mask=STATUS_MASK, value=8)
    trace.raw(1, 0, mask=0xFFFFFFFF, value=0x00050000)
    trace.raw(0xF2, data=6)

    path = out / "sequencer.trace"
    path.write_text("\n".join(trace.rows) + "\n")
    (out / "vector.json").write_text(json.dumps(details, indent=2) + "\n")
    return path


def run(command, log):
    with log.open("w") as capture:
        result = subprocess.run([str(part) for part in command], cwd=ROOT, text=True,
                                stderr=subprocess.STDOUT, stdout=capture, timeout=3600)
    content = log.read_text(errors="replace")
    if result.returncode or "FATAL" in content:
        raise RuntimeError(f"simulation failed, see {log}\n{content[-4000:]}")
    return content


def pin_parser(description, output, memory_modes):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--output", type=Path, default=ROOT / output)
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--simulator", choices=("iverilog", "xrun"), default="iverilog")
    parser.add_argument("--memory", choices=memory_modes, default=memory_modes[0])
    parser.add_argument("--macro-model", type=Path, help="RA1SHD simulation model for --memory ra1shd")
    parser.add_argument("--tck-ns", type=float, default=1000.0)
    return parser


def run_trace(args, path, *, resident=False):
    out = path.parent
    print(f"Generated {path}", flush=True)
    if args.generate_only:
        return

    sources = (ROOT / "hardware/soc/sim/filelists/chipdesign_nocpu.f").read_text().splitlines()
    defines = {
        "behavioral": [],
        "fpga_mem": ["CHIPDESIGN_FPGA_MEM"],
        "ra1shd": ["NPU_USE_RA1SHD_MODEL", "NPU_USE_RA1SHD_ACTIVATION", "NPU_ENABLE_WAVE_TRACE=0"],
    }[args.memory]
    if resident and args.memory == "ra1shd":
        defines.append("CHIPDESIGN_ASIC_RESIDENT")
    if args.macro_model:
        sources.append(args.macro_model.resolve())
    plusargs = [f"+TRACE={path.as_posix()}", f"+TCK_NS={args.tck_ns:g}"]
    if args.simulator == "iverilog":
        image = out / "sequencer.vvp"
        run(["iverilog", "-g2012", "-s", "tb_npu_sequencer_jtag", "-o", image,
             *["-D" + define for define in defines], *sources, TB],
            out / "compile.log")
        content = run(["vvp", image, *plusargs], out / "run.log")
    else:
        # The vendor macro has positive hold limits even on an RTL connection
        # with zero interconnect delay. This run tests its functional interface.
        # Enable macro timing checks on the SDF gate netlist.
        timing = ["-notimingchecks"] if args.memory == "ra1shd" else []
        content = run(["xrun", "-64bit", "-sv", "-xmlibdirname", out / "xcelium.d",
                       "-logfile", out / "xrun.log", "-top", "tb_npu_sequencer_jtag",
                       *timing, *[f"+define+{define}" for define in defines], *sources, TB, *plusargs],
                      out / "run.log")
    if "PASS sequencer JTAG" not in content:
        raise RuntimeError(f"missing PASS, see {out / 'run.log'}")
    print("\n".join(line for line in content.splitlines()
                    if line.startswith(("SEQ phase=", "PASS sequencer JTAG"))))


def main():
    parser = pin_parser(__doc__, "build/command_sequencer", ("behavioral", "fpga_mem", "ra1shd"))
    parser.add_argument("--rice", choices=("both", "on", "off"), default="both")
    parser.add_argument("--asic-resident", action="store_true",
                        help="replay the original FIFO traces on the resident-chain ASIC")
    args = parser.parse_args()
    if args.asic_resident and args.memory != "ra1shd":
        parser.error("--asic-resident requires --memory ra1shd")
    if (args.memory == "ra1shd") != (args.macro_model is not None):
        parser.error("--macro-model is required only for --memory ra1shd")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    path = generate(out, {"both": [False, True], "on": [True], "off": [False]}[args.rice])
    run_trace(args, path, resident=args.asic_resident)


if __name__ == "__main__":
    main()
