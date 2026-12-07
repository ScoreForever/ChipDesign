"""Validate a tiled INT4 model and profile its execution over the VC707 PCIe BAR."""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import nullcontext
import json
from pathlib import Path
import time

import numpy as np

from . import NpuBackend, ReferenceBackend, TiledPlan, TiledRuntime, oracle_reference
from nocpu_jtag import Npu, Op
from nocpu_pcie import BulkOp, DmaPcieTransport, PcieTransport


class ProfiledTransport(PcieTransport):
    def __init__(self, device: Path):
        super().__init__(device)
        self.operations = defaultdict(lambda: {'count': 0, 'wall_ns': 0})

    def exchange(self, op, addr=0, data=0):
        start = time.perf_counter_ns()
        result = super().exchange(op, addr, data)
        name = (BulkOp(op) if int(op) >= 0x80 else Op(op)).name
        counter = self.operations[name]
        counter['count'] += 1
        counter['wall_ns'] += time.perf_counter_ns() - start
        return result


class ProfiledDmaTransport(DmaPcieTransport, ProfiledTransport):
    pass


class ProfiledBackend(NpuBackend):
    def __init__(self, npu, *, sample_counters: bool):
        super().__init__(npu)
        self.sample_counters = sample_counters
        self.counter_reads_ms = 0.0
        self.tile_counters = []
        self.layers = defaultdict(lambda: {
            'model_loads': 0, 'model_load_ms': 0.0, 'tiles': 0,
            'tile_wall_ms': 0.0, 'cycles': 0,
        })

    def load_program(self, group):
        old_count = self.model_loads
        start = time.perf_counter_ns()
        super().load_program(group)
        if old_count != self.model_loads:
            layer = self.layers[group.layer_name]
            layer['model_loads'] += 1
            layer['model_load_ms'] += (time.perf_counter_ns() - start) / 1e6

    def infer_tile(self, group, input_hwc):
        old_cycles = self.npu_cycles
        start = time.perf_counter_ns()
        output = super().infer_tile(group, input_hwc)
        layer = self.layers[group.layer_name]
        layer['tiles'] += 1
        layer['tile_wall_ms'] += (time.perf_counter_ns() - start) / 1e6
        layer['cycles'] += self.npu_cycles - old_cycles
        if self.sample_counters:
            start = time.perf_counter_ns()
            counters = self.npu.performance()
            self.counter_reads_ms += (time.perf_counter_ns() - start) / 1e6
            self.tile_counters.append({'layer': group.layer_name, 'program_id': group.program_id, **counters})
        return output


def load_samples(path, plan):
    with np.load(path, allow_pickle=False) as archive:
        inputs = archive['inputs']
        labels = archive['labels'] if 'labels' in archive else None
    if inputs.ndim != 4 or inputs.shape[1:] != tuple(plan.graph.input.shape):
        raise ValueError(f'Expected a batch of HWC samples shaped {plan.graph.input.shape}')
    if inputs.dtype.kind not in 'iu':
        raise ValueError('Samples must use integer quantized values')
    limits = {'i4': (-8, 7), 'u4': (0, 15), 'i32': (-(1 << 31), (1 << 31) - 1)}
    low, high = limits[plan.graph.input.dtype]
    if not inputs.size or inputs.min() < low or inputs.max() > high:
        raise ValueError(f'Samples must be nonempty and fit {plan.graph.input.dtype}')
    if labels is not None and (labels.shape != (len(inputs),) or labels.dtype.kind not in 'iu'):
        raise ValueError('Expected one integer label per sample')
    return inputs, labels


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--samples', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--device', type=Path, default=Path('/dev/xdma0_user'))
    parser.add_argument('--frames', type=int, default=1)
    parser.add_argument('--reference-only', action='store_true')
    parser.add_argument('--dma', action='store_true', help='use XDMA bulk staging instead of word-at-a-time PCIe payloads')
    parser.add_argument('--npu-counters', action='store_true', help='read the hardware counters after each tile')
    args = parser.parse_args()
    if args.reference_only and (args.npu_counters or args.dma):
        parser.error('--npu-counters and --dma require the VC707 backend')
    plan = TiledPlan.load(args.plan)
    inputs, labels = load_samples(args.samples, plan)
    if not 1 <= args.frames <= len(inputs):
        parser.error(f'--frames must be between 1 and {len(inputs)}')

    expected = [oracle_reference(plan.graph, frame)[plan.graph.output] for frame in inputs[:args.frames]]
    report = {
        'backend': 'reference' if args.reference_only else 'vc707_pcie',
        'payload_transport': None if args.reference_only else ('xdma' if args.dma else 'mailbox'),
        'device': None if args.reference_only else str(args.device),
        'plan': str(args.plan.resolve()), 'samples': str(args.samples.resolve()), 'frames': [],
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    transport_type = ProfiledDmaTransport if args.dma else ProfiledTransport
    connection = nullcontext() if args.reference_only else transport_type(args.device)
    with connection as transport:
        backend = ReferenceBackend() if args.reference_only else ProfiledBackend(
            Npu(transport), sample_counters=args.npu_counters)
        runtime = TiledRuntime(backend)
        for index, golden in enumerate(expected):
            if transport is not None:
                transport.operations.clear()
                if args.dma:
                    transport.dma_transfers.clear()
                backend.layers.clear()
                backend.tile_counters.clear()
                backend.counter_reads_ms = 0.0
            output, telemetry = runtime.run(plan, inputs[index])
            for key in ('model_bytes', 'input_bytes', 'output_bytes'):
                telemetry[f'payload_{key}'] = telemetry.pop(f'jtag_{key}')
            frame = {'sample': index, 'label': int(labels[index]) if labels is not None else None,
                     'prediction': int(np.argmax(output)), 'output': output.reshape(-1).tolist(),
                     'bit_exact': bool(np.array_equal(output, golden)),
                     **telemetry}
            if transport is not None:
                frame['npu_compute_ms_at_50mhz'] = frame['npu_cycles'] / 50_000
                frame['layers'] = dict(backend.layers)
                if args.npu_counters:
                    frame['npu_counter_reads_ms'] = backend.counter_reads_ms
                    frame['npu_tile_counters'] = list(backend.tile_counters)
                frame['pcie_mailbox_ops'] = {
                    name: {'count': counter['count'], 'wall_ms': counter['wall_ns'] / 1e6}
                    for name, counter in transport.operations.items()
                }
                if args.dma:
                    frame['xdma_transfers'] = {
                        name: {'count': counter['count'], 'bytes': counter['bytes'],
                               'wall_ms': counter['wall_ns'] / 1e6}
                        for name, counter in transport.dma_transfers.items()
                    }
            report['frames'].append(frame)
            args.report.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
            print(f'Frame {index}: bit_exact={frame["bit_exact"]}, wall_ms={frame["wall_ms"]:.3f}', flush=True)
            if not frame['bit_exact']:
                raise RuntimeError(f'Frame {index} differs from the full-graph oracle')


if __name__ == '__main__':
    main()
