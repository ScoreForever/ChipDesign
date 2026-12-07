#!/usr/bin/env python3
"""Generate controller-only subgraphs after freezing a candidate, then audit once.

The public real-network set remains explicitly public. Fresh synthetic topology
families and seeds are kept under a private controller directory; only aggregate
scores and commitments are exported. This tests an unseen workload sample, not
an independent external research benchmark or isolation from the host owner.
"""
import argparse
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import time
from types import SimpleNamespace

import profile_fuzz
import rtl2sim_collect as collector
from rtl2sim_loop import record,audit,reference_identity,read_ledger
from rtl2sim_sandbox import candidate_sources,source_identity
from npu_cycles import simulate_baseline
from npu_program import compile_model


def run(out,public_suite,candidate):
    out=Path(out).resolve();public_suite=Path(public_suite).resolve()
    if out.exists() or not out.is_relative_to(collector.ROOT/'build'):raise ValueError('use a new build/ output')
    out.mkdir(mode=0o700,parents=True)
    frozen=out/'frozen';frozen.mkdir();sources=candidate_sources(candidate)
    for name,data in sources.items():(frozen/name).write_bytes(data)
    identity=source_identity(sources);freeze_time=time.time()
    # No candidate prediction, RTL timing or error is used to select workloads.
    contract=dict(validation_families=6,fresh_holdout_families=7,min_physical_ops=3,max_physical_ops=24,
        max_tensor_elements=6000,min_service_work=500,max_service_work=20000,max_attempts=3000,
        service_work='Iteration-0 arithmetic issue/post bound; no timing/cache model',
        family_policy='exclude every topology family in the earlier public suite; unique fresh families across splits')
    collector.write_json(out/'precommit.json',dict(candidate=identity,frozen_at=freeze_time,contract=contract,
        generator_sha256=collector.digest(Path(profile_fuzz.__file__)),driver_sha256=collector.digest(__file__)))
    seed=os.urandom(32);(out/'seed.bin').write_bytes(seed);os.chmod(out/'seed.bin',0o600)
    seed_commitment=hashlib.sha256(seed).hexdigest();start=int.from_bytes(seed,'big')
    public=json.loads((public_suite/'suite.json').read_text());collector.validate_splits(public)
    seen={r['family'] for r in public['cases']};cases=[];suite=out/'suite';suite.mkdir()
    # Training stays the original visible 22 cases. Published real models remain
    # in an explicitly public subgroup, so their scores are not called blind.
    public_holdout=[]
    for row in public['cases']:
        if row['split'] not in ('train','holdout'):continue
        shutil.copytree(public_suite/row['directory'],suite/row['directory']);cases.append(row)
        if row['split']=='holdout':public_holdout.append(row['id'])
    fresh=[];attempts=0;rejections={}
    while len(fresh)<13 and attempts<contract['max_attempts']:
        _,_,model,frame,fused=profile_fuzz.generate(start+attempts);attempts+=1
        try:
            options=dict(fuse=fused,schedule='auto');package=compile_model(model,**options)
            group=collector.family(model);manifest=package.manifest
            if group in seen:raise ValueError('topology family previously used')
            if not 3<=manifest['op_count']<=24:raise ValueError('physical operator count outside contract')
            if max(math.prod(t['shape']) for t in manifest['tensors'].values())>6000:
                raise ValueError('tensor element count outside contract')
            if not 500<=simulate_baseline(package)['cycles']<=20000:
                raise ValueError('arithmetic service work outside contract')
        except ValueError as exc:
            reason=str(exc).split(':')[0];rejections[reason]=rejections.get(reason,0)+1;continue
        split='validation' if len(fresh)<6 else 'holdout';name=f'fresh_{len(fresh):02d}'
        folder=suite/name;folder.mkdir();package.save(folder)
        collector.write_json(folder/'case.json',dict(model=model,input=frame,compile=options))
        row=dict(id=name,directory=name,split=split,family=group);cases.append(row);fresh.append(row);seen.add(group)
    if len(fresh)!=13:raise RuntimeError('generation budget exhausted; no performance feedback was used')
    manifest=dict(schema=1,visibility='controller-only fresh synthetic subgraphs plus explicitly public training/released networks',
        candidate_frozen_before_generation=identity,seed_commitment=seed_commitment,contract=contract,
        public_holdout_ids=public_holdout,cases=cases)
    collector.validate_splits(manifest);collector.write_json(suite/'suite.json',manifest)
    collector.write_json(out/'generation.json',dict(attempts=attempts,rejections=rejections))
    collector.seal(suite,'fpga_mem',out/'seal.json',backend='verilator')
    with (out/'collection.log').open('w') as stream,contextlib.redirect_stdout(stream):
        for split in ('train','validation','holdout'):collector.collect(suite,out/'seal.json',split,out/split)
    experiment=out/'loop';experiment.mkdir();reference=reference_identity(suite,out,'fpga_mem')
    collector.write_json(experiment/'reference.json',reference)
    args=SimpleNamespace(experiment=experiment,suite=suite,reference=out,memory='fpga_mem',
        candidate=frozen,name='frozen_before_generation',parent=None,engine='cycle')
    score=record(args,[],reference);holdout=None
    if score['within_3_percent']:holdout=audit(args,read_ledger(experiment/'ledger.jsonl'),reference)
    from rtl2sim_compare import summarize
    subgroups={}
    if holdout:
        details=json.loads((experiment/'holdout.json').read_text())
        for group,private in [('fresh_synthetic',True),('public_real_and_tinycnn',False)]:
            rows=[r for r in details['rows'] if r['id'].startswith('fresh_')==private]
            subgroups[group]=summarize(rows)
    if source_identity(candidate_sources(frozen))!=identity:raise RuntimeError('frozen candidate changed')
    result=dict(status='pass' if holdout and holdout['holdout']['max_error']<.03 else 'failed',
        candidate=identity,frozen_at=freeze_time,seed_commitment=seed_commitment,
        contract=contract,counts={s:sum(r['split']==s for r in cases) for s in ('train','validation','holdout')},
        validation=score['validation'],holdout=subgroups,seal_id=json.loads((out/'seal.json').read_text())['seal_id'],
        generator_attempts=attempts,used_error_feedback_for_generation=False,proposal_rounds_after_freeze=0,
        visibility='new synthetic topology/seed contents not exported; published real networks are not secret',
        limitation='same trusted controller owns generator and evaluator; not an independent external benchmark')
    collector.write_json(out/'summary_public.json',result)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--public-suite',type=Path,required=True)
    p.add_argument('--candidate',type=Path,default=collector.ROOT/'software/host/npu_cycles')
    a=p.parse_args();result=run(a.output,a.public_suite,a.candidate)
    print(json.dumps(result,indent=2));raise SystemExit(0 if result['status']=='pass' else 1)
