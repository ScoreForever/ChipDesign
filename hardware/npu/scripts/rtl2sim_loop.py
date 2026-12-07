#!/usr/bin/env python3
"""Serial candidate selection with frozen snapshots and a verifiable JSONL ledger.

The coding agent proposes a npu_cycles directory, then the controller invokes
record. Training details are returned; validation selects parents by aggregate
score. Audit evaluates a frozen selected candidate on holdout exactly once.
This driver does not itself invoke a paid model or grant a coding agent access
to the controller directory. Public repository fixtures are not secret tests.
"""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re
import time

from rtl2sim_compare import evaluate, ROOT
from rtl2sim_sandbox import candidate_sources, source_identity


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def write_json(path,value):
    Path(path).write_text(json.dumps(value,indent=2,ensure_ascii=False)+'\n')


def read_ledger(path):
    records=[];previous=None
    if Path(path).exists():
        for line in Path(path).read_text().splitlines():
            row=json.loads(line);body={k:v for k,v in row.items() if k!='hash'}
            if body['previous']!=previous or digest(body)!=row['hash']:
                raise ValueError('ledger hash chain mismatch')
            previous=row['hash'];records.append(row)
    return records


def append(path,records,body):
    row=dict(body,previous=records[-1]['hash'] if records else None)
    row['hash']=digest(row)
    with Path(path).open('a') as stream:stream.write(json.dumps(row,sort_keys=True)+'\n')
    return row


def best(records):
    candidates=[r for r in records if r['kind']=='candidate' and r['status']=='pass'
                and r['validation']['complete_counter_runs']==r['validation']['count']]
    if not candidates:return None
    versions={'search_geomean_ratio' in r['validation'] for r in candidates}
    if len(versions)>1:raise ValueError('mixed selection metrics; use a fresh experiment')
    # Do not let an aggregate score displace a candidate that passes every case
    # with one that still has a >3% outlier. Raw errors remain the acceptance gate.
    passing=[r for r in candidates if r['validation']['max_error']<.03]
    eligible=passing or candidates
    if True in versions:
        # min() keeps the earlier parent when all differences fall in the 1%
        # deadband. A raw-error tie-break would silently undo the deadband.
        return min(eligible,key=lambda r:(r['validation']['search_geomean_ratio'],r['validation']['search_max_error']))
    return min(eligible,key=lambda r:(r['validation']['geomean_ratio'],r['validation']['max_error']))


def reference_identity(suite,reference_root,memory):
    paths=[Path(suite)/'suite.json']
    for case in json.loads(paths[0].read_text())['cases']:
        paths.extend(Path(suite)/case['directory']/name for name in ('model.bin','manifest.json','case.json'))
    paths += [Path(reference_root)/s/name for s in ('train','validation','holdout') for name in ('summary.json','results.jsonl')]
    return dict(memory=memory,files={str(p.resolve()):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths})


