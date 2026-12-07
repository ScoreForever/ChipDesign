#!/usr/bin/env python3
"""Count mapped leaf instances on the EDA host; keep Liberty files there."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re


def analyze(netlist,libraries):
    areas={};sequential=set();latches=set()
    for library in libraries:
        text=Path(library).read_text(errors='replace')
        starts=list(re.finditer(r'\bcell\s*\(\s*"?(\w+)"?\s*\)\s*\{',text))
        for i,match in enumerate(starts):
            body=text[match.end():starts[i+1].start() if i+1<len(starts) else len(text)]
            area=re.search(r'\barea\s*:\s*([\d.]+)',body)
            if not area:raise ValueError('cell without area: '+match[1])
            areas[match[1]]=float(area[1])
            if re.search(r'\b(?:ff|latch)\s*\(',body):sequential.add(match[1])
            if re.search(r'\blatch\s*\(',body):latches.add(match[1])
    text=re.sub(r'/\*.*?\*/|//[^\n]*','',Path(netlist).read_text(),flags=re.S)
    modules={m[1]:m[2] for m in re.finditer(r'(?ms)^module\s+(\w+)(.*?)^endmodule',text)}
    counts=Counter()
    def visit(module,ancestry=()):
        if module in ancestry:raise ValueError('recursive netlist hierarchy')
        for master,name in re.findall(r'^\s*(\w+)\s+(\\?\S+)\s*\(',modules[module],re.M):
            if master in areas:counts[master]+=1
            elif master in modules:visit(master,ancestry+(module,))
            else:raise ValueError('unknown mapped instance: '+master+' '+name)
    visit('my_soc_top')
    if not counts:raise ValueError('empty mapped design')
    return dict(mapped_leaf_count=sum(counts.values()),library_cell_area_um2=sum(areas[n]*c for n,c in counts.items()),
        sequential_count=sum(c for n,c in counts.items() if n in sequential),
        sequential_area_um2=sum(areas[n]*c for n,c in counts.items() if n in sequential),
        latches=[dict(master=n,count=c) for n,c in counts.items() if n in latches])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--netlist',type=Path,required=True)
    p.add_argument('--lib',type=Path,action='append',required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if a.output.exists():p.error('output must be new')
    result=analyze(a.netlist,a.lib);a.output.write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result))
