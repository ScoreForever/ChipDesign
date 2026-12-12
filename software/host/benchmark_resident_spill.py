#!/usr/bin/env python3
"""Measure paired full-frame ResNet-20 latency with and without the s2_b0 spill."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from nocpu_jtag import Npu, create_transport  # noqa: E402
from software.compiler.resident import HybridRuntime, SramMock  # noqa: E402
from software.compiler.tiler import TiledPlan  # noqa: E402

FIXTURE_MANIFEST = ROOT / 'docs/validation/resnet_s2_no_spill_20261210/evidence/fixtures.sha256'
SPILL_TENSOR = 's2_b0_ds'


def load_fixtures(directory: Path):
    hashes = {}
    for line in FIXTURE_MANIFEST.read_text().splitlines():
        expected, name = line.split(maxsplit=1)
        digest = hashlib.sha256((directory / name).read_bytes()).hexdigest()
        if digest != expected:
            raise ValueError(f'Fixture checksum mismatch: {directory / name}')
        hashes[name] = digest
    plan = TiledPlan.load(directory / 'tiled_plan')
    golden = json.loads((directory / 'golden_frames.json').read_text())
    with np.load(directory / 'test_samples_10.npz', allow_pickle=False) as data:
        frames = data['inputs']
        labels = data['labels'].tolist()
    if len(frames) != 10 or len(golden) != 10 or labels != [row['label'] for row in golden]:
        raise ValueError('Expected the ten original inputs and their matching golden logits')
    return plan, frames, golden, hashes


def run_frame(runtime, frame, expected):
    # Force the first program to load even if a backend has a cached package key.
    runtime.backend.resident_key = None
    start = time.perf_counter_ns()
    result, _ = runtime.run(frame)
    elapsed_ns = time.perf_counter_ns() - start
    logits = np.asarray(result).ravel().tolist()
    return dict(elapsed_ms=elapsed_ns / 1e6, logits=logits, bit_exact=logits == expected['logits'])


def benchmark(npu, mock, plan, frames, golden):
    features = npu.features()
    if features & 3 != 3:
        raise RuntimeError(f'ABI 6.1 resident activations and Rice model loading are required (features={features:#x})')

    runners = {
        'old_resident': HybridRuntime(npu, plan, mock=mock, rice='auto', split_downsample=False),
        'no_spill': HybridRuntime(npu, plan, mock=mock, rice='auto'),
    }
    job_names = {mode: [job.name for job in runner.jobs] for mode, runner in runners.items()}
    spill_reads = {
        mode: sum(dest == SPILL_TENSOR for job in runner.jobs for _, dest in job.reads)
        for mode, runner in runners.items()
    }
    if spill_reads != {'old_resident': 1, 'no_spill': 0}:
        raise RuntimeError(f'Expected one old-resident spill and zero no-spill reads: {spill_reads}')

    # Prime both schedules and the host's cycle predictor with the same frame.
    for mode, runner in runners.items():
        warmup = run_frame(runner, frames[0], golden[0])
        if not warmup['bit_exact']:
            raise RuntimeError(f'Warm-up logits mismatch for {mode}: {warmup["logits"]}')

    rows = []
    for index, (frame, expected) in enumerate(zip(frames, golden, strict=True)):
        order = list(runners) if index % 2 == 0 else list(reversed(runners))
        measured = {mode: run_frame(runners[mode], frame, expected) for mode in order}
        saved_ms = measured['old_resident']['elapsed_ms'] - measured['no_spill']['elapsed_ms']
        rows.append(dict(frame=expected['index'], order=order, expected_logits=expected['logits'],
                         saved_ms=saved_ms, **measured))
        print(f'frame {expected["index"]:02}  old {measured["old_resident"]["elapsed_ms"]:.3f} ms  '
              f'no-spill {measured["no_spill"]["elapsed_ms"]:.3f} ms  '
              f'{ "PASS" if all(run["bit_exact"] for run in measured.values()) else "FAIL" }', flush=True)
    passed = all(row[mode]['bit_exact'] for row in rows for mode in runners)
    medians = {mode: statistics.median(row[mode]['elapsed_ms'] for row in rows) for mode in runners}
    return dict(features=features, job_names=job_names, passed=passed, frames=rows,
                median_ms=medians, paired_median_saved_ms=statistics.median(row['saved_ms'] for row in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--ftdi-url', help='FT232H URL of the programmed ABI 6.1 target board')
    target.add_argument('--mock', action='store_true', help='validate with SramMock; timing is host software only')
    parser.add_argument('--fixtures', type=Path, default=ROOT / 'build/resnet20_public_vc707')
    parser.add_argument('--tck-khz', type=int, default=1000)
    parser.add_argument('--sys-clk-mhz', type=float, default=50.0)
    parser.add_argument('--output', type=Path, help='path to the per-frame JSON report')
    args = parser.parse_args()

    plan, frames, golden, hashes = load_fixtures(args.fixtures)
    mock = SramMock(rice=True) if args.mock else None
    if mock is not None:
        transport, close = mock, lambda: None
        device = dict(backend='sram_mock')
    else:
        transport, close = create_transport('mpsse', ftdi_url=args.ftdi_url, tck_khz=args.tck_khz,
                                            sys_clk_mhz=args.sys_clk_mhz, fast=True)
        device = dict(backend='mpsse_fast', ftdi_url=args.ftdi_url,
                      requested_tck_hz=args.tck_khz * 1000, tck_hz=transport.frequency,
                      core_hz=transport.sys_clk_hz)
    try:
        report = benchmark(Npu(transport), mock, plan, frames, golden)
    finally:
        close()

    report.update(device=device, fixture_sha256=hashes, rice_model_load='auto',
                  warmup_frames_per_schedule=1,
                  timing='HybridRuntime.run wall time, with fresh first model load in every frame')
    output = args.output or ROOT / 'build/resident_spill_benchmark' / f'{device["backend"]}.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + '\n')
    if not report['passed']:
        raise SystemExit(f'Logits mismatch. See {output}')
    print(f'PASS 10/10 paired frames. Report: {output}')


if __name__ == '__main__':
    main()
