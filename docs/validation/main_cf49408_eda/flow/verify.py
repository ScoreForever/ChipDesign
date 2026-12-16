"""Cross-check the public receipts against each other and against Git objects."""
from pathlib import Path
import argparse
import hashlib
import json
import subprocess

BASE = "cf49408e833609691372d5b9f81697e11c8a0284"
CHECKED_MAIN = "36e502641ccf08d75252071b06abbe486182175a"
ROOT = Path(__file__).resolve().parents[1]


def check(value, what):
    if not value:
        raise ValueError(what)


def verify(candidate):
    root = ROOT / candidate
    def get(name):
        return json.loads((root/(name+".json")).read_bytes())
    decode = root.name == "decode"
    tck = 132 if decode else 1000
    cols = get("synthesis")
    profile = cols["profile"]
    check(profile["jtag_period_ns"] == tck and profile["act_decode"] == decode, "profile")
    check(cols["area"]["macro_count"] == 2, "SRAM count")
    for name, digest in cols["source_lf_sha256"].items():
        blob = subprocess.check_output(["git", "show", BASE+":"+name],cwd=ROOT)
        check(hashlib.sha256(blob.replace(b"\r\n", b"\n")).hexdigest() == digest, name)
    rtl, mapped = get("rtl"),get("mapped")
    version = json.loads((ROOT / root.name / "main_check.json").read_bytes())
    check(version["physical_source"] == BASE and version["checked_main"] == CHECKED_MAIN, "Git versions")
    mac = version["changed_input"]
    changed = subprocess.check_output(["git", "diff", "--name-only", BASE, CHECKED_MAIN, "--",
        *cols["source_lf_sha256"]],cwd=ROOT.parents[2]).decode().splitlines()
    check(changed == [mac] and cols["source_sha256"][mac] == version["old_sha256"], "Git source delta")
    blob = subprocess.check_output(["git", "show", CHECKED_MAIN+":"+mac],cwd=ROOT)
    check(hashlib.sha256(blob.replace(b"\r\n",b"\n")).hexdigest()==version["new_lf_sha256"], "new main MAC")
    check(version["rtl"]["passed"] and version["rtl"]["stimulus"]==rtl["stimulus"] and
          version["sequencer"] == cols["fifo"]["rtl"]["summary"], "new main RTL replay")
    check(all(g["normalized_identical"] for g in version["genus"].values()) and
          version["genus"]["elaborated.v"]["renamed_adders"]==56, "new main elaboration")
    sources = {n:h for n,h in rtl["input_sha256"].items() if n.endswith(".sv")}
    check(len(sources)==13 and all(cols["source_sha256"][n]==v for n,v in sources.items()), "RTL inputs")
    check(mapped["input_sha256"]["netlist"] == cols["handoff"]["mapped.v"], "mapped netlist")
    post, cal, independent = get("postroute"), get("calibre"), get("sta_lec")
    hashes = post["export_sha256"]
    check(hashes == cal["export_sha256"] == independent["artifacts_sha256"] and len(hashes)==8, "candidate identity")
    check(independent["passed"] and independent["results"]["sta"]["passed"] and independent["results"]["lec"]["passed"], "TT STA or LEC")
    check(len(post["sram_interfaces"]) == 8 and sum(k["count"] for k in post["cdc"].values()) == 452, "interface coverage")
    checkpoints = get("checkpoints")
    check(checkpoints["clocks_ns"] == {"core_clk":20, "jtag_clk":tck}, "physical clocks")
    check(checkpoints["route"]["final"] == {"drc":0, "antenna":0}, "routing")
    checks = cal["checks"]
    check(cal["within_course_limit"] and cal["sealed_die_um"] == [1980,1980], "geometry")
    check(checks["lvs"]["pr_3_48pct"]["status"]=="CORRECT" and not checks["lvs"]["sram_blackboxed"], "project LVS")
    check(all(checks[k]["passed"] for k in ("drc","antenna","wirebond")), "project DRC/ANT/WB")
    check(not cal["formal_tapeout_signoff"], "unjustified signoff")
    stages = get("stages")
    for stage in ("rtl","mapped","synth","mapped_new","pnr","areas","sta_lec","lab5","images","legacy","fifo","tt25","ss125","ffm40"):
        check(stages[stage]["exit"] == 0, "stage "+stage)
    check(stages["audit"]["exit"] == int(not post["innovus_checks_passed"]), "audit status")
    check(get("review")["lec_passing_points"] > 0, "no compare points")
    check(get("legacy")["passed"] and len(get("legacy")["corners"]) == 2, "legacy")
    fifo = get("fifo_tt25")
    check(fifo["passed"] and fifo["tck_period_ns"] == tck, "sequencer")
    check(fifo["input_sha256"]["simulation_netlist"]==hashes["outputs/simulation.v"],"FIFO netlist")
    check(fifo["input_sha256"]["exported_sdf_gzip"]==hashes["outputs/routed.sdf.gz"],"FIFO SDF")
    stim = rtl["stimulus"]
    check(not stim["short"] and stim["act_decode"] == decode, "wrong trace")
    check(stim["total"]["commands"]==(962 if decode else 939) and stim["total"]["bursts"]==812 and stim["total"]["completed_jobs"]==24, "stimulus")
    corners = []
    for c,mtm in [("ss125","MAXIMUM"),("tt25","TYPICAL"),("ffm40","MINIMUM")]:
        sim=get("sdf_"+c)
        corners.append(sim)
        check(sim["corner"] == c and sim["mtm"] == mtm and sim["timing_checks_enabled"], c)
        check(sim["input_sha256"]["netlist"] == hashes["outputs/simulation.v"] and
              sim["input_sha256"]["routed_sdf_gz"] == hashes["outputs/routed.sdf.gz"], "SDF or netlist")
        check(sim["annotation_errors"] == 0 and sim["sram_clock_q_arc_normalizations"] == 64,"annotation")
    for sim in [rtl, mapped] + corners:
        check(sim["passed"] and all(sim["checks"].values()) and sim["tck_ns"] == tck, "regression")
        check(sim["stimulus"] == stim and sim["input_sha256"]["trace"] == stim["sha256"], "trace identity")
        check(sim["sim_ns"] == rtl["sim_ns"], "completion time")
    for n in ("layout","power","routing","placement","sealring"):
        img=(root/(n+".png")).read_bytes()
        check(img.startswith(b"\x89PNG\r\n\x1a\n") and len(img)>4096,"image "+n)
    print(candidate, "consistent evidence; open Innovus checks",
          [k for k,v in post["checks"].items() if not v], "ERC", checks["erc"]["total_hier"])
    return corners


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidates",nargs="+")
    parser.add_argument("--sdf-report",type=Path)
    args=parser.parse_args()
    out = ["# 新功能引脚回放与 SDF 反标", "",
        "各行均使用对应布线网表和三元组延时。每个目录下的 `sdf_*.json` 保存实际仿真输入、例外、计数和逐项检查。表中时序检查的分母扣除了明确禁用的检查。", "",
        "|目录|工艺角|延时选择|引脚回放|已反标路径 / 总数|已反标时序检查 / 适用数|禁用|告警|负延时钳零|IFNONE|周期|反标错误|",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for c in args.candidates:
        for sim in verify(c):
            a=sim["annotation_statistics"]
            p,t=a["path_delays"],a["timing_checks"]
            out.append(f'|[{c}]({c}/sdf_{sim["corner"]}.json)|{sim["corner"]}|{sim["mtm"]}|通过|'
                       f'{p["annotated"]} / {p["total"]} ({p["percent"]:.2f}%)|{t["annotated"]} / {t["eligible"]}|'
                       f'{t["disabled"]}|{sim["annotation_warnings"]}|{sim["clamped_negative_delays"]}|'
                       f'{sim["ifnone_warnings"]}|{sim["negedge_period_warnings"]}|{sim["annotation_errors"]}|')
    out += ["","反标器对两个 SRAM 共 64 条 CLK→Q 弧作模型匹配。例外限于跨时钟握手首级及两个复位同步器，共六个实例。脚本另行识别仿真时间零的五个输入焊盘初始化冲突。", "",
        "条件路径 IFNONE 与 SRAM 下降沿周期的模型差异仍会产生告警。尤其在 MIN 下，负延时钳零会改变实际延时。应结合静态时序判断最小延时风险。独立定序器和旧接口回放分别见各目录的 `fifo_tt25.json` 与 `legacy.json`，其告警统计口径不同。"]
    if args.sdf_report:
        args.sdf_report.write_bytes(("\n".join(out)+"\n").encode("utf-8"))


if __name__ == "__main__":
    main()
