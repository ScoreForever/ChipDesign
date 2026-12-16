#!/usr/bin/env python3
"""Run one resident-chain pin-level regression on the routed seven-SRAM ASIC."""
from pathlib import Path
import argparse
import fcntl
import gzip
import hashlib
import json
import re
import sys
import time

def diagnostic_counts(diagnostic):
    return dict(fatal_diagnostics=len(diagnostic['fatal']),
                unexpected_iopath_diagnostics=len(diagnostic['unexpected_sdfnep']),
                unexpected_timing_arc_diagnostics=len(diagnostic['unexpected_sdfnet']),
                accepted_model_ifnone_path_warnings=diagnostic['accepted_ifnone_paths']['total'],
                accepted_sram_negedge_period_warnings=diagnostic['accepted_sram_negedge_period'])


def annotation_statistics(log):
    stats = {}
    for field, label in (('path_delays', 'Pathdelays'), ('timing_checks', 'Tchecks')):
        match = re.search(r'No\. of ' + label + r'\s*=\s*(\d+)\s+No\. of Disabled ' + label +
                          r'\s*=\s*(\d+)\s+Annotated\s*=\s*([\d.]+)%\s*\((\d+)/(\d+)\)', log)
        if match:
            total, disabled, percent, annotated, eligible = match.groups()
            stats[field] = dict(total=int(total), disabled=int(disabled), annotated=int(annotated),
                                eligible=int(eligible), percent=float(percent))
    return stats


TOP = "tb_npu_sequencer_jtag"
MARKER = "PASS sequencer JTAG"
CORNERS = {"ss125": "MAXIMUM", "tt25": "TYPICAL", "ffm40": "MINIMUM"}
CASES = ("quick", "directed_s2", "full_library", "fifo_legacy")


def validated_replay(front, case, trace_hash):
    """Bind the stimulus to a successful ASIC RTL replay at the same TCK."""
    if front.get("passed") is not True or front["vectors"][case]["trace_sha256"] != trace_hash:
        raise ValueError(f"Trace does not match the passing {case} RTL vector")
    runs = [run for run in front["runs"].values()
            if run["case"] == case and run["target"] == "asic_resident"
            and run["tck_period_ns"] == 132 and run["passed"] is True]
    expected_phases = 6 if case == "fifo_legacy" else 3
    if len(runs) != 1 or runs[0]["phases_checked"] != expected_phases:
        raise ValueError(f"Missing or ambiguous 132 ns ASIC RTL reference for {case}")
    return runs[0]


