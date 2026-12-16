"""No dataset needed. Replay host-generated commands on the actual dual-SRAM RTL."""
from pathlib import Path
import struct
import tempfile
import unittest

from test_resident_activations import ChainRecorder, Npu, Op, encode_tensor, reference, run
from two_stage import RESTORE, STAGE, STAGE_SIGNATURE, TwoStage, compile_stages


def graphs():
    # The input and the handoff have different bytes. A round trip through
    # the original input, or scratch at the deep input, gives wrong logits.
    first = dict(input=dict(name='x', shape=[1, 1, 8], dtype='i4'), nodes=[
        dict(op='FC', input='x', output='raw', channels=8, weight_dtype='t2',
             weights=[[int(j == 7 - i) for j in range(8)] for i in range(8)]),
        dict(op='Requant', input='raw', output='h', multiplier=16384, shift=1),
        dict(op='FC', input='h', output='head', channels=2,
             weights=[[1] + [0]*7, [0, 1] + [0]*6]),
        dict(op='Exit', input='head', output='out', threshold=3, mode='margin', exit_id=9)])
    second = dict(input=dict(name='h', shape=[1, 1, 8], dtype='i4'), nodes=[
        dict(op='FC', input='h', output='out', channels=2,
             weights=[[3, 2, 1, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 1, 2, 3]], bias=[5, -1])])
    return first, second


class Recorder(ChainRecorder):
    def __init__(self):
        super().__init__()
        self.regs[STAGE] = STAGE_SIGNATURE
        self.outputs = []

    def exchange(self, op, addr=0, data=0):
        if op == Op.START:
            self.regs[0x70], expected = self.outputs.pop(0)
            for i, b in enumerate(encode_tensor(expected, 'i32')):
                self.memory[self.regs[0x20] + i] = b
        return super().exchange(op, addr, data)


