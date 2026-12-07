#!/usr/bin/env python3
"""Collect approved scalar evidence from two EDA runs without copying design files."""

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re


VARIANTS = {
    "e0d09ec": ("ABI 6.1 最新版", "e0d09ec023737c3d5086fcd2e2f3f324d3ff3c06"),
    "23e8438": ("ABI 6.0 保守版", "23e84387a813108edb1eff91e7fb1f01b0bb21f2"),
}
ROUTES = {"first_export": "首轮交付候选", "cts_reflow": "CTS 重布线候选"}
STAGES = (
    "trace_smoke", "synthesis", "pnr", "physical_review", "lab5", "tt_sdf", "dual_sdf",
    "sta_lec", "power", "package", "lab5_images",
)
CORNERS = ("ss125", "tt25", "ff0", "ffm40")
CHECKS = (
    "placement", "drc", "pg_drc", "connectivity", "pg_connectivity", "antenna",
    "drv", "ports", "pad_geometry", "cdc", "macro_pins",
)
WORKLOADS = ("cnn_f1", "cnn_f0", "ecg", "har", "mnist_l")
RTL_SUITES = (
    "behavioral", "macro", "early_exit", "w2_module", "unit_flow", "unit_software",
    "unit_host", "unit_tooling", "unit_golden", "resident", "resident_macro", "rice",
    "rice_programs", "fast_pin",
)
AREA_GROUPS = {
    "Clock-tree instances", "MAC array", "SRAM control and caches", "JTAG and CDC",
    "Rice decompressor", "Program core", "Command and control",
    "Unattributed logic and implementation additions", "TOTAL",
}
SCOPES = {
    "top": "my_soc_top", "process_nm": 180, "core_mhz": 50, "jtag_mhz": 1,
    "active_die_max_um": 1950, "sealed_die_target_um": 1980,
}


def load(path):
    if not path.is_file():
        return {}
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError("Expected JSON object in " + str(path))
    return value


def rows(path, delimiter=","):
    if not path.is_file():
        return []
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream, delimiter=delimiter))


def number(value):
    if value in (None, "", "NA") or isinstance(value, bool):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def numbers(data, keys):
    return {key: number(data.get(key)) for key in keys.split() if key in data}


def tri(value):
    return value if isinstance(value, bool) else None


def stage_status(path):
    if not path.is_file():
        return {"state": "missing"}
    pattern = r"^(started|finished)=(\d{4}-\d\d-\d\dT[0-9:+-]+)$"
    body = path.read_text()
    receipt = dict(re.findall(pattern, body, re.M))
    exit_codes = re.findall(r"^exit=(\d+)$", body, re.M)
    if not exit_codes:
        return {"state": "started", **receipt}
    exit_code = int(exit_codes[-1])
    return {"state": "pass" if exit_code == 0 else "fail", "exit": exit_code, **receipt}


def slack_rows(path, mode):
    result = []
    for row in rows(path, "\t" if mode == "rc" else ","):
        if mode == "rc":
            view = row["view"]
            if not re.fullmatch(r"view_(ss125|ffm40)(_rc[mp](15|20))?", view):
                raise ValueError("Unknown RC view")
            entry = {"view": view, **numbers(row, "rc_scale wns_ns tns_ns violating_endpoints")}
        else:
            entry = numbers(row, "wns tns violating_endpoints")
            entry["wns_ns"] = entry.pop("wns")
            entry["tns_ns"] = entry.pop("tns")
        if row["corner"] not in CORNERS or row["mode"] not in ("setup", "hold"):
            raise ValueError("Unknown timing corner/mode")
        result.append(dict(entry, corner=row["corner"], mode=row["mode"]))
    return result


def timing_closed(data, expected, key):
    if not data:
        return None
    return len(data) == len(expected) and {key(row) for row in data} == expected and all(
        row.get("wns_ns") is not None and row["wns_ns"] >= 0
        and row.get("tns_ns") == 0 and row.get("violating_endpoints") == 0 for row in data
    )


def corners_min(path, expected_per_corner, fields, delimiter):
    summary = {}
    for corner in CORNERS:
        group = [row for row in rows(path, delimiter) if row["corner"] == corner]
        if not group:
            continue
        values = [number(row.get(key)) for row in group for key in fields]
        known = [value for value in values if value is not None]
        summary[corner] = {
            "rows": len(group), "missing_values": len(values) - len(known),
            "min_slack_ns": min(known, default=None),
            "passed": len(group) == expected_per_corner and len(known) == len(values)
                      and min(known) >= 0,
        }
    return summary


