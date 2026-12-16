"""Cross-check the archived experiment. This checks provenance, not tapeout readiness."""
import hashlib
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def read(name):
    return json.loads((HERE / (name + ".json")).read_bytes())


def digest(path):
    data = path.read_bytes()
    if path.suffix != ".png":
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def require(condition, label):
    if not condition:
        raise ValueError("Inconsistent archive: " + label)


def main():
    front, synth, run = read("resident_front"), read("synthesis"), read("run")
    for name, expected in front["sha256_lf"].items():
        require(digest(ROOT / name) == expected, name)
    runs = front["runs"]
    require(front["passed"] and len(runs) == 9 and all(r["passed"] for r in runs.values()), "RTL")
    mapped = synth["mapped_functional"]
    require(len(mapped) == 4 and all(r["stage"]["exit"] == "0" for r in mapped.values()), "mapped")
    require({r["trace_sha256"] for r in mapped.values()} ==
            {v["trace_sha256"] for v in front["vectors"].values()}, "mapped traces")

    post, sta, physical = read("postroute"), read("sta_lec"), read("physical_audit")
    exports = post["export_sha256"]
    require(len(exports) == 8 and exports == sta["artifacts_sha256"] ==
            run["verified_output_sha256"], "routed design")
    require(sta["passed"] and all(post["checks"].values()), "STA, LEC and Innovus checks")
    require([key for key, val in physical["checks"].items() if not val] ==
            run["physical_review_failed_checks"] == ["active_die_limit"], "physical review")
    require(not physical["passed"] and not post["fits_course_die"], "course die limit")
    for mode, section in read("timing_snapshot")["views"].items():
        views = post["expanded"][mode]["views"]
        for name, wns in section["wns_by_view_ns"].items():
            view = views["view_" + name]
            require(view["wns_ns"] == wns and view["violations"] == 0, name)

    cases = {"quick": "quick", "full": "full_library", "s2": "directed_s2"}
    for label, case in cases.items():
        for corner in (["ss125", "tt25", "ffm40"] if label == "quick" else ["tt25"]):
            gate = read("sdf_" + label + "_" + corner)
            require(gate["passed"] and all(gate["checks"].values()) and gate["case"] == case
                    and gate["corner"] == corner, case + " " + corner)
            inputs = gate["input_sha256"]
            require(inputs["exported_sdf_gzip"] == exports["outputs/routed.sdf.gz"] and
                    inputs["simulation_netlist"] == exports["outputs/simulation.v"], "SDF inputs")
            require(inputs["trace"] == front["vectors"][case]["trace_sha256"] and
                    inputs["testbench"] == front["sha256_lf"]["hardware/soc/sim/tb/tb_npu_sequencer_jtag.sv"]
                    and inputs["front_receipt"] == digest(HERE / "resident_front.json"), "stimulus")
    legacy = read("sdf_legacy_dual")
    for key in ("ss125_max", "ffm40_min"):
        require(legacy["corners"][key]["passed"] and run["legacy_sdf"][key]["simulation_completion"]
                == "PNR_OPT_JTAG_PASS commands=42 bursts=301", key)

    lab = read("lab5")
    for name in ("chip.gds.gz", "routed.def", "physical.v", "routed.sdf.gz", "routed.spef.gz"):
        require(lab["sha256"][name] == exports["outputs/" + name], name)
    require(lab["validated_delivery"] == run["verified_delivery_sha256"] ==
            {"postDummy.gds": lab["sha256"]["postDummy.gds"],
             "my_soc_top.cdl": lab["sha256"]["netlist.cdl"]}, "delivery")
    require(not lab["within_course_limit"] and not lab["formal_tapeout_signoff"]
            and lab["checks"]["lvs"]["pr_0pct"]["status"] == "INCORRECT"
            and lab["checks"]["erc"]["total_expanded"] == 977, "open findings")
    for name, expected in run["figures_sha256"].items():
        require(digest(HERE / name) == expected, name)
    print("Archive consistent: 9 RTL, 4 mapped, 7 SDF. Oversized die, no formal signoff.")


if __name__ == "__main__":
    main()
