#!/usr/bin/env python3
"""Reproduce one bounded RTL2Sim re-alignment after a real LQ-depth RTL edit.

The automatic proposal is deliberately narrow: translate the changed RTL LQ
constant into the existing token model's request-credit guard. This is a
structural adapter, not a claim of general-purpose autonomous code synthesis.
Production RTL and the released simulator are never edited by this experiment.
"""
import argparse
import difflib
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace

import rtl2sim_collect as collector
from rtl2sim_core_check import check
from rtl2sim_loop import record,audit,reference_identity,read_ledger
from rtl2sim_sandbox import candidate_sources,source_identity

ROOT=collector.ROOT
CORE=ROOT/'hardware/npu/rtl/npu_program_core.sv'


def adapt_credit_guard(sources,rtl):
    declarations=re.findall(r'\blocalparam\s+LQ\s*=\s*(\d+)\s*;',rtl)
    if len(declarations)!=1:raise ValueError('expected one literal LQ declaration')
    depth=int(declarations[0])
    if not 1<=depth<=3:raise ValueError('adapter supports RTL 2-bit queue depths 1..3 only')
    source=sources['core.py'].decode()
    guards=re.findall(r'self\.lout\+self\.lqueue<(\d+)\b',source)
    if len(guards)!=1:raise ValueError('expected one token-model request-credit guard')
    old=int(guards[0])
    if old==depth:raise ValueError('model already matches target credit depth')
    changed=source.replace(f'self.lout+self.lqueue<{old}',f'self.lout+self.lqueue<{depth}',1)
    result=dict(sources);result['core.py']=changed.encode()
    return result,dict(mechanism='outstanding requests plus queued responses bounded by LQ',
        rtl_depth=depth,old_model_depth=old,new_model_depth=depth,
        adaptation='one deterministic structural proposal; no fitted cycle coefficient',
        patch=''.join(difflib.unified_diff(source.splitlines(True),changed.splitlines(True),fromfile='old/core.py',tofile='new/core.py')))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--depth',type=int,choices=(1,2),default=1)
    a=p.parse_args();out=a.output.resolve()
    if out.exists() or not out.is_relative_to(ROOT/'build'):p.error('use a new directory under build/')
    out.mkdir(parents=True);original=CORE.read_text();baseline_hash=collector.digest(CORE)
    if original.count('localparam LQ=3;')!=1:raise ValueError('production target is no longer the expected LQ=3 baseline')
    variant=out/'npu_program_core.sv';variant.write_text(original.replace('localparam LQ=3;',f'localparam LQ={a.depth};'))
    sources=candidate_sources(ROOT/'software/host/npu_cycles');old=out/'old_model';old.mkdir()
    for name,data in sources.items():(old/name).write_bytes(data)
    suite=out/'suite';collector.prepare(suite)
    seal=collector.seal(suite,'fpga_mem',out/'seal.json',variant)
    for split in ('train','validation','holdout'):
        collector.collect(suite,out/'seal.json',split,out/split)
    experiment=out/'loop';experiment.mkdir()
    args=SimpleNamespace(experiment=experiment,suite=suite,reference=out,memory='fpga_mem',
        name='stale_model',parent=None,candidate=old,engine='cycle')
    identity=reference_identity(suite,out,'fpga_mem')
    collector.write_json(experiment/'reference.json',identity)
    stale=record(args,[],identity)
    print('STALE '+json.dumps(stale),flush=True)
    adapted,decision=adapt_credit_guard(sources,variant.read_text())
    new=out/'adapted_model';new.mkdir()
    for name,data in adapted.items():(new/name).write_bytes(data)
    (out/'model.patch').write_text(decision.pop('patch'))
    collector.write_json(out/'adaptation.json',decision)
    args.name='aligned_model';args.parent='stale_model';args.candidate=new
    aligned=record(args,read_ledger(experiment/'ledger.jsonl'),identity)
    if aligned['selected_parent']!='aligned_model' or not aligned['within_3_percent']:
        raise RuntimeError('one-step structural proposal failed validation gate')
    holdout=audit(args,read_ledger(experiment/'ledger.jsonl'),identity)
    # Independent same-initial-state events verify that the repair changed the
    # actual timing mechanism, rather than merely correcting total-cycle bias.
    normalized=check(out/'normalized',only={'long_k','strided','dwconv','residual_add'},
        core_override=variant,candidate=new)
    if not all(r['exact'] for r in normalized):raise RuntimeError('adapted model failed event-level alignment')
    if collector.digest(CORE)!=baseline_hash:raise RuntimeError('production RTL changed')
    report=dict(status='pass',proposal_rounds=1,rtl_before_sha256=baseline_hash,rtl_after_sha256=collector.digest(variant),
        target_seal_id=seal['seal_id'],old_candidate=source_identity(sources),adapted_candidate=source_identity(adapted),
        decision=decision,stale=stale,aligned=aligned,holdout=holdout,normalized=normalized,
        experiment_driver_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        scope='LQ-depth structural adapter only; public suite, not blinded generalization or a generic LLM repair benchmark')
    collector.write_json(out/'summary.json',report)
    print(json.dumps(report,indent=2))


if __name__=='__main__':main()