class StagedTest(unittest.TestCase):
    def test_graph_contract(self):
        a, b = graphs()
        b['input']['dtype'] = 'u4'
        with self.assertRaisesRegex(ValueError, 'handoff'):
            compile_stages(a, b)
        a, b = graphs()
        a['nodes'][-1]['mode'] = 'always'
        with self.assertRaisesRegex(ValueError, 'terminal'):
            compile_stages(a, b)
        a, b = graphs()
        # Both fit individually. Combined, the images leave too little validation scratch.
        # 123/126 ReLUs fill the images without increasing activation size.
        for graph, total in ((a, 127), (b, 127)):
            while len(graph['nodes']) < total:
                name = 'pad' + str(len(graph['nodes']))
                graph['nodes'].insert(0, dict(op='ReLU', input=graph['input']['name'], output=name))
                graph['nodes'][1]['input'] = name
        with self.assertRaisesRegex(ValueError, 'overlap the two model images'):
            compile_stages(a, b)

    def test_session_invalidated(self):
        tr = Recorder()
        npu = Npu(tr)
        pair = compile_stages(*graphs())
        tr.regs[STAGE] = 0
        with self.assertRaises(RuntimeError):
            TwoStage(npu, pair)
        self.assertFalse(any(int(row.split()[0], 16) == Op.MODEL_BEGIN for row in tr.rows))
        tr.regs[STAGE] = STAGE_SIGNATURE
        session = TwoStage(npu, pair)
        npu.command(Op.RESET)
        with self.assertRaisesRegex(RuntimeError, 'invalidated'):
            session.infer(bytes(4))

    def test_status_mismatch_stops_before_upload(self):
        tr = Recorder()
        session = TwoStage(Npu(tr), compile_stages(*graphs()))
        tr.outputs = [(0, [7, 0])]
        start = len(tr.rows)
        with self.assertRaisesRegex(RuntimeError, 'EXIT_STATUS'):
            session.infer(bytes(4))
        self.assertFalse(any(int(row.split()[0], 16) == Op.MODEL_BEGIN for row in tr.rows[start:]))
        with self.assertRaisesRegex(RuntimeError, 'invalidated'):
            session.infer(bytes(4))

    def trace(self):
        a, b = graphs()
        pair = compile_stages(a, b)
        tr = Recorder()
        npu = Npu(tr)
        session = TwoStage(npu, pair)
        size = len(pair.shallow.image)
        for left, right in [(6, 1), (3, 3), (1, 3), (1, 4), (2, 1), (7, 0)]:
            frame = [1, 2, -3, 4, 5, 6, right, left]
            ref = reference(a, frame)
            decision = ref['__exit__']
            early = abs(left - right) >= 3
            expected = ref['head'] if early else reference(b, ref['h'])['out']
            status = (0x80090200 | decision['top1']) if early else 0
            tr.outputs = [(status, ref['head'])] + ([] if early else [(0, expected)])
            start = len(tr.rows)
            result = session.infer(encode_tensor(frame, 'i4'))
            self.assertEqual((result.output, result.early, result.margin),
                             (encode_tensor(expected, 'i32'), early, abs(left - right)))
            commands = [tuple(int(x, 16) for x in row.split()[:3]) for row in tr.rows[start:]]
            writes = [addr for op, addr, _ in commands if op in (Op.WRITE, 0x80)]
            self.assertFalse(any(0x10000 <= addr < 0x12000 for addr in writes))
            self.assertEqual(sum(0x20000 <= addr < 0x24000 for addr in writes), 1)
            self.assertEqual(sum(0x30000 <= addr < 0x34000 for addr in writes) * 4,
                             0 if early else len(session.words) * 4)
            self.assertEqual(result.model_payload_bytes, 0 if early else len(session.words) * 4)
            self.assertEqual(sum(op == Op.START for op, _, _ in commands), 1 if early else 2)
            # Audit readback is outside the inference accounting.
            for off, (word,) in enumerate(struct.iter_unpack('<I', pair.shallow.image)):
                tr.raw(Op.READ, 0x24000 - size + 4*off, mask=0xffffffff, value=word)
        tr.raw(Op.WRITE, STAGE, size, error=5)
        tr.raw(Op.MODEL_BEGIN)
        for addr, val in session.deep_config[:-1]:
            tr.raw(Op.WRITE, addr, val)
        tr.raw(Op.WRITE, STAGE, size + 4, error=8)
        tr.raw(Op.WRITE, STAGE, RESTORE | size, error=8)
        # Fits an ordinary load, but its validation scratch would corrupt the pin.
        tr.raw(Op.WRITE, 0x78, 16384 - len(pair.deep.image) - 8)
        tr.raw(Op.WRITE, STAGE, size)
        tr.raw(Op.WRITE, 0x10, 64, error=5)
        tr.raw(Op.WRITE, 0x10000, 1, error=6)
        tr.raw(Op.WRITE, 0x30000, 1, error=6)
        tr.raw(Op.MODEL_COMMIT, error=7)
        tr.raw(Op.MODEL_BEGIN)
        tr.raw(Op.WRITE, STAGE, RESTORE | size, error=5)
        tr.raw(Op.RESET)
        tr.raw(Op.MODEL_BEGIN)
        tr.raw(Op.WRITE, STAGE, RESTORE | size, error=5)
        # Even after a valid load below the pin, descriptors cannot address
        # either the protected weights as parameters or the reserved activation tail.
        for word, bad_value in [(7, len(pair.deep.image)), (1, 16384 - size - len(pair.deep.image))]:
            npu.load_model(pair.shallow, rice=False)
            tr.raw(Op.MODEL_BEGIN)
            for reg, value in session.deep_config:
                tr.raw(Op.WRITE, reg, value)
            invalid = bytearray(pair.deep.image)
            struct.pack_into('<I', invalid, word * 4, bad_value)
            for i, (value,) in enumerate(struct.iter_unpack('<I', invalid)):
                tr.raw(Op.WRITE, 0x10000 + i*4, value)
            tr.raw(Op.MODEL_COMMIT, error=20)
            tr.raw(Op.START, error=5)
        return tr.rows

    def test_rtl(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            trace = path / 'trace.txt'
            trace.write_text('\n'.join(self.trace()) + '\n')
            macro = ['-DNPU_USE_RA1SHD_ACTIVATION', '-DNPU_USE_RA1SHD_MODEL',
                     'hardware/npu/tb/ra1shd_functional_model.sv']
            for options in ([], macro):
                with self.subTest(macro=bool(options)):
                    run(['iverilog', '-g2012', '-s', 'tb_npu_program', '-o', path/'sim',
                         '-f', 'hardware/soc/sim/filelists/chipdesign_nocpu.f', *options,
                         'hardware/soc/sim/tb/tb_npu_program.sv'], path/'build.log')
                    out = run(['vvp', path/'sim', '+TRACE=' + str(trace)], path/'run.log')
                    self.assertIn('PASS program', out)


if __name__ == '__main__':
    unittest.main()