def synth_wns(path):
    if path.is_file():
        match = re.search(r"(?mi)^Path 1: (MET|VIOLATED) \((-?\d+(?:\.\d+)?) (ps|ns)\) Setup Check",
                          path.read_text(errors="replace"))
        if match:
            scale = 0.001 if match[3].lower() == "ps" else 1
            slack = number(match[2]) * scale
            return -abs(slack) if match[1].upper() == "VIOLATED" else slack
    return None


def sdf_result(data):
    return dict(
        **numbers(data, "jtag_commands sram_clk_q_iopaths_unqualified accepted_time0_input_pad_conflicts sdfndp_clamped_negative_iopaths"),
        passed=tri(data.get("passed")), timing_diagnostics_detected=tri(data.get("timing_diagnostics")),
    )


def read_lab5(data):
    if not data:
        return {}
    checks = data["checks"]
    exact = checks["lvs"]["pr_0pct"]
    tol = checks["lvs"]["pr_3_48pct"]
    return {
        "active_um": [round(data["raw_die_bbox_um"][i + 2] - data["raw_die_bbox_um"][i], 6) for i in (0, 1)],
        "sealed_um": [number(v) for v in data["actual_postdummy_size_um"]],
        "drc_passed": tri(checks["drc"].get("passed")),
        "drc_blocking_rules": len(checks["drc"]["blocking"]) if "passed" in checks["drc"] else None,
        "drc_raw_hier": number(checks["drc"].get("raw_total_hier")),
        "antenna_hier": number(checks["antenna"].get("total_hier")),
        "antenna_expanded": number(checks["antenna"].get("total_expanded")),
        "wirebond_hier": number(checks["wirebond"].get("total_hier")),
        "wirebond_expanded": number(checks["wirebond"].get("total_expanded")),
        "erc_hier": number(checks["erc"].get("total_hier")),
        "erc_expanded": number(checks["erc"].get("total_expanded")),
        "lvs_exact_correct": exact["status"] == "CORRECT" if exact.get("status") in ("CORRECT", "INCORRECT") else None,
        "lvs_tolerance_correct": tol["status"] == "CORRECT" if tol.get("status") in ("CORRECT", "INCORRECT") else None,
        "lvs_property_errors_exact": number(exact.get("property_error_count")),
        "lvs_connectivity_error": any("connectivity" in error.lower() for error in tol.get("errors", [])) if "errors" in tol else None,
        "lvs_instance_count_mismatch": any("numbers of instances" in error.lower() for error in tol.get("errors", [])) if "errors" in tol else None,
        "lvs_net_count_mismatch": any("numbers of nets" in error.lower() for error in tol.get("errors", [])) if "errors" in tol else None,
        "lvs_tolerance_pct": number(tol.get("r_pr_tolerance_pct")),
        "lvs_sram_blackboxed": tri(checks["lvs"].get("sram_blackboxed")),
        "formal_tapeout_signoff": tri(data.get("formal_tapeout_signoff")),
    }


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def gds_receipt(root, lab5):
    verified = root / "lab5/delivery/postDummy.gds"
    preliminary = root / "lab5/work/postDummy.gds"
    path = verified if verified.is_file() else preliminary
    if not path.is_file():
        return {"status": "missing"}
    sha256 = digest(path)
    checksum = verified.parent / "final_inputs.sha256"
    listed = path == verified and checksum.is_file() and bool(re.search(rf"(?m)^{sha256}\s+\*?postDummy\.gds$", checksum.read_text()))
    package = root / "delivery/postDummy.gds"
    checks_passed = bool(lab5) and all((
        lab5["drc_passed"], lab5["drc_blocking_rules"] == 0,
        lab5["antenna_hier"] == lab5["antenna_expanded"] == 0,
        lab5["wirebond_hier"] == lab5["wirebond_expanded"] == 0,
        lab5["lvs_tolerance_correct"], lab5["lvs_sram_blackboxed"] is False,
        max(lab5["active_um"]) <= SCOPES["active_die_max_um"],
        lab5["sealed_um"] == [SCOPES["sealed_die_target_um"]] * 2,
    ))
    return {
        "status": "lab5_checked" if listed and checks_passed else "unvalidated",
        "name": path.name, "bytes": path.stat().st_size, "sha256": sha256,
        "matched_final_inputs_sha256": listed, "package_matches": digest(package) == sha256 if package.is_file() else None,
    }


