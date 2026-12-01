"""Offline proposal-worker boundary, separate from the trusted evaluator.

A Python proposal program can read RTL, training inputs/results and aggregate
selection feedback, and edit only candidate/*.py. It cannot read the controller
checkout, validation/holdout inputs, credentials or reference files. No network
or child processes are permitted. This does not sandbox the controlling Codex
session, and is not an LLM API integration.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from rtl2sim_sandbox import candidate_sources,policy


RUNNER='''import resource, runpy
resource.setrlimit(resource.RLIMIT_CPU,(25,25))
resource.setrlimit(resource.RLIMIT_FSIZE,(2000000,2000000))
runpy.run_path("proposal.py",run_name="__main__")
'''


def propose(program,sources,*,rtl,training,feedback,timeout=30):
    """Arguments are already selected by the controller; never pass hidden data.

    rtl/training are name -> bytes mappings. Worker cwd contains candidate/,
    input/rtl/, input/train/, and input/feedback.json. The caller freezes and
    evaluates the returned source bytes in a different sandbox.
    """
    if sys.platform!='darwin' or not Path('/usr/bin/sandbox-exec').is_file():
        raise RuntimeError('sandbox-exec required; refusing unsandboxed proposal')
    with tempfile.TemporaryDirectory(prefix='rtl2sim-proposer-') as temporary:
        root=Path(temporary).resolve();candidate=root/'candidate';candidate.mkdir()
        for name,data in sources.items():
            if Path(name).name!=name or not name.endswith('.py'):raise ValueError('unsafe candidate path')
            (candidate/name).write_bytes(data)
        for group,files in [('rtl',rtl),('train',training)]:
            directory=root/'input'/group;directory.mkdir(parents=True)
            for name,data in files.items():
                relative=Path(name)
                if relative.is_absolute() or '..' in relative.parts:raise ValueError('unsafe input path')
                path=directory/relative;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)
        (root/'input/feedback.json').write_text(json.dumps(feedback)+'\n')
        (root/'proposal.py').write_bytes(program)
        (root/'runner.py').write_text(RUNNER)
        permissions=policy(root)+'(allow file-write* (subpath '+json.dumps(str(candidate))+'))\n'
        (root/'policy.sb').write_text(permissions)
        proc=subprocess.run(['/usr/bin/sandbox-exec','-f',str(root/'policy.sb'),str(Path(sys.executable).resolve()),
            '-I','-S',str(root/'runner.py')],cwd=root,env={'LANG':'C'},capture_output=True,text=True,
            timeout=timeout,check=True)
        if len(proc.stdout)>1_000_000:raise ValueError('proposal output too large')
        return candidate_sources(candidate),proc.stdout


def training_inputs(suite,reference):
    """Export only rows explicitly assigned to train; fail on mismatched receipts."""
    import rtl2sim_collect as collector
    suite=Path(suite);reference=Path(reference)
    manifest=json.loads((suite/'suite.json').read_text());collector.validate_splits(manifest)
    meta=json.loads((reference/'train/summary.json').read_text())
    result_path=reference/'train/results.jsonl'
    if meta['status']!='pass' or collector.digest(result_path)!=meta['results_sha256']:
        raise ValueError('invalid training receipt')
    cases={row['id']:row for row in manifest['cases'] if row['split']=='train'}
    rows=[json.loads(line) for line in result_path.read_text().splitlines()]
    if {row['id'] for row in rows}!=cases.keys():raise ValueError('training case set mismatch')
    files={}
    for case in cases.values():
        for name in ('case.json','manifest.json','model.bin'):
            key=case['directory']+'/'+name;files[key]=(suite/key).read_bytes()
    # Remove absolute/log paths from visible references. Only measured fields
    # needed for model development cross this boundary.
    visible=[{key:row[key] for key in ('id','cycles','performance')} for row in rows]
    files['rtl_results.json']=json.dumps(visible).encode()
    return files
