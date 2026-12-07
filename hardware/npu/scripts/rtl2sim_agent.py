#!/usr/bin/env python3
"""Bounded offline proposal/evaluate/select loop with a sandboxed coding worker.

The supplied Python proposal program runs with train-only inputs and writable
candidate files. The trusted parent owns evaluation, selection, and one final
holdout audit. This is an integration hook, not an LLM-service implementation.
"""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import rtl2sim_collect as collector
from rtl2sim_loop import audit,best,read_ledger,record,reference_identity
from rtl2sim_proposer import propose,training_inputs
from rtl2sim_sandbox import candidate_sources,source_identity
import sim_build


def run(out,*,suite,reference,candidate,program,rounds=3):
    if not 1<=rounds<=3:raise ValueError('proposal budget must be 1..3')
    out=Path(out).resolve();suite=Path(suite).resolve();reference=Path(reference).resolve()
    if out.exists() or not out.is_relative_to(sim_build.ROOT/'build'):raise ValueError('use a new build/ output')
    seal=json.loads((reference/'seal.json').read_text());memory=seal['memory']
    if collector.canonical_hash({k:v for k,v in seal.items() if k!='seal_id'})!=seal['seal_id']:
        raise ValueError('reference seal corrupted')
    for split in ('train','validation','holdout'):
        meta=json.loads((reference/split/'summary.json').read_text())
        if meta['status']!='pass' or meta['seal_id']!=seal['seal_id']:raise ValueError('mixed reference seals')
    substitutions={key:seal.get(field) for field,key in
        [('core_override','hardware/npu/rtl/npu_program_core.sv'),
         ('store_override','hardware/npu/rtl/npu_activation_store.sv'),
         ('shared_override','hardware/npu/rtl/npu_model_store.sv')]}
    rtl={}
    for name in sim_build.sources():
        path=Path(substitutions.get(name) or sim_build.ROOT/name)
        digest=collector.digest(path)
        expected=seal['hashes']['rtl_override'][str(path)] if substitutions.get(name) else seal['hashes']['evaluator'][name]
        if digest!=expected:raise ValueError('target RTL differs from reference: '+name)
        rtl[name]=path.read_bytes()
    training=training_inputs(suite,reference);proposal=Path(program).read_bytes()
    out.mkdir(parents=True);identity=reference_identity(suite,reference,memory)
    collector.write_json(out/'reference.json',identity)
    args=SimpleNamespace(experiment=out,suite=suite,reference=reference,memory=memory,
        candidate=Path(candidate).resolve(),name='iteration0',parent=None,engine='cycle')
    with (out/'controller.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        record(args,[],identity);history=[]
        for index in range(1,rounds+1):
            records=read_ledger(out/'ledger.jsonl');parent=best(records)
            if parent and parent['validation']['max_error']<.03:break
            if not parent:raise RuntimeError('initial candidate cannot execute')
            parent_dir=out/parent['name']
            feedback=dict(train=json.loads((parent_dir/'train.json').read_text()),
                validation=parent['validation'],selected_parent=parent['name'],proposal_round=index)
            sources,stdout=propose(proposal,candidate_sources(parent_dir/'npu_cycles'),
                                   rtl=rtl,training=training,feedback=feedback)
            proposed=out/f'proposal{index}';proposed.mkdir()
            for name,data in sources.items():(proposed/name).write_bytes(data)
            (out/f'proposal{index}.log').write_text(stdout)
            args.candidate=proposed;args.parent=parent['name'];args.name=f'iteration{index}'
            result=record(args,records,identity)
            history.append(dict(round=index,parent=parent['name'],candidate=source_identity(sources),feedback=result))
        selected=best(read_ledger(out/'ledger.jsonl'))
        passed=bool(selected and selected['validation']['max_error']<.03)
        holdout=audit(args,read_ledger(out/'ledger.jsonl'),identity) if passed else None
        result=dict(status='pass' if passed and holdout['holdout']['max_error']<.03 else 'failed',
            proposal_rounds=len(history),history=history,selected=selected['name'] if selected else None,
            holdout=holdout,worker_sha256=hashlib.sha256(proposal).hexdigest(),
            visibility=json.loads((suite/'suite.json').read_text())['visibility'],
            boundary='proposal worker: read RTL/train/aggregate feedback; write candidate only; no network/subprocess',
            limitation='controller session is trusted and unsandboxed; public replay is not blinded research evidence')
        collector.write_json(out/'summary.json',result)
        return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--suite',type=Path,required=True);p.add_argument('--reference',type=Path,required=True)
    p.add_argument('--candidate',type=Path,default=sim_build.ROOT/'software/host/npu_cycles')
    p.add_argument('--proposer',type=Path,required=True);p.add_argument('--rounds',type=int,default=3)
    a=p.parse_args();result=run(a.output,suite=a.suite,reference=a.reference,candidate=a.candidate,program=a.proposer,rounds=a.rounds)
    print(json.dumps(result,indent=2));raise SystemExit(0 if result['status']=='pass' else 1)