def record(args,records,identity):
    if any(r['kind']=='holdout' for r in records):
        raise ValueError('experiment closed after holdout; start a new experiment with a fresh hidden suite')
    if not re.fullmatch('[a-zA-Z0-9_-]+',args.name):raise ValueError('invalid candidate name')
    if args.parent and not any(r.get('name')==args.parent and r['kind']=='candidate' for r in records):
        raise ValueError('unknown parent')
    folder=args.experiment/args.name
    folder.mkdir()  # refuse overwriting a candidate or failed attempt
    sources=candidate_sources(args.candidate);snapshot=folder/'npu_cycles';snapshot.mkdir()
    for name,data in sources.items():(snapshot/name).write_bytes(data)
    body=dict(kind='candidate',name=args.name,parent=args.parent,engine=args.engine,
              candidate=source_identity(sources),reference=digest(identity),started=time.time(),status='running',
              controller_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    write_json(folder/'attempt.json',body)
    try:
        train=evaluate(args.suite,args.reference/'train/results.jsonl',memory=args.memory,engine=args.engine,candidate=snapshot)
        write_json(folder/'train.json',train)
        val=evaluate(args.suite,args.reference/'validation/results.jsonl',memory=args.memory,engine=args.engine,candidate=snapshot)
        # Only controller aggregates survive for validation: no per-case deltas
        # or predictions in the feedback that the coding agent receives.
        validation={k:v for k,v in val.items() if k!='rows'}
        write_json(folder/'validation.json',validation)
        if reference_identity(args.suite,args.reference,args.memory)!=identity:
            raise ValueError('reference dataset changed during evaluation')
        body.update(status='pass',train=train['summary'],validation=val['summary'],
                    evaluator_sha256=val['evaluator_sha256'],
                    train_report_sha256=hashlib.sha256((folder/'train.json').read_bytes()).hexdigest())
    except Exception as exc:
        body.update(status='failed',error=type(exc).__name__)
        write_json(folder/'failure.json',dict(error=str(exc)))
        append(args.experiment/'ledger.jsonl',records,body)
        raise
    body['elapsed_seconds']=time.time()-body['started']
    row=append(args.experiment/'ledger.jsonl',records,body)
    selected=best(records+[row])
    feedback=dict(candidate=args.name,train=body['train'],validation=body['validation'],
                  selected_parent=selected['name'] if selected else None,
                  within_3_percent=bool(selected and selected['validation']['max_error']<.03),
                  note='performance gate; not host-sequence cycle-exact certification')
    write_json(folder/'feedback.json',feedback)
    return feedback


def audit(args,records,identity):
    if any(r['kind']=='holdout' for r in records):raise ValueError('holdout already consumed')
    selected=best(records)
    if not selected or selected['validation']['max_error']>=.03:raise ValueError('no candidate passes validation gate')
    folder=args.experiment/selected['name'];sources=candidate_sources(folder/'npu_cycles')
    if source_identity(sources)!=selected['candidate']:raise ValueError('selected snapshot changed')
    # Record consumption first so a crash cannot silently enable repeated probes.
    row=append(args.experiment/'ledger.jsonl',records,dict(kind='holdout',name=selected['name'],
        reference=digest(identity),status='consumed',started=time.time()))
    report=evaluate(args.suite,args.reference/'holdout/results.jsonl',memory=args.memory,
                    engine=selected['engine'],candidate=folder/'npu_cycles')
    if reference_identity(args.suite,args.reference,args.memory)!=identity:
        raise ValueError('reference dataset changed during audit')
    write_json(args.experiment/'holdout.json',report)
    append(args.experiment/'ledger.jsonl',records+[row],dict(kind='audit_result',name=selected['name'],
        reference=digest(identity),status='pass',summary=report['summary'],
        report_sha256=hashlib.sha256((args.experiment/'holdout.json').read_bytes()).hexdigest()))
    return dict(candidate=selected['name'],holdout=report['summary'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=('record','audit'))
    p.add_argument('--experiment',required=True,type=Path)
    p.add_argument('--suite',required=True,type=Path)
    p.add_argument('--reference',required=True,type=Path,help='root with train/validation/holdout results')
    p.add_argument('--memory',choices=('fpga_mem','behavioral','ra1shd'),default='fpga_mem')
    p.add_argument('--candidate',type=Path,default=ROOT/'software/host/npu_cycles')
    p.add_argument('--name');p.add_argument('--parent');p.add_argument('--engine',choices=('cycle','baseline'),default='cycle')
    args=p.parse_args()
    if args.action=='record' and not args.name:p.error('--name is required for record')
    args.experiment=args.experiment.resolve();args.experiment.mkdir(parents=True,exist_ok=True)
    with (args.experiment/'controller.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        records=read_ledger(args.experiment/'ledger.jsonl')
        identity=reference_identity(args.suite,args.reference,args.memory)
        if any(r['reference']!=digest(identity) for r in records):raise ValueError('reference dataset/target changed')
        if not records:write_json(args.experiment/'reference.json',identity)
        result=record(args,records,identity) if args.action=='record' else audit(args,records,identity)
        print(json.dumps(result,indent=2))


if __name__=='__main__':main()
