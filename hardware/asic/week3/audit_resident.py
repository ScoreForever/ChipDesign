#!/usr/bin/env python3
"""Audit a seven-SRAM Innovus export. A report is produced even outside the course die limit."""
import argparse
from collections import Counter
import csv
import gzip
import json
import math
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "optimize"))
import flow  # noqa: E402


def table(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t" if path.suffix == ".tsv" else ","))


def native_summary(path, views):
    """Read expanded-view 'all' columns, including the simultaneous worst case."""
    with gzip.open(path, "rt") as stream:
        text = stream.read()
    result = {}
    for block in re.split(r"(?m)^\+-[-+]+$", text):
        rows = [line.split("|") for line in block.splitlines() if line.startswith("|")]
        if not rows or len(rows) != 4:
            continue
        name = rows[0][1].strip()
        if name == "WNS (ns):":
            name = "all"
        if name.startswith("view_") or name == "all":
            result[name] = dict(wns_ns=float(rows[0][2]), tns_ns=float(rows[1][2]),
                                violations=int(rows[2][2]), paths=int(rows[3][2]))
    if result.keys() != views | {"all"}:
        raise ValueError(f"Unexpected views in {path.name}: {list(result)}")
    drv = {name: dict(nets=int(n), terms=int(t), worst_slack=float(s)) for name, n, t, s in
           re.findall(r"\|\s*(max_cap|max_tran|max_fanout)\s*\|\s*(\d+) \((\d+)\)\s*\|\s*([-\d.]+)", text)}
    # Innovus 21.16 writes DRVs only in the setup summary.
    if (drv or "Hold mode" not in text) and set(drv) != {"max_tran", "max_cap", "max_fanout"}:
        raise ValueError(f"Missing electrical checks in {path.name}")
    return dict(views=result, electrical=drv)


def electrical(text):
    parts = re.split(r"(?m)^Check type\s*:\s*(\w+)\s*$", text)
    limits = {}
    for name, block in zip(parts[1::2], parts[2::2]):
        if name not in {"max_transition", "max_capacitance", "max_fanout"}:
            continue
        rows = []
        for line in block.splitlines():
            cells = [value.strip() for value in line.strip().strip("|").split("|")]
            if len(cells) >= 5 and cells[0] != "Pin Name":
                rows.append((float(cells[3]), cells[0], cells[4]))
        if not rows and not re.search(r"no (violations|violating checks)", block, re.I):
            raise ValueError(f"Unrecognized electrical limit table for {name}")
        bad = sorted(row for row in rows if row[0] < 0)
        limits[name] = dict(negative_rows=len(bad), worst_slack=bad[0][0] if bad else None,
                            worst_pin=bad[0][1] if bad else None, by_view=dict(Counter(r[2] for r in bad)))
    if len(limits) != 3:
        raise ValueError("Incomplete constraints report")
    return limits


def passes(row, wns, tns, count):
    slack = float(row[wns])
    return math.isfinite(slack) and slack >= 0 and float(row[tns]) == 0 and int(row[count]) == 0


def audit(d):
    def read(name):
        return (d / name).read_text(errors="replace")

    log = read("console.log")
    if not re.search(r"(?m)^STAGE_TAPEOUT_1980_COMPLETE\s*$", log):
        raise ValueError("Missing Innovus completion marker")
    manifest = json.loads(read("artifact_sha256.json"))
    expected = ("simulation.v", "physical.v", "routed.def", "chip.gds.gz", "chip.lef",
                "routed.sdf.gz", "routed.spef.gz", "mapped.sdc")
    for name in expected:
        path = "outputs/" + name
        if flow.digest(d / path) != manifest[path]:
            raise ValueError(f"Changed physical export {name}")
    metrics = json.loads(read("metrics.json"))
    layout = read("outputs/routed.def")
    dbu = int(re.search(r"UNITS DISTANCE MICRONS (\d+)", layout)[1])
    die = re.search(r"DIEAREA\s+\( 0 0 \) \( (\d+) (\d+) \)", layout)
    metrics["active_die_um"] = [int(v) / dbu for v in die.groups()]
    metrics["routed_regular_wire_length_um"] = flow.def_wire_length(d / "outputs/routed.def")
    metrics["active_plus_macro_core_pct"] = ((metrics["active_standard_area_um2"] + metrics["macro_area_um2"])
                                             / (1e4 * metrics["core_area_mm2"]))
    physical = flow.validate_reports(d)
    pins = [line.split("\t") for line in read("macro_pins.tsv").splitlines()]
    physical["macro_pins"] = (metrics["macro_count"] == len(pins) == len({p[0] for p in pins}) == 7
                              and all(len(p) == 6 and flow.PIN_SIDE[p[1]] == p[2] and int(p[3]) == 64
                                      for p in pins))
    setup = {"view_ss125_rcp15", "view_ss125", "view_tt25"}
    hold = {"view_ffm40_rcm20", "view_ffm40", "view_ff0", "view_tt25", "view_ss125"}
    native = dict(setup=native_summary(d / "timing_setup/my_soc_top_postRoute.summary.gz", setup),
                  hold=native_summary(d / "timing_hold/my_soc_top_postRoute_hold.summary.gz", hold))
    physical["expanded_timing"] = all(passes(r, "wns_ns", "tns_ns", "violations") and r["paths"] > 0
                                      for summary in native.values() for r in summary["views"].values())
    limits = electrical(read("constraints.rpt"))
    physical["drv"] = (all(not r["negative_rows"] for r in limits.values())
                       and all(not r["nets"] for s in native.values() for r in s["electrical"].values()))
    corners = ("ss125", "tt25", "ff0", "ffm40")
    views = table(d / "mmmc_corners.csv")
    rc = table(d / "rc_sensitivity.tsv")
    physical["nominal_timing"] = (len(views) == 8 and {(r["corner"], r["mode"]) for r in views}
                                  == {(c, m) for c in corners for m in ("setup", "hold")}
                                  and all(passes(r, "wns", "tns", "violating_endpoints") for r in views))
    physical["rc_sensitivity"] = (len(rc) == 6 and {(r["mode"], float(r["rc_scale"])) for r in rc}
                                  == ({("setup", s) for s in (1, 1.15, 1.20)} | {("hold", s) for s in (1, .85, .80)})
                                  and all(passes(r, "wns_ns", "tns_ns", "violating_endpoints") for r in rc))
    srams = table(d / "sram_interface_timing.csv")
    fields = ("setup_to", "hold_to", "setup_from", "hold_from")
    physical["sram_4corners"] = (len(srams) == 28 and {(r["corner"], r["instance"]) for r in srams}
                                 == {(c, p[0]) for c in corners for p in pins}
                                 and all(0 <= float(r[k]) < math.inf for r in srams for k in fields))
    cdc = table(d / "cdc_4corners.tsv")
    groups = {}
    for corner in corners:
        for kind, mode, number in (("request", "late", 72), ("response", "late", 37),
                                   ("req_sync", "late", 1), ("req_sync", "early", 1),
                                   ("ack_sync", "late", 1), ("ack_sync", "early", 1)):
            rows = [r for r in cdc if (r["corner"], r["kind"], r["mode"]) == (corner, kind, mode)]
            if len(rows) != number or len({(r["from"], r["to"]) for r in rows}) != number:
                raise ValueError(f"Incomplete CDC group {corner} {kind} {mode}")
            groups[f"{corner}/{kind}/{mode}"] = dict(count=number, min_slack_ns=min(float(r["slack_ns"]) for r in rows))
    physical["cdc_4corners"] = len(cdc) == 452 and all(0 <= float(r["slack_ns"]) < math.inf for r in cdc)
    errors = Counter(re.findall(r"(?m)^\*\*ERROR:\s*\(([^)]+)\)", log))
    physical["no_unclassified_errors"] = (not set(errors).difference({"IMPSP-9099"})
                                           and sum(errors.values()) == len(re.findall(r"(?m)^\*\*(?:ERROR|FATAL)", log)))
    power = read("power.rpt")
    if "Power Units = 1mW" not in power or not re.search(r"Power View\s*:\s*view_tt25", power):
        raise ValueError("Expected TT25 power in mW")
    mw = {tag.lower() or "total": float(re.search(r"(?m)^Total " + (tag + " " if tag else "")
                                                  + r"Power:\s*(\S+)", power)[1])
          for tag in ("Internal", "Switching", "Leakage", "")}
    fits = all(0 < dim <= 1950 for dim in metrics["active_die_um"])
    return dict(innovus_checks_passed=all(physical.values()), fits_course_die=fits,
                checks=physical, error_counts=errors, metrics=metrics, tt25_vectorless_mw=mw,
                expanded=native, electrical_limits=limits, nominal=views, rc_sensitivity=rc,
                sram_interfaces=srams, cdc=groups, export_sha256=manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    result = audit(args.candidate)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in ("innovus_checks_passed", "fits_course_die", "checks")}, indent=2))
    sys.exit(0 if result["innovus_checks_passed"] and result["fits_course_die"] else 1)
