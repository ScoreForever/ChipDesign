"""Combine checkpoint data, full-chip timing and audited physical receipts."""
from pathlib import Path
import gzip, csv, re, json, sys, hashlib
from collect import sha, read, put

def timing(p, check):
    suffix='_hold' if check=='hold' else ''
    with gzip.open(p/('postcts_hold/my_soc_top_postCTS'+suffix+'.summary.gz'),'rt') as f:
        text=f.read()
    return dict(wns_ns=float(re.search(r'WNS \(ns\):\|\s*([-.\d]+)',text)[1]),
                tns_ns=float(re.search(r'TNS \(ns\):\|\s*([-.\d]+)',text)[1]),
                violations=int(re.search(r'Violating Paths:\|\s*(\d+)',text)[1]))

def drc(p):
    t=p.read_text()
    if 'No DRC violations were found' in t: return 0
    return int(re.search(r'Total Violations\s*:\s*(\d+) Viols\.',t)[1])

def ant(p):
    t=p.read_text()
    if 'No Violations Found' in t:return 0
    return int(re.search(r'Total number of process antenna violations:\s*(\d+)',t)[1])

def stages(run):
    p=run/'pnr'
    metadata={}
    for key in ['initial_route','first_opt','routed','final']:
        prefix=key+'_' if key!='final' else ''
        if (p/(prefix+'drc.rpt')).is_file() and (p/(prefix+'antenna.rpt')).is_file():
            metadata[key]={'drc':drc(p/(prefix+'drc.rpt')),'antenna':ant(p/(prefix+'antenna.rpt'))}
    clocks={}
    for line in (p/'physical_clocks.rpt').read_text().splitlines():
        cells=[s.strip() for s in line.split('|')]
        if len(cells)>5 and cells[1] in ('core_clk','jtag_clk'):
            clocks[cells[1]]=float(cells[4])
    assert clocks==dict(core_clk=20,jtag_clk=read(run/'build_profile.json').get('jtag_period_ns',1000))
    evidence=dict(clocks_ns=clocks,cts={c:timing(p,c) for c in ('setup','hold')},route=metadata)
    log=(p/'console.log').read_text(errors='replace')
    evidence['sdf_export_warnings']={tag:log.count('('+tag+')') for tag in ('SDF-802','SDF-808')}
    evidence['post_place_pg_clean']='Found no problems or warnings.' in (p/'my_soc_top_postTie_pg.rpt').read_text()
    evidence['prects_pg_drc']=drc(p/'my_soc_top_postPhysCells_pg_drc.rpt')
    evidence['reports']={q.name:sha(q) for q in [p/'physical_clocks.rpt',p/'console.log',p/'drc.rpt',p/'antenna.rpt',p/'pg_drc.rpt',p/'placement.rpt',p/'pg_connectivity.rpt',p/'connectivity.rpt',p/'mmmc_corners.csv',p/'rc_sensitivity.tsv',p/'constraints.rpt',p/'power.rpt',p/'cdc_4corners.tsv',p/'sram_interface_timing.csv'] if q.exists()}
    put(run/'analysis'/'checkpoints.json',evidence)

def lab5(run):
    sys.path.insert(0,str(run.parent/'source/hardware/asic/week3'))
    from run_lab5_signoff import compute_sealring_box
    from render_lab5_views import render_sealring_corner
    lab=run/'lab5'
    work=lab/'work'
    out=run/'analysis'
    p=run/'pnr'
    post=read(out/'postroute.json')
    for name,h in post['export_sha256'].items():assert sha(p/name)==h
    diag=read(run/'lab5_diagnostics.json')
    d=read(lab/'summary/lab5_summary.json') if (lab/'summary/lab5_summary.json').exists() else diag
    d['files']={name:dict(bytes=(work/name).stat().st_size,sha256=sha(work/name)) for name in (
        'chip_raw.gds','preDummy.gds','postDummy.gds','lvs/netlist.cdl','drc/DRC.rep','ant/DRC.rep','wb/DRC.rep',
        'lvs/pr_0pct/lvs.rep','lvs/pr_3_48pct/lvs.rep','lvs/pr_3_48pct/calibre_erc.sum') if (work/name).is_file()}
    with gzip.open(p/'outputs/chip.gds.gz','rb') as f:
        assert hashlib.sha256(f.read()).hexdigest()==d['files']['chip_raw.gds']['sha256']
    d['export_sha256']=post['export_sha256']
    d['within_course_limit']=max(diag['actual_postdummy_size_um'])<=1980 and post['fits_course_die']
    d['drc_raw_nonzero']=diag['checks']['drc'].get('accepted_teaching_categories',{})
    if (lab/'summary/lab5_manifest.json').exists():
        hashes=read(lab/'summary/lab5_manifest.json')['private_server_sha256']
        for name,h in d['export_sha256'].items():
            if Path(name).name in hashes: assert hashes[Path(name).name]==h
        for name,src in [('postDummy.gds','postDummy.gds'),('my_soc_top.cdl','lvs/netlist.cdl')]:
            assert sha(lab/'delivery'/name)==d['files'][src]['sha256']==hashes[Path(src).name]
    sr=compute_sealring_box([round(c*2000) for c in diag['raw_die_bbox_um']],max_outer_um=1980,fixed_outer_um=1980)
    assert diag['actual_postdummy_bbox_um']==sr['outer_um']
    d.update(sealed_outer_bbox_um=sr['outer_um'],sealring_ref_box_um=sr['ref_um'],sealed_die_um=diag['actual_postdummy_size_um'])
    put(out/'calibre.json',d)
    tmp=lab/'corner'
    tmp.mkdir(exist_ok=True)
    print(render_sealring_corner(work/'postDummy.gds',d,out,tmp))

if __name__=='__main__':
    for m in sys.argv[1:]:
        root=Path.cwd()/m
        stages(root)
        if (root/'lab5_diagnostics.json').exists():lab5(root)
