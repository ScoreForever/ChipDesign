"""Read-only candidate execution on macOS; fails closed on other platforms.

The candidate sees its Python snapshot and one binary package. RTL references,
logical test sources, evaluator code, network and file writes are not allowed.
This contains the simulation process, not an external coding agent or the user
who controls this evaluator. Keep controller outputs outside that agent's mount.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile


RUNNER = '''import json, resource, sys
from pathlib import Path
from types import SimpleNamespace
resource.setrlimit(resource.RLIMIT_CPU, (25, 25))
sys.path.insert(0, str(Path(__file__).parent))
from npu_cycles import simulate, simulate_baseline
p = Path(__file__).parent / "input"
package = SimpleNamespace(image=(p/"model.bin").read_bytes(), manifest=json.loads((p/"manifest.json").read_text()))
run = simulate if sys.argv[2] == "cycle" else simulate_baseline
print(json.dumps(run(package, memory=sys.argv[1])))
'''


def candidate_sources(directory):
    directory = Path(directory).resolve()
    paths = sorted(directory.glob('*.py'))
    if not paths or not (directory/'__init__.py').is_file():
        raise ValueError('candidate must be a npu_cycles package directory')
    if any(p.is_symlink() or p.stat().st_size > 2_000_000 for p in paths):
        raise ValueError('candidate sources must be regular small Python files')
    return {p.name: p.read_bytes() for p in paths}


def source_identity(sources):
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in sources.items()}
    return dict(sha256=hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(), files=hashes)


def policy(directory):
    executable = str(Path(sys.executable).resolve())
    lines = ['(version 1)', '(deny default)',
             '(allow process-exec (literal '+json.dumps(executable)+'))',
             '(allow sysctl-read)', '(allow file-read-metadata)']
    # macOS dyld requires reading the root directory itself. This is literal /,
    # never subpath / (which would silently expose all reference files).
    lines.append('(allow file-read* (literal "/") (literal "/dev/urandom") '
                 '(literal "/dev/random") (literal "/dev/null"))')
    for path in (Path(sys.base_prefix).resolve(), Path(directory).resolve(), '/System', '/usr/lib'):
        lines.append('(allow file-read* (subpath '+json.dumps(str(path))+'))')
    return '\n'.join(lines)+'\n'


def run_candidate(sources, package, *, memory='fpga_mem', engine='cycle', timeout=30):
    if sys.platform != 'darwin' or not Path('/usr/bin/sandbox-exec').is_file():
        raise RuntimeError('macOS sandbox-exec required; refusing unsandboxed candidate execution')
    if memory not in ('fpga_mem', 'behavioral', 'ra1shd') or engine not in ('cycle', 'baseline'):
        raise ValueError('unsupported candidate target/engine')
    with tempfile.TemporaryDirectory(prefix='rtl2sim-candidate-') as temporary:
        root = Path(temporary).resolve()
        (root/'npu_cycles').mkdir(); (root/'input').mkdir()
        for name, contents in sources.items():
            if Path(name).name != name or not name.endswith('.py'):
                raise ValueError('unsafe candidate source path')
            (root/'npu_cycles'/name).write_bytes(contents)
        # Only the binary and manifest travel across the boundary: no logical
        # model/case.json, frame, RTL cycles, labels or reference counter values.
        for name in ('model.bin', 'manifest.json'):
            (root/'input'/name).write_bytes((Path(package)/name).read_bytes())
        (root/'runner.py').write_text(RUNNER)
        (root/'policy.sb').write_text(policy(root))
        proc = subprocess.run(['/usr/bin/sandbox-exec', '-f', str(root/'policy.sb'),
            str(Path(sys.executable).resolve()), '-I', '-S', str(root/'runner.py'), memory, engine],
            cwd=root, env={'LANG': 'C'}, capture_output=True, text=True, timeout=timeout, check=True)
        if len(proc.stdout) > 8_000_000:
            raise ValueError('candidate result exceeds JSON limit')
        return json.loads(proc.stdout)
