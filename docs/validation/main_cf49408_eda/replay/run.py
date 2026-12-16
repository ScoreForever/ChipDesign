"""Replay a generated cf49408 trace on RTL, a mapped netlist or an SDF export."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys

MTM = {"ss125": "MAXIMUM", "tt25": "TYPICAL", "ffm40": "MINIMUM"}
PASS = "PNR_OPT_JTAG_PASS"


def bench(template, tck):
    # tb_fullchip is already a self-checking, pin-only black box. Keep its
    # 50 MHz core and change just the quarter, half and quarter TCK delays.
    tick = "#250;tck=0;#500;q=tdo;tck=1;#250;"
    if template.count(tick) != 1 or tck % 4:
        raise ValueError("Unexpected testbench clock")
    return template.replace(tick, f"#{tck//4};tck=0;#{tck//2};q=tdo;tck=1;#{tck//4};")


def cover(simulation, label):
    result = re.search(r"No\. of " + label + r"\s*=\s*(\d+)\s+No\. of Disabled " +
                       label + r"\s*=\s*(\d+)\s+Annotated\s*=\s*([\d.]+)%\s*\((\d+)/(\d+)\)",
                       simulation)
    if not result:
        return {}
    total, disabled, percent, annotated, eligible = result.groups()
    return dict(total=int(total), disabled=int(disabled), percent=float(percent),
                annotated=int(annotated), eligible=int(eligible))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--source", type=Path, default=Path.cwd())
    parser.add_argument("--tck-ns", type=int, choices=[132, 1000], default=1000)
    stage = parser.add_mutually_exclusive_group()
    stage.add_argument("--mapped", type=Path)
    stage.add_argument("--candidate", type=Path)
    parser.add_argument("--corner", choices=MTM)
    args = parser.parse_args()
    if bool(args.candidate) != bool(args.corner):
        parser.error("Supply --candidate and --corner together for SDF")
    root, out, trace = args.source.resolve(), args.out.resolve(), args.trace.resolve()
    opt = root / "hardware/asic/optimize"
    sys.path.insert(0, str(opt))
    import flow
    import postlayout

    mode = "sdf" if args.candidate else "mapped" if args.mapped else "rtl"
    info = json.loads(trace.with_suffix(".json").read_text())
    if flow.digest(trace) != info["sha256"]:
        raise ValueError("Trace does not match its generator receipt")
    out.mkdir(parents=True, exist_ok=False)
    tb = out / "tb_fullchip.sv"
    tb.write_text(bench((opt / tb.name).read_text(), args.tck_ns))
    models = flow.libraries()
    inputs = {"trace": trace, "testbench": tb, "trace_summary": trace.with_suffix(".json")}
    command = ["xrun", "-64bit", "-sv", "-timescale", "1ns/1ps", "-access", "+rwc", "-top", "tb_fullchip"]
    files = [models["macro_verilog"]]
    if mode == "rtl":
        defines = ["NPU_USE_RA1SHD_MODEL", "NPU_USE_RA1SHD_ACTIVATION", "NPU_ENABLE_WAVE_TRACE=0",
                   "NPU_ENABLE_OP_TRACE=0", "NPU_ARRAY_COLS=8"]
        if info["act_decode"]:
            defines.append("NPU_ENABLE_ACT_DECODE")
        command.extend("+define+" + define for define in defines)
        filelist = root / "hardware/soc/sim/filelists/chipdesign_nocpu.f"
        inputs.update({name: root / name for name in filelist.read_text().splitlines()
                       if name.strip() and not name.startswith("+")})
        files.extend(path for name, path in inputs.items() if name.startswith("hardware/"))
    else:
        files.extend([models["std_verilog"], models["io_verilog"]])
        net = args.mapped.resolve() if args.mapped else args.candidate.resolve() / "outputs/simulation.v"
        inputs["netlist"] = net
        files.append(net)
    if mode != "sdf":
        command.extend(["-notimingchecks", "+SDF=none"])
    else:
        candidate = args.candidate.resolve()
        source = candidate / "outputs/routed.sdf.gz"
        manifest = json.loads((candidate / "artifact_sha256.json").read_text())
        for path in (net, source):
            if flow.digest(path) != manifest[str(path.relative_to(candidate))]:
                raise ValueError("Export checksum mismatch: " + str(path))
        inputs["routed_sdf_gz"] = source
        macro = models["macro_verilog"].read_text(errors="replace")
        with gzip.open(source, "rt") as src:
            rewritten, count = postlayout.sram_clk_q_noedge(src.read(), macro)
        inputs["annotated_sdf"] = out / "routed.sdf"
        inputs["annotated_sdf"].write_text(rewritten)
        del rewritten
        cdc = postlayout.cdc_capture_paths(net.read_text())
        (out / "cdc.tfile").write_text("".join(f"PATH tb_fullchip.dut.{name}  -tcheck\n" for name in cdc))
        mtm = MTM[args.corner]
        (out / "sdf.cmd").write_text(
            'SDF_FILE = "routed.sdf",\nSCOPE = tb_fullchip.dut,\n'
            f'LOG_FILE = "sdf_annotation.log",\nMTM_CONTROL = "{mtm}";\n')
        command.extend(["-sdf_cmd_file", "sdf.cmd", "-tfile", "cdc.tfile",
                        "+define+NTC", "+define+RECREM", "+neg_tchk", "-ignr_warnmax", "SDFNEP",
                        "-ignr_warnmax", "SDFNET", "-ignr_warnmax", "SDFNDP",
                        "-sdfstats", "sdf_stats.log", "+SDF=routed.sdf"])
    command.extend([*files, tb, f"+TRACE={trace}", "-l", "simulation.log"])
    hashes = {name: flow.digest(path) for name, path in inputs.items()}
    state, pads = postlayout.accept_time0_pad_conflicts(flow.launch(command, out, PASS))

    def read_log(name):
        path = out / name
        return path.read_text(errors="replace") if path.is_file() else ""

    log = read_log("simulation.log")
    total = info["total"]
    marker = f"{PASS} commands={total['commands']} bursts={total['bursts']}"
    command_hash = hashlib.sha256(json.dumps(list(map(str, command))).encode()).hexdigest()
    tool = json.loads(read_log("tool_exit.json") or "{}")
    checks = dict(simulator_completed=state["status"] == "complete",
                  command_verified=tool.get("command_sha256") == command_hash,
                  commands_and_bursts=marker in log.splitlines(),
                  no_fatal=not re.search(r"(?im)^(?:FATAL:|.*\*[EF],)", log),
                  inputs_unchanged=all(flow.digest(path) == hashes[name] for name, path in inputs.items()))
    time = re.search(r"Simulation complete via .*? at time (\d+) NS", log)
    report = dict(mode=mode, corner=args.corner, tck_ns=args.tck_ns, core_ns=20,
                  timing_checks_enabled=mode == "sdf", accepted_time0_input_pad_conflicts=pads,
                  exit_code=tool.get("exit_code"), input_sha256=hashes, stimulus=info,
                  sim_ns=int(time[1]) if time else None, checks=checks)
    if mode == "sdf":
        annotation = read_log("sdf_annotation.log")
        arcs = postlayout.ifnone_arcs("\n".join(path.read_text(errors="replace") for path in files[:-1]))
        sram_ok = postlayout.sram_period_ok(macro)
        diagnostics = [postlayout.classify(text, arcs, sram_ok)
                       for text in (annotation, log, read_log("console.log"))]
        accepted = diagnostics[0][1]["accepted_ifnone_paths"]["total"]
        period = diagnostics[0][1]["accepted_sram_negedge_period"]
        stats = re.search(r"Annotation completed with (\d+) Errors and (\d+) Warnings", log)
        paths, timing = cover(log, "Pathdelays"), cover(log, "Tchecks")
        checks.update(
            sram_arcs=count == 64,
            scope_corner=bool(re.search(r"Backannotation scope:\s*tb_fullchip\.dut\s*$", annotation, re.M)
                              and re.search(r"MTM control:\s*" + mtm + r"\s*$", annotation, re.M)),
            annotation_zero_errors=bool(stats and int(stats[1]) == 0),
            path_delays=bool(paths and paths["disabled"] == 0 and paths["total"] == paths["eligible"]
                             and paths["annotated"] > 0 and 2*(paths["eligible"] - paths["annotated"]) == accepted),
            timing_checks=bool(timing and timing["disabled"] == 36
                               and timing["total"] - 36 == timing["eligible"] == timing["annotated"] > 0),
            timing_diagnostics=all(ok for ok, _ in diagnostics))
        report.update(mtm=mtm, cdc_exemptions=cdc, sram_clock_q_arc_normalizations=count,
                      annotation_statistics=dict(path_delays=paths, timing_checks=timing),
                      annotation_errors=int(stats[1]) if stats else None,
                      annotation_warnings=int(stats[2]) if stats else None,
                      ifnone_warnings=accepted, negedge_period_warnings=period,
                      clamped_negative_delays=annotation.count("*W,SDFNDP:"))
    report["passed"] = all(checks.values())
    flow.save(out / "receipt.json", report)
    print(mode, report["passed"], checks)
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