def accept_audited_pad_diagnostics(status):
    """The exported PAD tie cells need time to settle at time zero."""
    pattern = re.compile(r"ERROR :\s+0 \+\+BUS CONFLICT\+\+ : "
                         + re.escape(TOP) + r"\.dut\.i_pad_(\w+)$")
    errors = status.get("errors") or []
    pads = {"clk_i", "rst_ni", "tck_i", "tms_i", "td_i"}
    allowed = [
        line for line in errors
        if (pattern.match(line.strip()) and pattern.match(line.strip())[1] in pads)
    ]
    if (status.get("status") == "failed" and status.get("exit_code") == 0
            and status.get("marker") and errors and errors == allowed and not status.get("reason")):
        return dict(status, status="complete"), allowed
    return status, []


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--trace", type=Path, required=True)
    ap.add_argument("--case", choices=CASES, default="quick")
    ap.add_argument("--front-receipt", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("candidate", type=Path)
    ap.add_argument("--corner", choices=CORNERS, default="tt25")
    args = ap.parse_args()
    source = Path(__file__).resolve().parents[3]
    candidate = args.candidate.resolve()
    sys.path.insert(0, str(source / "hardware/asic/optimize"))
    import flow
    import postlayout

    netlist = candidate / "outputs/simulation.v"
    source_sdf = candidate / "outputs/routed.sdf.gz"
    bench = source / "hardware/soc/sim/tb/tb_npu_sequencer_jtag.sv"
    trace = args.trace.resolve()
    original_inputs = {
        "simulation_netlist": netlist,
        "exported_sdf_gzip": source_sdf,
        "testbench": bench,
        "trace": trace,
        "front_receipt": args.front_receipt.resolve(),
    }
    hashes = {label: flow.digest(path) for label, path in original_inputs.items()}
    replay = validated_replay(json.loads(args.front_receipt.read_text()), args.case, hashes["trace"])

    manifest = json.loads((candidate / "artifact_sha256.json").read_text())
    for path in (netlist, source_sdf):
        if flow.digest(path) != manifest[str(path.relative_to(candidate))]:
            raise RuntimeError(f"Physical export changed: {path.name}")

    output = args.out_dir.resolve() / args.corner
    output.parent.mkdir(parents=True, exist_ok=True)
    corner_lock = (output.parent / (args.corner + ".lock")).open("w")
    fcntl.flock(corner_lock, fcntl.LOCK_EX)
    if output.exists():
        output.rename(output.with_name(output.name + "_previous_" + str(time.time_ns())))
    output.mkdir(parents=True)
    libs = flow.libraries()
    models = [libs[key] for key in ("std_verilog", "io_verilog", "macro_verilog")]
    macro_model = models[-1].read_text(errors="replace")
    with gzip.open(source_sdf, "rt") as handle:
        prepared, rewrites = postlayout.sram_clk_q_noedge(handle.read(), macro_model)
    (output / "routed.sdf").write_text(prepared)
    del prepared
    cdc = postlayout.cdc_capture_paths(netlist.read_text())
    (output / "cdc.tfile").write_text("".join(
        f"PATH {TOP}.dut.{name}  -tcheck\n" for name in cdc))
    mtm = CORNERS[args.corner]
    (output / "sdf.cmd").write_text(
        f'SDF_FILE = "routed.sdf",\nSCOPE = {TOP}.dut,\n'
        f'LOG_FILE = "sdf_annotation.log",\nMTM_CONTROL = "{mtm}";\n')
    command = [
        "xrun", "-64bit", "-sv", "-timescale", "1ns/1ps", "-access", "+rwc", "-top", TOP,
        "-sdf_cmd_file", "sdf.cmd", "-tfile", "cdc.tfile", "+define+NTC", "+define+RECREM",
        "+neg_tchk", "-ignr_warnmax", "SDFNEP", "-ignr_warnmax", "SDFNET",
        "-ignr_warnmax", "SDFNDP", "-sdfstats", "sdf_stats.log", *models, netlist, bench,
        "+TCK_NS=132", f"+TRACE={trace}", "-l", "simulation.log",
    ]
    status, accepted_pad_conflicts = accept_audited_pad_diagnostics(
        flow.launch(command, output, MARKER, timeout=14400))
    exit_receipt = output / "tool_exit.json"
    command_hash = hashlib.sha256(json.dumps(list(map(str, command))).encode()).hexdigest()

    def read_log(name):
        path = output / name
        return path.read_text(errors="replace") if path.is_file() else ""

    simulation = read_log("simulation.log")
    annotation = read_log("sdf_annotation.log")
    console = read_log("console.log")
    ifnone = postlayout.ifnone_arcs("\n".join(path.read_text(errors="replace") for path in models))
    sram_ok = postlayout.sram_period_ok(macro_model)
    diagnostics = [postlayout.classify(log, ifnone, sram_ok)
                   for log in (annotation, simulation, console)]
    completion = re.search(r"^PASS sequencer JTAG commands=(\d+) fast_words=(\d+) ticks=(\d+) sim_ns=(\S+)\s*$",
                           simulation, re.M)
    annotation_done = re.search(r"Annotation completed with (\d+) Errors and (\d+) Warnings", simulation)
    stats = annotation_statistics(simulation)
    phases = [int(value) for value in re.findall(r"^SEQ phase=(\d+)\s", simulation, re.M)]
    paths = stats.get("path_delays", {})
    timing = stats.get("timing_checks", {})
    ifnone_count = diagnostics[0][1]["accepted_ifnone_paths"]["total"]
    # Check one log only: Xcelium repeats the same messages in console and simulation.
    negative_iopaths = len(re.findall(r"^.*\*W,SDFNDP:.*$", annotation, re.M))
    checks = dict(
        simulator_completed=status["status"] == "complete",
        command_verified=exit_receipt.is_file() and
                         json.loads(exit_receipt.read_text()).get("command_sha256") == command_hash,
        sequence_checks_completed=bool(completion and int(completion[1]) > 0
                                       and int(completion[2]) == replay["fast_stream_words"]
                                       and phases == list(range(1, replay["phases_checked"] + 1))
                                       and "TCK period 132.0 ns" in simulation),
        sram_timing_arcs=rewrites == 7 * 32,
        exact_export_inputs_unchanged=all(flow.digest(path) == hashes[label]
                                          for label, path in original_inputs.items()),
        exact_sdf_scope_and_corner=bool(re.search(r"Backannotation scope:\s*"
                                                  + re.escape(TOP)
                                                  + r"\.dut\s*$", annotation, re.M)
                                        and re.search(r"MTM control:\s*" + mtm + r"\s*$", annotation, re.M)),
        xcelium_annotation_zero_errors=bool(annotation_done and int(annotation_done[1]) == 0),
        annotated_path_delays=bool(paths and paths["disabled"] == 0
                                   and paths["total"] == paths["eligible"] >= paths["annotated"] > 0
                                   and 2 * (paths["eligible"] - paths["annotated"]) == ifnone_count),
        annotated_timing_checks=bool(timing and timing["disabled"] == 36
                                     and timing["total"] - 36 == timing["eligible"] == timing["annotated"] > 0),
        timing_diagnostics_clean=all(clean for clean, _ in diagnostics),
    )
    receipt = dict(
        passed=all(checks.values()), checks=checks, corner=args.corner, candidate=candidate.name,
        case=args.case, completed_phases=phases, expected_fast_words=replay["fast_stream_words"],
        sdfndp_clamped_negative_iopaths=negative_iopaths,
        mtm_control=mtm, tck_period_ns=132, simulator_exit_code=status.get("exit_code"), annotation_statistics=stats,
        annotation_errors=int(annotation_done[1]) if annotation_done else None,
        annotation_warnings=int(annotation_done[2]) if annotation_done else None,
        simulation_completion=completion.group(0).strip() if completion else None,
        cdc_timing_check_exemptions=list(cdc), sram_clock_q_arc_normalizations=rewrites,
        accepted_time0_input_pad_conflicts=accepted_pad_conflicts,
        annotation_diagnostics=diagnostic_counts(diagnostics[0][1]),
        simulation_diagnostics=diagnostic_counts(diagnostics[1][1]),
        input_sha256=dict(hashes, annotated_sdf=flow.digest(output / "routed.sdf")),
    )
    flow.save(output / "receipt.json", receipt)
    if not receipt["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
