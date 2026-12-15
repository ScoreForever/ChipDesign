"""Compare hot single-frame paths on an EGo1 or a Verilated tb_npu_pin_cosim."""
import argparse
import json
from pathlib import Path
from statistics import median
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'software/host'))
from nocpu_jtag import FtdiMpsseTransport, Npu, Op, create_transport
from npu_program import encode_tensor
from npu_sequencer import Sequencer, cmd, wblk, WAIT, END
from run_fpga_final_bench import MODELS, load_zoo_model


def benchmark(tr, dev, name, modes, count):
    npu, seq = Npu(tr), Sequencer(tr)
    package, _, golden = load_zoo_model(name)
    m = package.manifest
    npu.load_model(package, rice='auto')
    rows = {}
    for mode in modes:
        frames = []
        before = npu.read(0x2c)
        # Exclude one warm-up per mode, including cache refill after full scripts.
        for i in [-1, *range(count)]:
            frame = golden['frames'][max(i, 0)]
            payload = encode_tensor(frame['input'], m['input_dtype'])
            expected = encode_tensor(frame['output'], m['output_dtype'])
            if mode == 'full':
                data = [int.from_bytes(payload[j:j+4], 'little') for j in range(0, len(payload), 4)]
                script = [*cmd(Op.INPUT_BEGIN), *wblk(0x20000+m['input_base'], data),
                          *cmd(Op.INPUT_COMMIT), *cmd(Op.START), WAIT, *cmd(Op.ACK), END]
            start = dev.snapshot() if dev else time.perf_counter_ns()
            if mode == 'full':
                status = seq.run(script, burst=True, timeout=120, poll_interval=0 if dev else 0.001)
                if status.word_count != len(script):
                    raise RuntimeError('incomplete script')
                seq.clear()
                actual = npu.read_activation(m['output_base'], m['output_bytes'])
            elif mode == 'legacy':
                actual = npu.infer(payload, timeout=120)
            else:
                actual = npu.infer_sequenced(payload, timeout=120)
            if dev:
                row = dict(ms=round((dev.time-start['time'])*1000, 6),
                           tcks=dev.tcks-start['tcks'], rtts=dev.rtts-start['rtts'])
            else:
                row = dict(ms=(time.perf_counter_ns()-start)/1e6)
                if mode == 'control':
                    row.update(tr.last_sequenced_ms)
            if actual != expected:
                raise AssertionError(f'{name} {mode} frame {i} differs from golden')
            if i >= 0:
                frames.append(row)
        jobs = (before + count + 1) & 0xffffffff
        if npu.read(0x2c) != jobs or npu.read(0x30) != jobs:
            raise AssertionError(f'{name} {mode} job count mismatch')
        rows[mode] = dict(exact=len(frames), frames=frames, last_cycles=npu.read(0x38),
                          median={k: median(f[k] for f in frames) for k in frames[0]})
        print(name, mode, rows[mode]['median'], flush=True)
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    backend = ap.add_mutually_exclusive_group(required=True)
    backend.add_argument('--verilated', type=Path, help='Verilator --binary executable')
    backend.add_argument('--ftdi-url', help='FT232H on an already programmed board')
    ap.add_argument('--models', nargs='+', choices=MODELS, default=MODELS)
    ap.add_argument('--modes', nargs='+', choices=['legacy','full','control'], default=['legacy','full','control'])
    ap.add_argument('--frames', type=int, choices=range(1,17), default=16)
    ap.add_argument('--gap-us', type=int, default=180, help='simulated USB gap per blocking read')
    ap.add_argument('--output', type=Path, required=True)
    args = ap.parse_args()
    if args.gap_us < 0:
        ap.error('--gap-us must be nonnegative')
    results = dict(backend='rtl' if args.verilated else 'board', tck_hz=1000000,
                   sys_hz=50000000, gap_us=args.gap_us if args.verilated else None, models={})
    with tempfile.TemporaryDirectory() as tmp:
        dev = None
        if args.verilated:
            from mpsse_sim import RtlFtdi
            dev = RtlFtdi(image=args.verilated.resolve(), root=ROOT, workdir=tmp,
                          f_tck=1e6, sys_mhz=50, gap_ns=args.gap_us*1000, runner=None)
            tr = FtdiMpsseTransport(ftdi_dev=dev, fast=True, timeout=120)
            close = tr.close
        else:
            tr, close = create_transport('mpsse', ftdi_url=args.ftdi_url, fast=True)
        try:
            for name in args.models:
                results['models'][name] = benchmark(tr, dev, name, args.modes, args.frames)
        finally:
            close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, indent=2)+'\n')


if __name__ == '__main__':
    main()
