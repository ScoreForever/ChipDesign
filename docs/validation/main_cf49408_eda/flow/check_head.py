"""Check the ASIC inputs when an FPGA-only change lands during implementation."""
import hashlib
import json
import re
from pathlib import Path

ROOT = Path.cwd()
OLD = "cf49408e833609691372d5b9f81697e11c8a0284"
NEW = "36e502641ccf08d75252071b06abbe486182175a"
MAC = "hardware/npu/rtl/npu_mac_array.sv"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(p):
    return json.loads(p.read_bytes())


def strip_timestamp(data, prefix):
    lines = data.splitlines(keepends=True)
    marked = [i for i, line in enumerate(lines) if line.startswith(prefix)]
    assert len(marked)==1 and marked[0]<5
    del lines[marked[0]]
    return b"".join(lines)


def compare(m):
    profile=ROOT/"head"/m
    orig=ROOT/m/"synthesis"
    sources=read(orig/"rtl_sources.json")["sources_sha256"]
    old={n:sha((ROOT/"source"/n).read_bytes()) for n in sources}
    new={n:sha((ROOT/"head/source"/n).read_bytes()) for n in sources}
    assert old==sources and [n for n in sources if old[n]!=new[n]]==[MAC]
    evidence={}
    for rev in ("old","new"):
        folder=profile/rev
        check=(folder/"check_design.rpt").read_text()
        assert "No unresolved references" in check and "No empty modules" in check
        log=(folder/"console.log").read_text(errors="replace")
        assert "\nELABORATION_COMPARE_COMPLETE\n" in log and "Normal exit." in log
        assert "Error   :" not in log
        assert (folder/"elaborate.tcl").read_bytes()==(profile/"old/elaborate.tcl").read_bytes()
    for name,prefix in [("elaborated.v",b"// Generated on: "),("elaborated.sdc",b"#  Created by Genus")]:
        a,b=[(profile/rev/name).read_bytes() for rev in ("old","new")]
        x,y=strip_timestamp(a,prefix),strip_timestamp(b,prefix)
        renamed=0
        if name=="elaborated.v":
            # Four extra lines in the FPGA-only conditional shift the adder
            # source location. Match only the identifier of each instance.
            assert b"add_139_46_" not in x and b"add_135_46_" not in y
            pattern=rb"^(  add_signed_[0-9]+ )add_139_46_(I[2-8]_I[1-8])(?=\(\.A )"
            indices={idx for _,idx in re.findall(pattern,y,re.M)}
            assert len(indices)==56
            y,renamed=re.subn(pattern,rb"\1add_135_46_\2",y,flags=re.M)
            assert renamed==56
        assert x==y and len(x)>800,name
        evidence[name]={"old_sha256":sha(a),"new_sha256":sha(b),"normalized_sha256":sha(x),
                        "normalized_bytes":len(x),"removed_timestamp_lines_per_file":1,
                        "renamed_adders":renamed,"normalized_identical":True}
    rtl=read(profile/"rtl/receipt.json")
    ref=read(ROOT/"tests"/("full" if m=="default" else "decode")/"rtl/receipt.json")
    assert rtl["passed"] and all(rtl["checks"].values())
    for name in ("tck_ns","sim_ns","stimulus","core_ns"):
        assert rtl[name]==ref[name]
    for name in sources:
        if name.endswith(".sv"):
            assert new[name]==rtl["input_sha256"][name]
    fifo=(profile/"fifo/simulation.log").read_text()
    passed=re.findall(r"^PASS sequencer JTAG commands=413 fast_words=1119 ticks=148511 sim_ns=\d+",fifo,re.M)
    assert len(passed)==1
    ref_fifo=(ROOT/m/"rtl/simulation.log").read_text()
    assert passed[0] in ref_fifo and "exit=0" in (profile/"rtl.status").read_text()
    summary=dict(physical_source=OLD,checked_main=NEW,source_count=len(sources),changed_input=MAC,
        old_sha256=old[MAC],new_sha256=new[MAC],new_lf_sha256=sha((ROOT/"head/source"/MAC).read_bytes().replace(b"\r\n",b"\n")),
        genus= evidence,rtl=rtl,sequencer=passed[0])
    (ROOT/"wide/publish"/m/"main_check.json").write_text(json.dumps(summary,indent=2)+"\n")
    print(m,"same elaborated design and constraints",passed[0])


for name in ("default","decode"):
    compare(name)
