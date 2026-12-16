"""Run train_two_stage.py test frames via the real MPSSE driver and dual-SRAM RTL pins or FT232H."""
import argparse
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'software/host'))
from mpsse_sim import RtlFtdi
from nocpu_jtag import FtdiMpsseTransport, Npu
from npu_program import encode_tensor, reference
from two_stage import TwoStage, compile_stages


def benchmark(tr, clock, directory, count):
    first, second = [json.loads((directory / f'stage{i}.json').read_text()) for i in (1, 2)]
    pair = compile_stages(first, second)
    with np.load(directory / 'features.npz') as data:
        test = data['split'] == 2
        frames, labels = data['x'][test], data['y'][test]
    npu = Npu(tr)
    start = clock()
    session = TwoStage(npu, pair)
    install_ms = (clock() - start) * 1000
    rows = []
    for i, frame in enumerate(frames[:count]):
        ref = reference(first, frame)
        early = ref['__exit__']['taken']
        expected = (ref[first['nodes'][-1]['input']] if early else
                    reference(second, ref[second['input']['name']])[second['nodes'][-1]['output']])
        payload = encode_tensor(frame, first['input']['dtype'])
        start = clock()
        result = session.infer(payload, timeout=120)
        elapsed = (clock() - start) * 1000
        if early != result.early or result.output != encode_tensor(expected, pair.deep.manifest['output_dtype']):
            raise AssertionError(f'frame {i}: routing or output mismatch')
        rows.append(dict(early=early, correct=int(np.argmax(expected)) == labels[i].item(),
                         margin=result.margin, payload_bytes=result.model_payload_bytes, ms=elapsed))
        if len(rows) % 100 == 0:
            print(f'{len(rows)} frames checked', flush=True)
    hits = sum(r['early'] for r in rows)
    stats = dict(frames=len(rows), exits=hits, exit_rate=hits / len(rows),
                 accuracy=sum(r['correct'] for r in rows) / len(rows),
                 stage1_bytes=len(pair.shallow.image), stage2_bytes=len(pair.deep.image),
                 stage2_rice_bytes=4 * len(session.words), install_ms=install_ms,
                 install_payload_bytes=session.install['payload_bytes'],
                 mean_model_bytes=statistics.mean(r['payload_bytes'] for r in rows),
                 mean_ms=statistics.mean(r['ms'] for r in rows))
    for early, name in [(True, 'easy'), (False, 'hard')]:
        values = [r['ms'] for r in rows if r['early'] == early]
        if values:
            stats[name + '_median_ms'] = statistics.median(values)
    return stats, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    backend = parser.add_mutually_exclusive_group(required=True)
    backend.add_argument('--verilated', type=Path)
    backend.add_argument('--iverilog', type=Path, help='compiled tb_npu_pin_cosim.vvp')
    backend.add_argument('--ftdi-url')
    parser.add_argument('--directory', type=Path, default=ROOT / 'build/two_stage')
    parser.add_argument('--frames', type=int, help='default: all held-out frames')
    parser.add_argument('--gap-us', type=int, default=180)
    parser.add_argument('--tck-khz', type=int, default=7500)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if (args.frames is not None and args.frames < 1) or args.gap_us < 0 or args.tck_khz <= 0:
        parser.error('invalid frame count, USB gap or TCK')
    frequency = 1000 * args.tck_khz
    with tempfile.TemporaryDirectory() as tmp:
        image = args.verilated or args.iverilog
        sim = image is not None
        if sim and not image.is_file():
            parser.error('build the pin testbench first')
        dev = RtlFtdi(image=image.resolve(), root=ROOT, f_tck=frequency, sys_mhz=50,
                      gap_ns=args.gap_us * 1000, workdir=tmp, runner='vvp' if args.iverilog else None) if sim else None
        tr = FtdiMpsseTransport(url=args.ftdi_url, frequency=frequency, ftdi_dev=dev, fast=True,
                                batch_stream=True, sys_clk_hz=50_000_000, timeout=120 if sim else 5)
        try:
            clock = (lambda: dev.snapshot()['time']) if sim else time.perf_counter
            stats, rows = benchmark(tr, clock, args.directory, args.frames)
        finally:
            tr.close()
    stats.update(backend='rtl_pins' if sim else 'ft232h', tck_khz=args.tck_khz,
                 simulated_gap_us=args.gap_us if sim else None)
    print(json.dumps(stats, indent=2))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(dict(summary=stats, frames=rows), indent=2) + '\n')


if __name__ == '__main__':
    main()
