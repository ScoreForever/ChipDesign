"""Plan drive changes using the actual transition and output capacitance reports."""
import sys,re,gzip
from pathlib import Path
from collections import defaultdict
sys.path.insert(0,str(Path("source/hardware/asic/optimize").resolve()))
import flow
groups=defaultdict(dict)
for rule in ('tran','cap'):
    lines=gzip.open(Path('pnr/timing_setup')/('my_soc_top_postRoute.'+rule+'.gz'),'rt').read().splitlines()
    for line in lines:
        if not line or line[0] in '#*':continue
        if not line.startswith(' '):
            net=line.strip()
            groups[net]
            continue
        cols=line.split()
        if len(cols)<5 or not cols[0].endswith(('/Q','/QN','/Z','/ZN','/Y','/CO','/S')):continue
        cell=cols[4].split('/')[0]
        instance=cols[0].rsplit('/',1)[0]
        severe=rule=='cap' or any(float(v)<-1.0 for v in re.findall(r'-?\d+\.\d+',cols[3]))
        k=(instance,cell)
        groups[net][k]=groups[net].get(k,False) or severe
lef=flow.libraries()['std_lef'].read_text()
names=set(re.findall(r'MACRO\s+(\w+)',lef))
rows={}
for net,entries in groups.items():
    if len(entries)!=1:
        print("Driver not unique in violation report",net,file=sys.stderr)
        continue
    (instance,cell),severe=next(iter(entries.items()))
    if cell.startswith('DEL'):
        print('Retained hold delay',cell,instance,file=sys.stderr)
        continue
    kind,num=re.fullmatch(r'(.+)D(\d+(?:P\d+)?)BWP7T',cell).groups()
    drive=float(num.replace("P","."))
    options=[n for n in range(1,33) if n>drive and f'{kind}D{n}BWP7T' in names]
    if not options:
        print('No stronger cell',cell,instance,file=sys.stderr)
        continue
    target=options[min(int(severe),len(options)-1)]
    if instance not in rows or rows[instance][0]<target:
        rows[instance]=(target,cell,kind,net)
for inst,(size,old,kind,net) in rows.items():
    print(' '.join('{'+part+'}' for part in (inst,old,f'{kind}D{size}BWP7T',net)))
