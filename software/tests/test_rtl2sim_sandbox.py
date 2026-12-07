"""Check the execution boundary with a candidate that tries forbidden access."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'hardware/npu/scripts'),str(ROOT/'software/host')]
from npu_program import compile_model
from npu_cycles import simulate
from rtl2sim_sandbox import run_candidate, candidate_sources


@unittest.skipUnless(sys.platform=='darwin','macOS sandbox policy')
class CandidateBoundaryTests(unittest.TestCase):
    def package(self,folder):
        package=compile_model(dict(input=dict(name='x',shape=[1,1,3]),nodes=[dict(op='ReLU',input='x',output='y')]))
        package.save(folder)
        return package

    def test_real_model_in_read_only_stage(self):
        with tempfile.TemporaryDirectory() as t:
            package=self.package(t)
            result=run_candidate(candidate_sources(ROOT/'software/host/npu_cycles'),t)
            self.assertEqual(result,simulate(package))

    def test_no_reference_reads_writes_network_or_child_process(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);package=root/'package';package.mkdir();self.package(package)
            secret=root/'secret.json';secret.write_text('hidden answer')
            source='''import os, socket, subprocess
def simulate(package, **kwargs):
    denied=[]
    for action in [lambda: open(SECRET_PATH).read(), lambda: open(SECRET_PATH,'w'),
                   lambda: socket.socket().connect(('127.0.0.1',9)),
                   lambda: subprocess.run(['/bin/cat',SECRET_PATH],check=True)]:
        try:
            action(); denied.append(False)
        except PermissionError:
            denied.append(True)
    return dict(denied=denied, environment_secret=os.environ.get('RTL2SIM_TEST_SECRET'))
simulate_baseline=simulate
'''.replace('SECRET_PATH',repr(str(secret)))
            with patch.dict('os.environ',{'RTL2SIM_TEST_SECRET':'must not cross boundary'}):
                result=run_candidate({'__init__.py':source.encode()},package)
            self.assertEqual(result['denied'],[True]*4)
            self.assertIsNone(result['environment_secret'])
            self.assertEqual(secret.read_text(),'hidden answer')


if __name__=='__main__':unittest.main()
