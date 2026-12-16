"""Collect same-run measurements without the PDK, netlist or license paths."""
from pathlib import Path
import csv, hashlib, json, re, shutil
import sys

def sha(p):
    with p.open("rb") as f:
        h=hashlib.sha256()
        for chunk in iter(lambda:f.read(1<<20), b''):
            h.update(chunk)
    return h.hexdigest()

def read(p):
    return json.loads(p.read_bytes())

def put(p,data):
    p.write_text(json.dumps(data,indent=2,ensure_ascii=False)+"\n")

def status(p):
    d=dict(line.split("=",1) for line in p.read_text().splitlines())
    if "exit" in d: d["exit"]=int(d["exit"])
    return d

def synthesis(run, dest):
    s=run/'synthesis'
    src=run.parent/'source'
    h=read(s/'rtl_sources.json')['sources_sha256']
    for name,digest in h.items():
        assert sha(src/name)==digest
    cdc=list(csv.DictReader((s/'cdc_paths.tsv').open(),delimiter='\t'))
    assert len(cdc)==111
    timing=(s/'timing.rpt').read_text()
    chk=(s/'check_design.rpt').read_text()
    assert "No unresolved references" in chk and "No empty modules" in chk
    fifo={}
    for k in ('rtl','mapped'):
        f=run/k/'simulation.log'
        msg=re.search(r"^PASS sequencer JTAG commands=413 fast_words=1119 ticks=148511 sim_ns=\d+",f.read_text(),re.M)[0]
        fifo[k]={"summary":msg,"sha256":sha(f)}
    profile={"jtag_period_ns":1000,"act_decode":False,**read(run/"build_profile.json")}
    for name,digest in read(s/'handoff.json').items():
        assert sha(s/name)==digest
    sy=dict(profile=profile,timing_start=re.search(r"Startpoint:\s+(.*)",timing)[1].strip(),
        timing_end=re.search(r"Endpoint:\s+(.*)",timing)[1].strip(),setup_wns_ns=float(re.search(r'Slack:=\s+(-?\d+)',timing)[1])/1000,
        area=read(s/'area.json'),unresolved_references=False,empty_modules=False,
        cdc={k:dict(count=len(rows),minimum_slack_ns=min(float(r["slack_ns"]) for r in rows)) for k in ('request','response','req_sync','ack_sync') for rows in [[r for r in cdc if r["kind"]==k]]},
        handoff=read(s/'handoff.json'),source_sha256=h,source_lf_sha256={name:hashlib.sha256((src/name).read_bytes().replace(b'\r\n',b'\n')).hexdigest() for name in h},
        reports={f.name:sha(f) for f in s.glob('*.rpt')},fifo=fifo)
    put(dest/'synthesis.json',sy)

def collect(root,m):
    run=root/m
    p=run/'pnr'
    dest=root/'publish'/m
    dest.mkdir(exist_ok=True,parents=True)
    synthesis(run,dest)
    put(dest/'stages.json',{f.stem:status(f) for folder in (run,run/'stages') for f in sorted(folder.glob("*.status"))})
    v="full" if m=="default" else "decode"
    files={"rtl.json":root/'tests'/v/'rtl/receipt.json',"mapped.json":run/"new_mapped/receipt.json",
           "sta_lec.json":p/"signoff/summary.json","legacy.json":p/"dual_sdf_summary.json",
           "fifo_tt25.json":run/"sequencer_gate/tt25/receipt.json"}
    for c in ("tt25","ss125","ffm40"):
        files["sdf_"+c+".json"]=run/'sdf'/c/'receipt.json'
    for tag in ("mapped_groups","prects_groups","final_groups","postroute","calibre"):
        files[tag+".json"]=run/"analysis"/(tag+".json")
    for tag,f in zip(("layout","power","placement","routing"),("5_all","2_power","1_placement","3_signal_routing")):
        files[tag+".png"]=run/'images'/(f+".png")
    files["sealring.png"]=run/"analysis/8_lab5_sealring_corner.png"
    for name,path in files.items():
        if path.is_file(): shutil.copy2(path,dest/name)
    print(m,len(list(dest.iterdir())))
if __name__=='__main__':
    for m in ('default','decode'):
        collect(Path.cwd(),m)