def package_receipt(root):
    manifest = load(root / "delivery/delivery_manifest.json")
    if not manifest:
        return {}
    accepted = {"design_and_reports.tar.gz", "final_inputs.sha256", "postDummy.gds", "my_soc_top.cdl"}
    return {
        "files": [
            {"name": item["filename"], "bytes": int(item["bytes"]), "sha256": item["sha256"]}
            for item in manifest.get("files", [])
            if item.get("filename") in accepted and re.fullmatch(r"[0-9a-f]{64}", item.get("sha256", ""))
        ],
        "verification": {key: tri(manifest.get("verification", {}).get(key)) for key in ("gzip", "sha256sums", "final_inputs")},
    }


def rtl_results(root, revision):
    data = load(root.parent / "rtl_preflight/public/preflight.json")
    tests = data.get("revisions", {}).get(revision, {})
    return {
        name: {"status": tests[name].get("status"), "exit": number(tests[name].get("exit_code")),
               "pass_markers": len(tests[name].get("pass_markers", []))}
        for name in RTL_SUITES if name in tests and tests[name].get("status") in ("running", "pass", "fail")
    }


def report_count(path, clean, count):
    if not path.is_file():
        return None
    body = path.read_text(errors="replace")
    match = re.findall(count, body, re.I | re.M)
    if match:
        return int(match[-1])
    return 0 if re.search(clean, body, re.I | re.M) else None


def route_checks(pnr):
    counts = {
        name: report_count(pnr / f"{name}.rpt", r"^No DRC violations were found", r"^\s*Total Violations\s*:\s*(\d+)")
        for name in ("drc", "pg_drc")
    }
    counts["antenna"] = report_count(pnr / "antenna.rpt", r"^No Violations Found", r"^\s*Total (?:number of process antenna )?Violations\s*[:=]\s*(\d+)")
    return counts


