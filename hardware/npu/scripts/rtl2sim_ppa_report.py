#!/usr/bin/env python3
"""Compare fresh Genus receipts with same-source ASIC numerical RTL runs.

The period proxy includes setup and clock uncertainty, not just data-path delay.
This is synthesis screening, not routed Fmax, measured power or physical signoff.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def timing(text):
    header=re.search(r'Path 1: (?:MET|VIOLATED) \((-?[\d.]+) ps\).*?\n\s*Group: (\S+)',text)
    if not header or header[2]!='core_clk':
        raise ValueError('expected worst core_clk setup path in explicit ps units')
    def number(label):
        found=re.search(re.escape(label)+r'\s*(-?[\d.]+)',text)
        if not found:raise ValueError('missing timing field: '+label)
        return float(found[1])
    period=number('Clock Edge:+');slack=number('Slack:=');data=number('Data Path:-')
    if period!=20000 or abs(slack-float(header[1]))>1:
        raise ValueError('unexpected period or inconsistent slack')
    minimum=period-slack
    if minimum<=0 or data<=0:raise ValueError('invalid timing values')
    points={key:re.search(r'^\s*'+key+r':\s*(.+)$',text,re.M)[1]
            for key in ('Startpoint','Endpoint')}
    return dict(data_path_ns=data/1000,setup_slack_ns=slack/1000,
                period_proxy_ns=minimum/1000,clock_ns=period/1000,**points)


def synthesis(folder):
    folder=Path(folder);results=folder/'results';syn=results/'synthesis'
    status=read(syn/'status.json');receipt=read(syn/'tool_exit.json')
    if (read(results/'complete.json')['status']!='pass' or status['status']!='complete'
        or status.get('exit_code')!=0 or not status.get('marker') or receipt['exit_code']!=0):
        raise ValueError('missing successful independent synthesis receipt')
    expected=hashlib.sha256(json.dumps(status['command']).encode()).hexdigest()
    if receipt['command_sha256']!=expected:raise ValueError('tool receipt command mismatch')
    area=read(syn/'area.json');cells=read(results/'cells.json');inputs=read(results/'inputs.json')
    manifest=read(folder/'manifest.json')
    if manifest!=inputs['source']:raise ValueError('bundle manifest differs from synthesis inputs')
    config=(syn/'config.tcl').read_text()
    for name,value in [('array_cols','8'),('clock_gating','0'),('threads','4')]:
        if re.findall(r'^set\s+'+name+r'\s+(\d+)\s*$',config,re.M)!=[value]:
            raise ValueError('actual synthesis configuration differs: '+name)
    if manifest['memory']!='ra1shd' or manifest['array']!='8x8' or area['macro_count']!=2:
        raise ValueError('target mismatch')
    if abs(area['total_area_um2']-area['standard_cell_area_um2']-area['macro_area_um2'])>1:
        raise ValueError('area accounting mismatch')
    if any(type(area[k]) not in (int,float) or not math.isfinite(area[k]) or area[k]<=0
           for k in ('total_area_um2','standard_cell_area_um2','macro_area_um2')):
        raise ValueError('invalid mapped area')
    if abs(cells['library_cell_area_um2']-area['total_area_um2'])>1:
        raise ValueError('leaf-instance area does not reconcile with Genus total')
    if cells['latches']:raise ValueError('unexpected inferred latch')
    metrics=timing((syn/'timing.rpt').read_text())
    return dict(label=manifest['label'],area=area,sequential_area_um2=cells['sequential_area_um2'],
                sequential_count=cells['sequential_count'],timing=metrics,source=manifest,
                libraries=inputs['library_sha256'],evidence={str(p.relative_to(folder)):sha(p) for p in
                    (syn/'status.json',syn/'tool_exit.json',syn/'area.json',syn/'timing.rpt',syn/'config.tcl',
                     results/'complete.json',results/'inputs.json',results/'cells.json')})


def cycles(folder,physical):
    folder=Path(folder);seal=read(folder/'seal.json');meta=read(folder/'holdout/summary.json')
    if seal['memory']!='ra1shd' or meta['status']!='pass' or meta['seal_id']!=seal['seal_id']:
        raise ValueError('expected successful ASIC macro numerical reference')
    reference=folder/'holdout/results.jsonl'
    if sha(reference)!=meta['results_sha256']:raise ValueError('reference digest mismatch')
    sources=dict(seal['hashes']['evaluator'])
    for key,path in [('core_override','hardware/npu/rtl/npu_program_core.sv'),
                     ('store_override','hardware/npu/rtl/npu_activation_store.sv'),
                     ('shared_override','hardware/npu/rtl/npu_model_store.sv')]:
        if seal.get(key):sources[path]=seal['hashes']['rtl_override'][seal[key]]
    for path,digest in physical['source']['files'].items():
        if path.endswith(('.sv','.vh')) and sources.get(path)!=digest:
            raise ValueError('RTL cycle/PPA source mismatch: '+path)
    rows=[json.loads(line) for line in reference.read_text().splitlines()]
    # One equal-weight observation per released network; the first (cold) run.
    selected={r['id']:r['cycles'][0] for r in rows if r['id'].startswith('packaged_')}
    if len(selected)!=7 or any(c<=0 for c in selected.values()):raise ValueError('expected seven released networks')
    return selected


def classify(cycle_speedup,period_ratio,std_delta,seq_delta):
    """Predeclared conservative policy; reject includes insufficient evidence.

    Reject >25% sequential or standard-cell area growth, or a >1% projected
    throughput loss. A <=1% benefit is below the acceptance margin. Larger cycle
    gains with smaller timing penalties get one timing repair opportunity.
    """
    net=cycle_speedup/period_ratio
    if max(std_delta,seq_delta)>.25:return 'reject','area growth exceeds 25% screening budget'
    if net<.99:return 'reject','period penalty exceeds cycle gain by more than 1%'
    if net>1.01 and std_delta<=.10 and seq_delta<=.15:
        return 'direct_net_gain','projected throughput gain >1%; area within screening budget'
    if cycle_speedup>1.01 and period_ratio>1:
        return 'timing_rework','cycle gain >1%, but timing/area margin needs a repair iteration'
    return 'reject','gain below acceptance margin or area cost not justified'


def compare(bundles,references,extra=()):
    labels=('baseline','slot_reuse','cache_128','cache_256',*extra)
    physical={name:synthesis(Path(bundles)/name) for name in labels}
    measured={name:cycles(Path(references)/name,physical[name]) for name in labels}
    baseline=physical['baseline'];rows=[]
    for name in labels:
        target=physical[name]
        if target['libraries']!=baseline['libraries']:raise ValueError('library mismatch')
        changed=[p for p,h in target['source']['files'].items() if baseline['source']['files'].get(p)!=h]
        allowed={'hardware/npu/rtl/npu_program_core.sv','hardware/npu/rtl/npu_activation_store.sv','hardware/npu/rtl/npu_model_store.sv'}
        if set(changed)-allowed:raise ValueError('non-candidate synthesis input changed')
        if measured[name].keys()!=measured['baseline'].keys():raise ValueError('network sets differ')
        speedups={case:measured['baseline'][case]/value for case,value in measured[name].items()}
        speed=math.exp(sum(map(math.log,speedups.values()))/len(speedups))
        ratio=target['timing']['period_proxy_ns']/baseline['timing']['period_proxy_ns']
        std=target['area']['standard_cell_area_um2']/baseline['area']['standard_cell_area_um2']-1
        seq=target['sequential_area_um2']/baseline['sequential_area_um2']-1
        category,reason=('baseline','reference') if name=='baseline' else classify(speed,ratio,std,seq)
        if name!='baseline' and target['timing']['setup_slack_ns']<0:
            category,reason='reject','fails the fixed 20 ns synthesis clock constraint'
        rows.append(dict(label=name,cycles=measured[name],network_speedups=speedups,cycle_speedup=speed,
            period_ratio=ratio,projected_throughput_speedup=speed/ratio,
            data_path_delta=target['timing']['data_path_ns']/baseline['timing']['data_path_ns']-1,
            fixed_20ns_clock_speedup=speed,meets_20ns_clock=target['timing']['setup_slack_ns']>=0,
            projected_throughput_per_std_area=speed/ratio/(1+std),
            standard_cell_area_delta=std,sequential_area_delta=seq,
            total_area_delta=target['area']['total_area_um2']/baseline['area']['total_area_um2']-1,
            category=category,reason=reason,physical=target))
    return dict(status='screened',memory='ra1shd',networks='seven public released networks, cold run, equal weight',
        timing_scope='Genus TT synthesis estimate; minimum-period proxy = 20 ns - worst setup slack; not routed Fmax',
        power='not measured; area is not a power estimate',
        debug='unconnected experimental observer registers may be optimized away; instrumentation cost excluded',
        release_gate='full regression required; FPGA deferred by user; synthesis screening is not physical signoff',
        rows=rows)


def plot(report,path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    colors={'baseline':'#666666','direct_net_gain':'#198754','timing_rework':'#d68a00','reject':'#c64242'}
    fig,axes=plt.subplots(1,2,figsize=(11,4.8))
    offsets={'baseline':(-5,-17),'slot_reuse':(7,10),'cache_128':(7,-17),'cache_128_regbase':(7,12)}
    for row in report['rows']:
        x=(row['cycle_speedup']-1)*100
        for ax,y in zip(axes,[(row['period_ratio']-1)*100,row['standard_cell_area_delta']*100]):
            ax.scatter(x,y,c=colors[row['category']],s=65,zorder=3)
            ax.annotate(row['label'],(x,y),xytext=offsets.get(row['label'],(7,9)),
                textcoords='offset points',fontsize=9,arrowprops=dict(arrowstyle='-',color='#aaaaaa',lw=.5))
    axes[0].set_ylabel('Minimum-period proxy increase (%)')
    axes[1].set_ylabel('Standard-cell area increase (%)')
    for ax in axes:
        ax.set_xlabel('Cycle speedup - 1 (%)');ax.axhline(0,color='#bbbbbb',lw=.8);ax.grid(alpha=.2);ax.margins(.25)
    xmax=max((r['cycle_speedup']-1)*100 for r in report['rows'])
    axes[0].plot([0,xmax],[0,xmax],ls='--',color='#777777',lw=.8,label='Equal projected throughput')
    axes[0].legend(loc='best',fontsize=8)
    fig.suptitle('Sim2RTL: matched ASIC RTL cycles and Genus synthesis')
    present={r['category'] for r in report['rows']}
    handles=[Line2D([0],[0],marker='o',color='none',markerfacecolor=color,label=label.replace('_',' '))
             for label,color in colors.items() if label in present]
    fig.legend(handles=handles,loc='lower center',bbox_to_anchor=(.5,.035),ncol=len(handles),frameon=False,fontsize=9)
    fig.text(.5,.012,'7 public networks, cold run. TT synthesis estimate; minimum-period proxy = 20 ns - WNS. No routed Fmax or power claim.',ha='center',fontsize=8)
    fig.tight_layout(rect=(0,.12,1,1));fig.savefig(path,dpi=180);plt.close(fig)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--bundles',type=Path,required=True)
    p.add_argument('--references',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--extra',default='',help='additional repair variant labels in the bundles/reference directories')
    a=p.parse_args()
    if a.output.exists():p.error('output must be new')
    result=compare(a.bundles,a.references,extra=tuple(filter(None,a.extra.split(','))));a.output.mkdir(parents=True)
    (a.output/'summary.json').write_text(json.dumps(result,indent=2)+'\n');plot(result,a.output/'ppa.png')
    print(json.dumps([{k:r[k] for k in ('label','cycle_speedup','projected_throughput_speedup','category')} for r in result['rows']],indent=2))
