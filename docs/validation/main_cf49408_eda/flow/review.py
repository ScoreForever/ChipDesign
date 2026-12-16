"""Record same-candidate timing scope, CTS counts and independent report checks."""
import csv
import gzip
import re
import sys
from pathlib import Path
from collect import read, sha, put

def review(m):
    base = Path(m)
    p = base / "pnr"
    out = Path("publish") / m
    sta = read(out / "sta_lec.json")
    post = read(out / "postroute.json")
    lab = read(out / "calibre.json")
    assert post["export_sha256"] == sta["artifacts_sha256"] == lab["export_sha256"]
    paths = [p / "signoff/sta/check_timing.rpt", p / "signoff/lec/status.rpt",
             p / "final_cells.tsv", p / "mmmc_corners.csv"]
    check = paths[0].read_text()
    lec = paths[1].read_text()
    assert "Verification SUCCEEDED" in lec
    assert "Checking 'unconstrained_endpoints'" in check and "Checking 'no_clock'" in check
    rows = list(csv.reader(paths[2].open(), delimiter="\t"))
    cts = [row for row in rows if row[0].split("/")[-1].startswith("CTS_")]
    legacy = {}
    for key in ["ss125_max", "ffm40_min"]:
        log = p / ("sdf_"+key) / "simulation.log"
        fs = p / ("lab4_exports/my_soc_top_"+key+".sdf.gz")
        paths.extend((log,fs))
        matches = re.findall(r"^PNR_OPT_JTAG_PASS commands=(\d+) bursts=(\d+)",log.read_text(),re.M)
        assert matches == [("42","301")]
        legacy[key] = {"commands":int(matches[0][0]),"bursts":int(matches[0][1])}
    annotate={}
    for key in ["setup","hold"]:
        tarpt=p / ("timing_"+key) / ("my_soc_top_postRoute_all"+("_hold" if key=="hold" else "")+".tarpt.gz")
        paths.append(tarpt)
        with gzip.open(tarpt,"rt") as fh:
            lines=fh.read(1900)
        annotate[key] = {
            "start":re.search(r"Beginpoint:\s+(\S+)",lines)[1],
            "end":re.search(r"Endpoint:\s+(\S+)",lines)[1],
            "view":re.search(r"Analysis View:\s+(\S+)",lines)[1],
            "slack_ns":float(re.search(r"Slack Time\s+(-?[.\d]+)",lines)[1])
        }
    data = dict(lec_passing_points=int(re.search(r"(\d+) Passing compare points",lec)[1]),
        sta_check_timing_warnings=[s for s in check.splitlines() if s.startswith("Warning:")],
        legacy=legacy,cts_named_cells=len(cts),expanded_worst_paths=annotate,
        sha256={f.relative_to(p).as_posix():sha(f) for f in paths})
    put(out/"review.json",data)
    print(m,data["lec_passing_points"],data["cts_named_cells"],data["sta_check_timing_warnings"])
if __name__=="__main__":
    for name in sys.argv[1:]:
        review(name)
