"""Build a portable receipt from one completed post-fill Calibre/Innovus run."""
import gzip
import hashlib
import json
import re
import sys
from pathlib import Path


def report_views(directory):
    path, = directory.glob("*summary.gz")
    with gzip.open(path, "rt") as stream:
        lines = stream.readlines()
    views = {}
    for index, line in enumerate(lines):
        if not line.startswith("|view_"):
            continue
        columns = line.split("|")
        view = columns[1].strip()
        views[view] = dict(wns_ns=float(columns[2]),
                           tns_ns=float(lines[index + 1].split("|")[2]),
                           violating_endpoints=int(lines[index + 2].split("|")[2]))
    if not views:
        raise ValueError(f"No active timing views in {path}")
    return views


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(2**20), b""):
            result.update(block)
    return result.hexdigest()


def collect(root):
    work = root / "lab5/work"
    diagnostic = json.loads((root / "lab5_diagnostics.json").read_text())
    checks = diagnostic["checks"]
    lvs = (work / "lvs/pr_3_48pct/lvs.rep").read_text(errors="replace")
    reduced = re.findall(r"^\s*Nets:\s+(\d+)\s+(\d+)", lvs, re.M)
    if not reduced or not checks["antenna"].get("rules_executed") or not checks["drc"].get("rules_executed"):
        raise ValueError("Incomplete Calibre reports")
    drc = (root / "drc.rpt").read_text()
    antenna = (root / "antenna.rpt").read_text()
    net_count = (0 if "No DRC violations were found" in drc else
                 int(re.search(r"Total Violations\s*:\s*(\d+)", drc)[1]))
    ant_count = (0 if re.search(r"No Violations Found", antenna, re.I) else
                 int(re.search(r"Total number of process antenna violations:\s*(\d+)", antenna)[1]))
    receipt = dict(
        rtl_commit="e0d09ec023737c3d5086fcd2e2f3f324d3ff3c06",
        core_mhz=50, tck_mhz=1, formal_tapeout_signoff=False,
        course_candidate=str(root).split("eda_dual_20261206/")[-1],
        raw_die_bbox_um=diagnostic["raw_die_bbox_um"], sealed_size_um=diagnostic["actual_postdummy_size_um"],
        innovus_signal_drc=net_count, innovus_process_antenna=ant_count,
        calibre_blocking_drc=checks["drc"]["blocking"], calibre_drc_rules=checks["drc"]["rules_executed"],
        calibre_antenna=checks["antenna"], calibre_wirebond=checks["wirebond"],
        calibre_lvs={**checks["lvs"]["pr_3_48pct"],
                     "reduced_layout_nets":int(reduced[-1][0]), "reduced_source_nets":int(reduced[-1][1]),
                     "sram_blackboxed":checks["lvs"]["sram_blackboxed"]},
        zero_tolerance_lvs=checks["lvs"]["pr_0pct"]["status"],
        zero_tolerance_lvs_errors=checks["lvs"]["pr_0pct"]["errors"],
        setup=report_views(root / "timing_setup"), hold=report_views(root / "timing_hold"),
        sealed_gds_sha256=digest(work / "postDummy.gds"), sealed_gds_bytes=(work / "postDummy.gds").stat().st_size)
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    collect(Path(sys.argv[1]).resolve())
