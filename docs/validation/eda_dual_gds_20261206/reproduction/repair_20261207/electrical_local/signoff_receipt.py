"""Collect reported simulation counts and reduced LVS counts for one finished export."""
import argparse
import importlib.util
import json
import re
from pathlib import Path


def collect(candidate, simulation_tools):
    spec = importlib.util.spec_from_file_location("sdf_report", simulation_tools)
    parser = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parser)
    gates = {}
    for mode in ("ss125_max", "ffm40_min"):
        folder = candidate / ("sdf_" + mode)
        sim = (folder / "simulation.log").read_text(errors="replace")
        counts = re.search(r"^PNR_OPT_JTAG_PASS commands=(\d+) bursts=(\d+)\s*$", sim, re.M)
        errors = re.search(r"Annotation completed with (\d+) Errors and (\d+) Warnings", sim)
        result = json.loads((folder / "result.json").read_text())
        stats = parser.annotation_statistics(sim)
        if not (counts and errors and result["passed"] and len(stats) == 2):
            raise ValueError("Incomplete SDF evidence for " + mode)
        gates[mode] = {"jtag_commands": int(counts[1]), "burst_scans": int(counts[2]),
                       "annotation_errors": int(errors[1]), "annotation_warnings": int(errors[2]),
                       "statistics": stats, "checkpoints": result["completed_checkpoints"],
                       "warnings_classified": parser.diagnostic_counts(result["diagnostics"]),
                       "negative_iopaths_clamped": result["sdfndp_clamped_negative_iopaths"]}
    report = (candidate / "lab5/work/lvs/pr_3_48pct/lvs.rep").read_text(errors="replace")
    net_counts = re.findall(r"^\s*Nets:\s+(\d+)\s+(\d+)", report, re.M)
    port_counts = re.findall(r"^\s*Ports:\s+(\d+)\s+(\d+)", report, re.M)
    return {"candidate": candidate.name, "gates": gates,
            "reduced_nets": dict(zip(("layout", "source"), map(int, net_counts[-1]))),
            "reduced_ports": dict(zip(("layout", "source"), map(int, port_counts[-1])))}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("candidate", type=Path)
    cli.add_argument("run_combined_tt25", type=Path)
    args = cli.parse_args()
    print(json.dumps(collect(args.candidate, args.run_combined_tt25), indent=2))