def collect(root, revision, source_root=None, route="first_export"):
    label, commit = VARIANTS[revision]
    source_root = source_root or root
    pnr = root / "pnr"
    if route == "cts_reflow" and not pnr.is_dir():
        pnr = source_root / "candidates/1980_cts_reflow"
    synth = load(source_root / "synthesis/area.json")
    area = load(source_root / "analysis/synthesis_area_breakdown.json")
    audit = load(root / "physical_audit.json")
    physical = audit.get("metrics", load(pnr / "metrics.json"))
    physical_checks = audit.get("checks", {})
    area_rows = rows(root / "analysis/placed_area/area_by_semantic_group.csv")
    geom = {row["region"]: numbers(row, "width_um height_um area_mm2") for row in rows(root / "innovus_audit/geometry.csv") if row["region"] in ("core", "die")}
    independent = load(pnr / "signoff/summary.json").get("results", {})
    lab5 = read_lab5(load(root / "lab5/summary/lab5_summary.json") or load(root / "lab5_diagnostics.json"))
    mc = slack_rows(pnr / "mmmc_corners.csv", "mmmc")
    rc = slack_rows(pnr / "rc_sensitivity.tsv", "rc")
    stages = {name: stage_status(root / "stages" / (name + ".status")) for name in STAGES}
    for stage in ("trace_smoke", "synthesis"):
        if stages[stage]["state"] == "missing":
            stages[stage] = stage_status(source_root / "stages" / (stage + ".status"))
    if route == "cts_reflow" and stages["pnr"]["state"] == "missing" and (pnr / "console.log").is_file():
        progress = (pnr / "console.log").read_text(errors="replace")
        if re.search(r"Signal DRC remains|Process antenna violations remain|Missing STAGE_TAPEOUT", progress):
            stages["pnr"] = {"state": "fail"}
        else:
            stages["pnr"] = {"state": "started"}
    corners = load(pnr / "dual_sdf_summary.json").get("corners", {})
    power = load(root / "power/power_summary.json")
    exports = load(pnr / "artifact_sha256.json")
    setup = independent.get("sta", {})
    cdc = corners_min(pnr / "cdc_4corners.tsv", 113, ("slack_ns",), "\t")
    sram = corners_min(pnr / "sram_interface_timing.csv", 2, ("setup_to", "hold_to", "setup_from", "hold_from"), ",")
    candidate_dir = pnr.resolve().name if pnr.is_dir() else None
    design = {
        "name": label, "source_commit": commit, "stages": stages, "rtl_preflight": rtl_results(source_root, revision),
        "route": route, "candidate_dir": candidate_dir if re.fullmatch(r"1980(?:_[a-z0-9_]+)?", candidate_dir or "") else None,
        "synthesis": {**numbers(synth, "total_area_um2 standard_cell_area_um2 macro_area_um2 macro_count"),
                      **numbers(area, "flop_area_um2 comb_area_um2"),
                      "setup_wns_ns": synth_wns(source_root / "synthesis/timing.rpt")},
        "placed": {**numbers(physical, "die_area_mm2 core_area_mm2 active_standard_instances active_standard_area_um2 macro_count macro_area_um2 cts_and_repair_area_change_um2 routed_regular_wire_length_um utilization_active_and_macros_over_core_percent"), "geometry": geom},
        "placed_area_groups": [dict(group=row["group"], **numbers(row, "count area_um2 percent_parent seq_count seq_area_um2")) for row in area_rows if row["group"] in AREA_GROUPS],
        "physical_audit_passed": tri(audit.get("passed")),
        "physical_checks": {name: tri(physical_checks.get(name)) for name in CHECKS},
        "physical_violation_counts": route_checks(pnr),
        "handoff_hashes_validated": tri(physical_checks.get("final_export_hashes")),
        "mmmc": mc, "mmmc_closed": timing_closed(mc, {(c, m) for c in CORNERS for m in ("setup", "hold")}, lambda row: (row["corner"], row["mode"])),
        "rc": rc, "rc_closed": timing_closed(rc, {"view_ss125", "view_ss125_rcp15", "view_ss125_rcp20", "view_ffm40", "view_ffm40_rcm15", "view_ffm40_rcm20"}, lambda row: row["view"]),
        "cdc": cdc, "sram": sram,
        "prime_time": {**numbers(setup, "setup_wns_ns hold_wns_ns"), "passed": tri(setup.get("passed")), "unannotated": tri(setup.get("unannotated"))},
        "formality": {key: tri(independent.get("lec", {}).get(key)) for key in ("passed", "verified", "succeeded")},
        "tt_sdf": sdf_result(load(pnr / "sdf/result.json") or load(root / "power/tt_sdf_receipt.json")),
        "dual_sdf": {name: {**sdf_result(corners.get(name) or load(pnr / f"sdf_{name}/result.json")), "corner_export_present": (pnr / "lab4_exports" / ("my_soc_top_" + name + ".sdf.gz")).is_file()} for name in ("ss125_max", "ffm40_min")},
        "lab5": lab5, "gds": gds_receipt(root, lab5), "delivery_package": package_receipt(root),
        "power": {"workloads": [dict(name=row["name"], **numbers(row, "npu_cycles dt_ns activity_percent total_mw macro_mw energy_uJ")) for row in power.get("workloads", []) if row["name"] in WORKLOADS], "fusion_energy_savings_percent": number(power.get("cnn_energy_savings_percent"))},
        "handoff_sha256": {key: value for key, value in exports.items() if key in (
            "outputs/physical.v", "outputs/simulation.v", "outputs/mapped.sdc", "outputs/routed.spef.gz",
            "outputs/routed.sdf.gz", "outputs/routed.def", "outputs/chip.lef", "outputs/chip.gds.gz",
        ) and re.fullmatch(r"[0-9a-f]{64}", value)},
    }
    design["qualification"] = qualify(design)
    return design


