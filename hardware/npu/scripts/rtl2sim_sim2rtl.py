#!/usr/bin/env python3
"""Translate screened slot/cache candidates, then check timing and numerical RTL.

Extra counters are explicit debug registers in the experimental RTL and are
read by the normalized testbench. They do not change the 24-counter host ABI;
unconnected debug registers are removed by synthesis, as recorded in the report.
"""
import argparse
import difflib
import hashlib
import json
from pathlib import Path

import rtl2sim_collect as collector
from rtl2sim_compare import evaluate
from rtl2sim_core_check import check
from rtl2sim_features import replace_once
from rtl2sim_sandbox import candidate_sources,source_identity

ROOT=collector.ROOT


def stage(feature,screen,out):
    prediction=json.loads((screen/feature/'prediction.json').read_text())
    if prediction['geomean_speedup']<=1:raise ValueError('candidate has no screened cycle benefit')
    out.mkdir(parents=True);candidate=out/'npu_cycles';candidate.mkdir()
    sources=candidate_sources(screen/feature/'npu_cycles')
    if source_identity(sources)!=prediction['candidate']:raise ValueError('screened model changed')
    core_override=store_override=None
    if feature=='slot_reuse':
        original=(ROOT/'hardware/npu/rtl/npu_program_core.sv').read_text()
        rtl=replace_once(original,'wire slot_available=!last_flag || !reserve_slot || !slot_busy[issue_slot];',
            'wire slot_available=!last_flag || !reserve_slot || !slot_busy[issue_slot] ||\n'
            '        (post_fire && post_last && read_slot==issue_slot);')
        counter='''
    // Dedicated experimental observer; does not change the host counter ABI.
    reg [31:0] rtl2sim_slot_reuse;
    always @(posedge clk) begin
        if(rst || (state==IDLE && run)) rtl2sim_slot_reuse<=0;
        else if(perf_active && issue_fire && last_flag && reserve_slot && slot_busy[issue_slot])
            rtl2sim_slot_reuse<=rtl2sim_slot_reuse+1'b1;
    end
'''
        rtl='`define NPU_RTL2SIM_SLOT_DEBUG\n'+rtl.replace('endmodule',counter+'endmodule',1)
        core_override=out/'npu_program_core.sv';core_override.write_text(rtl)
    elif feature in ('cache_128','cache_256'):
        size=int(feature.split('_')[1]);original=(ROOT/'hardware/npu/rtl/npu_activation_store.sv').read_text()
        rtl=replace_once(original,'CACHE_BYTES=64',f'CACHE_BYTES={size}')
        counter='''
    // Accepted activation requests only; model side reads bypass this cache.
    reg [31:0] rtl2sim_cache_hits,rtl2sim_cache_misses;
    always @(posedge clk) begin
        if(rst) begin rtl2sim_cache_hits<=0;rtl2sim_cache_misses<=0;end
        else if(rf) begin
            if(all_hit)rtl2sim_cache_hits<=rtl2sim_cache_hits+1'b1;
            else rtl2sim_cache_misses<=rtl2sim_cache_misses+1'b1;
        end
    end
'''
        rtl='`define NPU_RTL2SIM_CACHE_DEBUG\n'+rtl.replace('endmodule',counter+'endmodule',1)
        store_override=out/'npu_activation_store.sv';store_override.write_text(rtl)
        memory=sources['memory.py'].decode()
        memory=replace_once(memory,'self.state = self.IDLE',"self.cache_stats=[0,0]\n        self.state = self.IDLE")
        memory=replace_once(memory,'self.side_response = sf',"if rf:self.cache_stats[int(not all_hit)]+=1\n        self.side_response = sf")
        sources['memory.py']=memory.encode()
        core=sources['core.py'].decode()
        core=replace_once(core,'performance=core.counters,operators=',
            "extra_counters=dict(zip(('cache_hits','cache_misses'),core.memory.store.cache_stats)),performance=core.counters,operators=")
        sources['core.py']=core.encode()
    else:raise ValueError('unsupported RTL translation')
    for name,data in sources.items():(candidate/name).write_bytes(data)
    (out/'rtl.patch').write_text(''.join(difflib.unified_diff(original.splitlines(True),rtl.splitlines(True),fromfile='baseline',tofile=feature)))
    return candidate,core_override,store_override


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--screen',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--features',default='slot_reuse,cache_128,cache_256')
    p.add_argument('--memory',choices=('fpga_mem','ra1shd'),default='fpga_mem')
    a=p.parse_args();out=a.output.resolve()
    if out.exists() or not out.is_relative_to(ROOT/'build'):p.error('use a new build/ output')
    out.mkdir(parents=True);suite=out/'suite';collector.prepare(suite);reports=[]
    for feature in a.features.split(','):
        folder=out/feature;candidate,core,store=stage(feature,a.screen.resolve(),folder)
        only={'cnn','strided','dwconv','residual_add'}|{'packaged_'+p.parent.name for p in (ROOT/'software/zoo/pretrained').glob('*/model.json')}
        normalized=check(folder/'normalized',only=only,memory=a.memory,packaged=True,core_override=core,store_override=store,candidate=candidate)
        if not all(r['exact'] for r in normalized):
            collector.write_json(folder/'decision.json',dict(status='KEEP',reason='event-level mismatch needs diagnosis; not release eligible',remaining_rounds=3))
            raise RuntimeError('normalized model/RTL mismatch: '+feature)
        collector.seal(suite,a.memory,folder/'seal.json',core,store)
        # The published real-network set is the initial Sim2RTL numerical gate.
        # Full train/validation and multi-frame tests remain required before merge.
        collector.collect(suite,folder/'seal.json','holdout',folder/'holdout')
        comparison=evaluate(suite,folder/'holdout/results.jsonl',memory=a.memory,candidate=candidate)
        collector.write_json(folder/'comparison.json',comparison)
        if comparison['summary']['max_error']>=.03:raise RuntimeError('host-sequence model error exceeds gate')
        report=dict(feature=feature,status='RTL-pilot-pass',memory=a.memory,candidate=source_identity(candidate_sources(candidate)),
            normalized=normalized,host_sequence=comparison['summary'],
            debug_counter_scope='internal experimental registers observed by TB; no host ABI extension; unconnected observers optimized away in PPA',
            next_gate='full regression and physical comparison before production integration')
        collector.write_json(folder/'summary.json',report);reports.append(report)
        print(json.dumps(dict(feature=feature,status=report['status'],error=comparison['summary']['max_error'])),flush=True)
    collector.write_json(out/'summary.json',dict(status='pilots-passed',features=reports,
        driver_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()))


if __name__=='__main__':main()
