"""Verify command segments and transitions back to legacy inference on EGo1."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'hardware/npu/scripts'), str(ROOT / 'software/host')]
from test_command_sequencer import generate
from nocpu_jtag import Npu, Op, create_transport, signed32
from npu_program import encode_tensor
from npu_sequencer import (END, GO, SEQ_CONTROL, SEQ_ID, SEQ_PUSH, WAIT,
                           Sequencer, SequencerFault, cmd, wblk)
from run_fpga_final_bench import MODELS, load_zoo_model


def check(actual, expected, label):
    if actual != expected:
        raise AssertionError(f'{label}: {actual!r} != {expected!r}')


def run_segment(seq, npu, words, jobs, burst=True):
    before = npu.read(0x2c)
    start = time.perf_counter_ns()
    status = seq.run(words, burst=burst)
    run_ns = time.perf_counter_ns() - start
    check((status.done, status.busy, status.faulted, status.error_code,
           status.free_slots, status.word_count),
          (True, False, False, 0, 8, len(words)), 'terminal status')
    expected = (before + jobs) & 0xffffffff
    check(npu.read(0x2c), expected, 'issued jobs')
    check(npu.read(0x30), expected, 'completed jobs')
    check(seq.status(), status, 'sticky completion')
    start = time.perf_counter_ns()
    seq.clear()
    run_ns += time.perf_counter_ns() - start
    return dict(first_id=(before + 1) & 0xffffffff, last_id=expected,
                burst=burst, status=asdict(status), run_and_clear_ns=run_ns)


def fault_checks(seq, npu):
    # Write directly to the FIFO to exercise malformed inputs rejected by the host API.
    cases = {}
    for label, header, code in [('orphan_wait', WAIT, 8), ('missing_address', cmd(Op.WRITE)[0], 10)]:
        npu.write(SEQ_PUSH, header)
        npu.write(SEQ_CONTROL, GO)
        deadline = time.monotonic() + 3
        while (status := seq.status()).busy:
            if time.monotonic() > deadline:
                raise TimeoutError(label)
            time.sleep(0.01)
        check((status.faulted, status.done, status.error_code, status.word_count),
              (True, False, code, 1), label)
        check(seq.status(), status, 'sticky fault')
        cases[label] = asdict(status)
        seq.clear()
    try:
        seq.run([*cmd(Op.START), WAIT, END], burst=True)
    except SequencerFault as exc:
        check((exc.status.error_code, exc.status.word_count), (5, 3), 'START before model')
        cases['start_without_model'] = asdict(exc.status)
    else:
        raise AssertionError('expected START to fail after RESET')
    seq.clear()
    check(seq.run([END]).done, True, 'recovery')
    seq.clear()
    return cases


def check_job_timeout(seq, npu, words):
    # Same watchdog injection as the pin-level regression. The START succeeds,
    # then the sequencer must propagate the failed job observed by WAIT.
    start = words.index(cmd(Op.START)[0])
    check(words[start:start+4], [*cmd(Op.START), WAIT], 'first START boundary')
    program = [*words[:start], *cmd(Op.WRITE, 0x28, 5), *cmd(Op.START), WAIT, END]
    before = npu.read(0x2c)
    try:
        seq.run(program, burst=True)
    except SequencerFault as exc:
        status = exc.status
    else:
        raise AssertionError('job timeout did not reach WAIT')
    check((status.error_code, status.word_count), (10, len(program)-1), 'job timeout')
    check(npu.read(0x2c), (before+1) & 0xffffffff, 'START accepted')
    check(npu.read(4) & 0x49, 0x40, 'downstream fault')
    seq.clear()
    npu.command(Op.RESET)
    check(npu.read(4) & 0x49, 0, 'controller recovery')
    return asdict(status)


def chain_checks(seq, npu, report):
    rows = []
    with TemporaryDirectory() as path:
        out = Path(path)
        generate(out, [False, True])
        for vector in json.loads((out / 'vector.json').read_text()):
            mode = vector['mode']
            words = json.loads((out / f'{mode}_program.json').read_text())
            if mode == 'raw':
                report['faults']['job_timeout'] = check_job_timeout(seq, npu, words)
            for burst in (False, True):
                npu.command(Op.RESET)
                row = run_segment(seq, npu, words, 4, burst)
                logits = [npu.read(addr) for addr in vector['logit_addresses']]
                check(logits, vector['logits'], mode)
                rows.append(dict(mode=mode, logits=list(map(signed32, logits)), **row))
                print(f'PASS {mode} burst={burst} words={len(words)}')
    return rows


def model_checks(seq, npu):
    rows = []
    for name in MODELS:
        package, _, golden = load_zoo_model(name)
        m = package.manifest
        load = npu.load_model(package, rice='auto')
        frames = golden['frames']
        check(len(frames), 16, name)
        timings = []
        for frame in frames:
            payload = encode_tensor(frame['input'], m['input_dtype'])
            data = [int.from_bytes(payload[i:i+4], 'little') for i in range(0, len(payload), 4)]
            words = [*cmd(Op.INPUT_BEGIN), *wblk(0x20000 + m['input_base'], data),
                     *cmd(Op.INPUT_COMMIT), *cmd(Op.START), WAIT, *cmd(Op.ACK), END]
            row = run_segment(seq, npu, words, 1)
            start = time.perf_counter_ns()
            actual = npu.read_activation(m['output_base'], m['output_bytes'])
            seq_ns = row['run_and_clear_ns'] + time.perf_counter_ns() - start
            expected = encode_tensor(frame['output'], m['output_dtype'])
            check(actual, expected, (name, frame['index']))
            # Replay this input via the normal host path, with no model reload.
            start = time.perf_counter_ns()
            legacy = npu.infer(payload)
            legacy_ns = time.perf_counter_ns() - start
            check(legacy, expected, (name, 'legacy', frame['index']))
            timings.append(dict(index=frame['index'], sequenced_ms=seq_ns/1e6, legacy_ms=legacy_ns/1e6))
        rows.append(dict(model=name, rice=load['rice_used'], exact=len(frames),
                         words_per_frame=len(words), legacy_exact=len(frames), frames=timings,
                         median_ms={k: median(t[k] for t in timings) for k in timings[0] if k != 'index'}))
        print(f'PASS {name} {len(frames)} sequenced + {len(frames)} legacy')
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ftdi-url', required=True)
    parser.add_argument('--sys-clk-mhz', type=float, default=50)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = dict(passed=False)
    transport, close = create_transport('mpsse', ftdi_url=args.ftdi_url, tck_khz=1000,
                                        sys_clk_mhz=args.sys_clk_mhz, fast=True)
    try:
        seq, npu = Sequencer(transport), Npu(transport)
        report.update(tck_hz=transport.frequency, signature=hex(npu.read(SEQ_ID)),
                      abi=hex(npu.read(0)), features=npu.features())
        check(seq.status().busy, False, 'sequencer occupied')
        seq.clear()
        npu.command(Op.RESET)
        report['faults'] = fault_checks(seq, npu)
        report['chains'] = chain_checks(seq, npu, report)
        report['models'] = model_checks(seq, npu)
        report['passed'] = True
    except Exception as exc:
        report['error'] = repr(exc)
        raise
    finally:
        close()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
