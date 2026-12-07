#!/usr/bin/env python3
"""Check ABI 6.1 on a programmed EGo1 through its dedicated FT232H TAP."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from hardware.npu.scripts.test_resident_activations import residual_block_chain
from hardware.npu.scripts.test_abi6_early_exit import write_run_input
from nocpu_jtag import Npu, Op, create_transport
from npu_program import compile_model, encode_tensor, reference


def check_resident(npu, rice, resident, size):
    model, frame, jobs = residual_block_chain(seed=11 if size == 8 else 23, h=size, w=size)
    expected = reference(model, frame)
    checked = {'x': frame}
    rows = []
    npu.command(Op.RESET)
    for i, job in enumerate(jobs):
        spec = job['model']
        package = compile_model(spec, placement=job['placement'], persist=job.get('persist', ()))
        manifest = package.manifest
        tensors = manifest['tensors']
        load = npu.load_model(package, rice=rice)
        if load['rice_used'] != rice:
            raise AssertionError(f'job {i}: unexpected model load mode {load}')
        inputs = [spec['input']['name'], *(t['name'] for t in spec.get('resident', ()))]
        writes = [(tensors[name]['base'] - manifest['input_base'],
                   encode_tensor(checked[name], tensors[name]['dtype']))
                  for name in (job['writes'] if resident else inputs)]
        name, = job['check']
        golden = encode_tensor(expected[name], tensors[name]['dtype'])
        actual, = npu.run_resident(writes, [(tensors[name]['base'], len(golden))])
        if actual != golden:
            raise AssertionError(f'{size}x{size} rice={rice} resident={resident} job {i}: {name} differs')
        checked[name] = expected[name]
        rows.append({'job': i, **load, 'activation_write_bytes': sum((len(data) + 3) // 4 * 4 for _, data in writes),
                     'tensor': name, 'checked_bytes': len(actual), 'output_sha256': hashlib.sha256(actual).hexdigest(),
                     'cycles': npu.read(0x38)})
    return {'size': size, 'rice': rice, 'resident': resident, 'jobs': rows}


def check_exit(npu):
    head = [[int(i // 2 == j) for i in range(8)] for j in range(4)]
    model = {'input': {'name': 'x', 'shape': [1, 1, 8]}, 'nodes': [
        {'op': 'FC', 'input': 'x', 'output': 'early', 'channels': 4, 'weight_dtype': 't2', 'weights': head},
        {'op': 'Exit', 'input': 'early', 'output': 'decision', 'mode': 'margin', 'threshold': 8, 'exit_id': 3},
        {'op': 'FC', 'input': 'x', 'output': 'late', 'channels': 4, 'weight_dtype': 'i2',
         'weights': [[-2 * w for w in row] for row in reversed(head)]},
    ]}
    npu.command(Op.RESET)
    package = compile_model(model)
    npu.load_model(package, rice=False)
    rows = []
    for frame, taken in (([6, 6, 0, 0, 0, 0, 0, 0], True), ([2, 2, 1, 1, 0, 0, 0, 0], False)):
        expected = reference(model, frame)
        trace = []
        write_run_input(trace, package, frame, expected['early' if taken else 'late'],
                        {'taken': taken, 'exit_id': 3, 'top1': 0, 'margin': 12})
        readings = {}
        for line in trace:
            op, addr, data, error, mask, value = (int(word, 16) for word in line.split())
            if error:
                raise AssertionError('unexpected negative test in Early-Exit trace')
            if op == 0xf0:
                deadline = time.monotonic() + 10
                while True:
                    status = npu.read(4)
                    if status & 0x40:
                        raise RuntimeError(f'Early-Exit job faulted: {npu.read(8)}')
                    if status & 8:
                        break
                    if time.monotonic() >= deadline:
                        raise TimeoutError('Early-Exit job did not complete')
                    time.sleep(0.001)
                continue
            actual = npu.command(Op(op), addr, data)
            if mask and actual & mask != value:
                raise AssertionError(f'Early-Exit taken={taken} addr={addr:#x}: {actual:#x} != {value:#x}')
            if op == Op.READ:
                readings[f'{addr:#x}'] = actual
        rows.append({'taken': taken, 'expected_output': expected['early' if taken else 'late'], 'reads': readings})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ftdi-url', required=True)
    parser.add_argument('--sys-clk-mhz', type=float, default=50)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = {'commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
              'ftdi_url': args.ftdi_url, 'sys_clk_mhz': args.sys_clk_mhz, 'passed': False, 'resident_matrix': []}
    close = None
    try:
        transport, close = create_transport('mpsse', ftdi_url=args.ftdi_url, tck_khz=1000,
                                            sys_clk_mhz=args.sys_clk_mhz)
        tap_idcode = transport.read_idcode()
        transport.irscan(0x12)
        npu = Npu(transport)
        report.update(tck_hz=transport.frequency, tap_idcode=tap_idcode, abi=npu.read(0),
                      features=npu.features(), array=npu.read(0x58))
        if report['features'] & 3 != 3:
            raise AssertionError(f'Rice and residency required, got {report["features"]:#x}')
        for rice, resident, size in ((False, False, 8), (False, True, 8), (True, False, 8), (True, True, 8), (True, True, 16)):
            report['resident_matrix'].append(check_resident(npu, rice, resident, size))
            print(f'PASS {size}x{size} Rice={rice} resident={resident}', flush=True)
        report['early_exit_w2'] = check_exit(npu)
        print('PASS INT2 and ternary with Early-Exit taken and not taken', flush=True)
        report['passed'] = True
    except Exception as exc:
        report['error'] = repr(exc)
        raise
    finally:
        if close is not None:
            close()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
