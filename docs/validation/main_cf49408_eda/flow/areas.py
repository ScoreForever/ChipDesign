from pathlib import Path
import json, re, sys, collections
root=Path.cwd()
sys.path.insert(0,str(root/'source/hardware/asic/optimize'))
import flow
libs=flow.libraries()
areas={}
seq=set()
for path in [libs['std_lib'],libs['macro_lib']]:
    text=path.read_text(errors='replace')
    cells=list(re.finditer(r'\bcell\s*\(\s*"?(\w+)"?\s*\)\s*\{',text))
    for i,m in enumerate(cells):
        name=m[1]
        body=text[m.end():cells[i+1].start() if i+1<len(cells) else len(text)]
        area=re.search(r'\barea\s*:\s*([\d.]+)',body)
        if area: areas[name]=float(area[1])
        if re.search(r'\b(?:ff|ff_bank|latch|latch_bank)\s*\(',body) and 'CKLN' not in name: seq.add(name)
def mapped():
    text=(root/'synthesis/mapped.v').read_text()
    modules={m[1]:m[2] for m in re.finditer(r'(?ms)^module\s+(\w+)(.*?)^endmodule',text)}
    def expand(module,prefix):
        for cell,inst in re.findall(r'(?m)^[ \t]+(\w+)\s+(\\?[^\s(]+)\s*\(',modules[module]):
            name=prefix+inst.lstrip('\\')
            if cell in modules:
                yield from expand(cell,name+'/')
            elif cell in areas:
                yield name,cell,'macro' if cell.startswith('RA1SHD') else 'active',areas[cell]
            else:
                raise ValueError((cell,inst))
    yield from expand('my_soc_top','')
def placed(tag):
    for line in (root/'pnr'/f'{tag}_cells.tsv').read_text().splitlines():
        name,cell,kind,*box=line.split('\t')
        x,y,u,v=map(float,box)
        yield name.strip('{}'),cell,kind,(u-x)*(v-y)
def group(name,cell,kind):
    if kind=='physical_or_io':
        for start in ('FILL','TAPCELL','DCAP','ANTENNA'):
            if cell.startswith(start):return 'physical/'+start
        return 'physical/IO and other'
    if kind=='macro':
        if 'i_library' in name:return 'SRAM/library'
        if 'i_aux' in name:return 'SRAM/codec and directory'
        return 'SRAM/working banks'
    if 'i_host/' in name:return 'top/JTAG'
    if 'i_control/i_npu/' in name:
        for part,label in [('i_array','array'),('i_requant','requant'),('i_tensor_lookup','lookup'),('psum','partial sums'),('i_gather','gather')]:
            if part in name:return 'NPU/'+label
        return 'NPU/other and optimized'
    for part,label in [('i_controller','controller'),('i_library','library'),('i_codec','codec'),('i_sequencer','sequencer'),('i_activation','working store')]:
        if 'i_control/'+part in name:return 'control/'+label
    if name.startswith('i_control/'):return 'control/other and optimized'
    if 'CTS_' in name:return 'top/CTS'
    return 'top/other and optimized'
def summarize(records):
    table=collections.defaultdict(lambda:dict(cells=0,um2=0.,seq_cells=0,seq_um2=0.,macros=0,macro_um2=0.,buf_inv=0,clock_gates=0))
    for name,cell,kind,a in records:
        key=group(name,cell,kind)
        for row in (key,kind,'all'):
            d=table[row]
            d['cells']+=1
            d['um2']+=a
            if cell in seq:
                d['seq_cells']+=1
                d['seq_um2']+=a
            if kind=='macro':
                d['macros']+=1
                d['macro_um2']+=a
            if cell.startswith(('INV','BUF','CKB','CKN')):d['buf_inv']+=1
            if cell.startswith(('CKLN','CKLP')):d['clock_gates']+=1
    base=table['active']['um2']+table['macro']['um2']
    for key,d in table.items():
        if key.startswith('physical') or key=='all':continue
        d['pct_of_active_plus_macro']=round(d['um2']/base*100,4)
    for d in table.values():
        for k in ('um2','seq_um2','macro_um2'):d[k]=round(d[k],4)
    return dict(sorted(table.items()))
for tag in sys.argv[1:]:
    tab=summarize(mapped() if tag=='mapped' else placed(tag))
    print(tag,tab['active'],tab['macro'])
    if tag=='mapped':
        expected=json.loads((root/'synthesis/area.json').read_text())['total_area_um2']
        assert abs(tab['all']['um2']-expected)<1,(tab['all'],expected)
    else:
        expected=json.loads((root/'pnr'/f'{tag}_cells.json').read_text())
        assert abs(tab['active']['um2']-expected['active_standard_area_um2'])<0.1
    assert tab['macro']['macros']==2
    (root/'analysis'/f'{tag}_groups.json').write_text(json.dumps(tab,indent=2)+'\n')