def qualify(design):
    """Require fresh same-route receipts before selecting a delivery artifact."""
    lab5 = design["lab5"]
    gds = design["gds"]
    sealed_pass = True if gds["status"] == "lab5_checked" else None
    if design["stages"]["lab5"]["state"] == "fail" or lab5.get("lvs_tolerance_correct") is False or lab5.get("drc_passed") is False:
        sealed_pass = False
    properties = design["physical_violation_counts"]
    bad_physical = any(count is not None and count > 0 for count in properties.values())
    physical = False if bad_physical else design["physical_audit_passed"]
    package = design["delivery_package"].get("verification", {})
    package_verified = None
    if package and gds.get("package_matches") is not None:
        package_verified = gds["package_matches"] and all(package.get(key) is True for key in ("gzip", "sha256sums", "final_inputs"))
    workloads = design["power"]["workloads"]
    vcd_power = ({row["name"] for row in workloads} == set(WORKLOADS)
                 and all(row.get("activity_percent") == 100 and row.get("total_mw") is not None for row in workloads)) if workloads else None
    gates = {
        "pnr_completed": {"pass": True, "fail": False}.get(design["stages"]["pnr"]["state"]),
        "physical_audit": physical, "export_sha256": design["handoff_hashes_validated"],
        "mmmc_4_corners": design["mmmc_closed"], "rc_sensitivity": design["rc_closed"],
        "calibre_and_gds_checksum": sealed_pass,
        "prime_time": design["prime_time"]["passed"], "formality": design["formality"]["passed"],
        "tt_sdf": design["tt_sdf"]["passed"], "vcd_power": vcd_power,
        "delivery_package": package_verified,
    }
    for corner, result in design["dual_sdf"].items():
        gates[corner] = result["passed"] if result["corner_export_present"] else None
    for stage, gate in (("power", "vcd_power"), ("package", "delivery_package")):
        if design["stages"][stage]["state"] == "fail":
            gates[gate] = False
    if any(state is False for state in gates.values()):
        status = "blocked"
    elif all(state is True for state in gates.values()):
        status = "course_delivery_ready"
    else:
        status = "pending"
    return {"status": status, "gates": gates}


def format_value(value):
    if value is None:
        return "待核验"
    if isinstance(value, bool):
        return "通过" if value else "未通过"
    if isinstance(value, (tuple, list)):
        return " × ".join(map(format_value, value))
    if isinstance(value, float):
        return f"{value:.6f}".rstrip("0").rstrip(".")
    return str(value)


def die_size(design):
    if "active_um" in design["lab5"]:
        return design["lab5"]["active_um"]
    measured = design["placed"]["geometry"].get("die")
    return [measured[key] for key in ("width_um", "height_um")] if measured else None


def select_routes(designs):
    selection = {}
    for _, (_, commit) in VARIANTS.items():
        qualified = {d["route"] for d in designs if d["source_commit"] == commit and d["qualification"]["status"] == "course_delivery_ready"}
        selection[commit] = next((route for route in ("cts_reflow", "first_export") if route in qualified), None)
    return selection


