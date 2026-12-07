import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'hardware/npu/scripts'))
from rtl2sim_proposer import propose


@unittest.skipUnless(sys.platform=='darwin','requires macOS sandbox-exec')
class ProposerBoundaryTests(unittest.TestCase):
    def test_worker_can_edit_candidate_but_not_read_hidden_or_change_evaluator(self):
        with tempfile.TemporaryDirectory() as temporary,socket.socket() as listener:
            listener.bind(('127.0.0.1',0));listener.listen(1)
            address=listener.getsockname()
            hidden=Path(temporary)/'validation.json';hidden.write_text('secret-reference')
            program=('from pathlib import Path\nimport json,os,socket\n'
                'denied=[]\n'
                'actions=[lambda:Path('+repr(str(hidden))+').read_text(),\n'
                ' lambda:Path('+repr(str(hidden))+').write_text("tampered"),\n'
                ' lambda:Path("input/train/rtl_results.json").write_text("tampered"),\n'
                ' lambda:os.fork(),lambda:socket.create_connection('+repr(address)+',timeout=1)]\n'
                'for action in actions:\n'
                ' try:action();denied.append(False)\n'
                ' except PermissionError:denied.append(True)\n'
                'assert Path("input/rtl/core.sv").read_text()=="LQ=1"\n'
                'Path("candidate/__init__.py").write_text("LQ=1\\n")\n'
                'print(json.dumps(denied))\n').encode()
            sources,stdout=propose(program,{'__init__.py':b'LQ=3\n'},rtl={'core.sv':b'LQ=1'},
                training={'rtl_results.json':b'[]'},feedback={'validation':{'max_error':.2}})
            self.assertEqual(sources['__init__.py'],b'LQ=1\n')
            self.assertEqual(json.loads(stdout),[True]*5)
            self.assertEqual(hidden.read_text(),'secret-reference')

    def test_path_escape_is_rejected_before_worker_runs(self):
        with self.assertRaises(ValueError):
            propose(b'',{'__init__.py':b''},rtl={'../hidden':b''},training={},feedback={})


if __name__=='__main__':unittest.main()