def report(designs, selection):
    out = [
        "# 两版 ASIC EDA 与 GDSII 交付", "",
        "两版采用同一 TSMC 180 nm 工艺和 `my_soc_top` 顶层，各含两块 SRAM。约束为核心 50 MHz、JTAG 1 MHz、裸 die 每边不超过 1,950 µm，含封环版图目标为 1,980 µm。", "",
    ]
    for _, (label, revision) in VARIANTS.items():
        selected = selection[revision]
        status = f"已选定 {ROUTES[selected]}" if selected else "当前无候选满足交付检查"
        out.append(f"- **{label}** · {status}。[`{revision[:7]}`](https://github.com/ScoreForever/ChipDesign/commit/{revision})")
    out += ["", "## 路由候选比较", ""]
    out.append("| 检查 | " + " | ".join(f"{design['name']}<br>{ROUTES[design['route']]}" for design in designs) + " |")
    out.append("|" + "---|" * (len(designs) + 1))

    def row(label, get):
        out.append("| " + " | ".join([label] + [format_value(get(design)) for design in designs]) + " |")

    states = {"pass": "完成", "fail": "失败", "started": "已启动", "missing": "无记录"}
    qualification_labels = {"blocked": "有未通过项", "pending": "待验证", "course_delivery_ready": "课程交付检查通过"}
    row("交付状态", lambda d: qualification_labels[d["qualification"]["status"]])
    row("物理候选目录", lambda d: d.get("candidate_dir"))
    for name in STAGES:
        row(name, lambda d: states[d["stages"][name]["state"]])
    row("综合 setup WNS / ns", lambda d: d["synthesis"].get("setup_wns_ns"))
    row("综合总面积 / µm²", lambda d: d["synthesis"].get("total_area_um2"))
    row("放置标准单元面积 / µm²", lambda d: d["placed"].get("active_standard_area_um2"))
    row("放置标准单元数", lambda d: d["placed"].get("active_standard_instances"))
    row("SRAM 面积 / µm²", lambda d: d["placed"].get("macro_area_um2"))
    row("核心面积 / mm²", lambda d: d["placed"].get("core_area_mm2"))
    row("布局利用率 / %（标准单元与 SRAM）", lambda d: d["placed"].get("utilization_active_and_macros_over_core_percent"))
    row("裸 die 尺寸 / µm", die_size)
    row("含封环尺寸 / µm", lambda d: d["lab5"].get("sealed_um"))
    row("独立物理审计", lambda d: d["physical_audit_passed"])
    row("Innovus 信号 DRC 违规数", lambda d: d["physical_violation_counts"]["drc"])
    row("Innovus 电源 DRC 违规数", lambda d: d["physical_violation_counts"]["pg_drc"])
    row("Innovus 天线违规数", lambda d: d["physical_violation_counts"]["antenna"])
    for name in CHECKS:
        row("Innovus " + name, lambda d: d["physical_checks"][name])
    row("四角 MMMC", lambda d: d["mmmc_closed"])
    row("±20% RC 敏感度", lambda d: d["rc_closed"])
    for corner in CORNERS:
        for mode in ("setup", "hold"):
            row(f"{corner} {mode} WNS / ns", lambda d: next((r["wns_ns"] for r in d["mmmc"] if (r["corner"], r["mode"]) == (corner, mode)), None))
            row(f"{corner} {mode} 违规端点", lambda d: next((r["violating_endpoints"] for r in d["mmmc"] if (r["corner"], r["mode"]) == (corner, mode)), None))
    row("PrimeTime 独立 STA", lambda d: d["prime_time"]["passed"])
    row("Formality 等价检查", lambda d: d["formality"]["passed"])
    row("TT 后仿", lambda d: d["tt_sdf"]["passed"])
    for name in ("ss125_max", "ffm40_min"):
        row(name + " 后仿", lambda d: d["dual_sdf"][name]["passed"] if d["dual_sdf"][name]["corner_export_present"] else None)
    row("Calibre DRC 阻塞规则", lambda d: d["lab5"].get("drc_blocking_rules"))
    row("Calibre 天线违规", lambda d: d["lab5"].get("antenna_hier"))
    row("Calibre WireBond 违规", lambda d: d["lab5"].get("wirebond_hier"))
    row("Calibre nmLVS（3.48% 电阻容差）", lambda d: d["lab5"].get("lvs_tolerance_correct"))
    row("Calibre ERC 层次标记", lambda d: d["lab5"].get("erc_hier"))
    row("GDSII", lambda d: {"missing": "未生成", "unvalidated": "已生成，交付验证未完成", "lab5_checked": "已生成，通过 Lab 5 交付检查"}[d["gds"]["status"]])
    for design in designs:
        if design["lab5"].get("lvs_connectivity_error"):
            out += ["", f"{design['name']}的{ROUTES[design['route']]}在 3.48% 电阻容差下仍报告 LVS 连通性错误。"]
    out += ["", "## RTL 与软件回归", "", "| 用例组 | ABI 6.1 最新版 | ABI 6.0 保守版 |", "|---|---|---|"]
    regression_status = {"running": "运行中", "pass": "通过", "fail": "失败", None: "无记录"}
    for name in RTL_SUITES:
        if any(name in design["rtl_preflight"] for design in designs):
            suites = [regression_status[design["rtl_preflight"].get(name, {}).get("status")] for design in designs if design["route"] == "first_export"]
            out.append("| " + " | ".join([name, *suites]) + " |")
    out += ["", "## 交付文件与复核", ""]
    for design in designs:
        gds = design["gds"]
        if "sha256" in gds:
            role = "交付 GDSII" if selection[design["source_commit"]] == design["route"] else "候选 GDSII"
            out.append(f"- **{design['name']} · {ROUTES[design['route']]}** · {role} `postDummy.gds` · {gds['bytes']:,} 字节 · SHA-256 `{gds['sha256']}`。")
    out += [
        "", "[机器可读结果](results.json) 按路由候选记录各阶段时间戳、TNS、违例数、SRAM 和 CDC 时序、功耗、后仿注释统计及交付文件校验和。缺失证据以 `null` 或空集合表示。",
        "", "GitHub 归档仅包含可发布的验证摘要。完整 GDSII 与带工艺数据的交付包保存在课程 EDA 环境。正式签核状态及 ERC 等未结事项以每版结果为准。", "",
    ]
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    data = []
    for revision in VARIANTS:
        root = args.root / revision
        data.append(collect(root, revision))
        data.append(collect(root / "reflow_result", revision, root, route="cts_reflow"))
    selection = select_routes(data)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "results.json").write_text(json.dumps({"constraints": SCOPES, "designs": data, "selected_routes": selection}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (args.output / "README.md").write_text(report(data, selection), encoding="utf-8")


if __name__ == "__main__":
    main()
