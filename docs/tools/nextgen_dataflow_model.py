#!/usr/bin/env python3
"""Next-generation dataflow cycle/traffic model for ResNet-20 under a fixed 16 KiB SRAM.

The model answers one question: with the two RA1SHD_2048x32 macros kept as-is,
how much per-frame host<->chip traffic and end-to-end time can architectural
changes remove?  All inputs come from artifacts already in the repository:

* tiled plan of the public INT4 ResNet-20 (``build/resnet20_public_vc707/tiled_plan``):
  graph, per-group manifests and the measured baseline traffic;
* VC707 PCIe/XDMA live run (per-layer cycles, model-load and tile wall times);
* EGo1 FT232H JTAG live run at 10 MHz TCK (per-model load / warm latency and the
  ResNet-20 aggregate).

Link cost is fitted to those measurements, compute uses measured per-layer NPU
cycles, and every next-generation scenario is checked against the 16 KiB SRAM
capacity before it is costed.  Anything not measured is an explicit, named
assumption in ``ASSUMPTIONS`` and appears in the report.

Usage:  python docs/tools/nextgen_dataflow_model.py [--output build/nextgen_dataflow_model]
"""
from __future__ import annotations

import argparse
import heapq
import json
import math
import statistics
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLAN_DIR = ROOT / 'build/resnet20_public_vc707/tiled_plan'
XDMA_JSON = ROOT / 'docs/validation/vc707_pcie_xdma_live_20261121/xdma.json'
EGO1_MODELS_JSON = ROOT / 'docs/validation/fpga_final_live_20261121/models/models.json'
EGO1_RESNET_JSON = ROOT / 'docs/validation/fpga_final_live_20261121/resnet20/resnet.json'
P1_SUMMARY_JSON = ROOT / 'build/resident_resnet/summary.json'  # software/host/run_resident_resnet.py

SRAM_BYTES = 16384          # two RA1SHD_2048x32M8 macros, fixed
CLK_HZ = 50e6               # ASIC target clock
DESC_BYTES = 64             # one descriptor per fused Conv(+Requant/ReLU/Add) op
PARAM_BYTES_PER_CH = 4      # packed bias/multiplier/shift word
OC_CHUNK = 8                # weight streaming granularity = MAC array columns
MAX_BATCH = 8

ASSUMPTIONS = {
    'clock': 'Compute is costed at the 50 MHz ASIC target using cycles measured on VC707 (BRAM adds ~1 cycle/read, so this is slightly pessimistic).',
    'add_cycles': 'On-chip residual Add costs 1 cycle per output element (the PR #29 hardware-Add plan measured +95,956 cycles for 86,016 Add elements plus extra tiles, consistent with <=1.1 cycle/element).',
    'in_place': 'An op may write its output over an input tensor that dies at that op, keeping k extra rows of that input as halo (row-ordered streaming). This needs an address-generation change, not a new memory.',
    'line_buffer': 'A conv whose only consumer is the next conv can be fused depth-first; its output then lives in a ring of (k+1) rows and both convs keep all weights resident.',
    'stream_overlap': 'Weight streaming overlaps link transfer with compute only when footprint + one extra weight chunk still fits in SRAM; otherwise transfer and compute are serial.',
    'jtag_stream': 'ABI 6 JTAG Fast-Stream projection: 33 TCK per 32-bit word at 10 MHz TCK (0.825 us/B) and 1.0 ms fixed cost per transaction (USB-MPSSE round trip + polling). Only the RTL testbench exists; this is not measured on board.',
    'pcie_lean': 'PCIe projection reuses the measured XDMA DMA rate and measured per-BULK_WRITE cost, without the ~5 ms/tile host-runtime overhead of the current Python runtime.',
    'huffman': 'Lossless weight compression = per-layer canonical Huffman over the actual INT4 weights, plus a 16-entry code-length table (8 B) per layer. Accuracy is unchanged by construction.',
    'int2': 'INT2/t2 sensitivity halves the weight bits of all 3x3 convs except the stem. ResNet-20 accuracy at INT2 has NOT been measured; this row is an upper bound on the traffic gain only.',
    'multichip': 'Multi-chip rows use JTAG daisy-chaining (no extra pins). Inter-chip activations travel through the host over the same shared chain unless a direct chip-to-chip link is assumed, which would need extra pins.',
}


# ----------------------------------------------------------------------------- data

def packed_bytes(shape, dtype):
    n = math.prod(shape)
    return n * 4 if dtype == 'i32' else (n + 1) // 2


@dataclass
class Layer:
    name: str
    op: str                  # Conv | FC | Add | AvgPool
    inputs: list[str]
    output: str              # final (requantized) output tensor
    in_shape: tuple
    out_shape: tuple
    k: int = 1
    stride: int = 1
    weights: list[int] = field(default_factory=list)
    cycles: float = 0.0      # measured (or estimated) NPU cycles per frame

    @property
    def cout(self):
        return self.out_shape[2]

    @property
    def raw_weight_bytes(self):
        if not self.weights:
            return 0
        return (len(self.weights) + 1) // 2 + PARAM_BYTES_PER_CH * self.cout + DESC_BYTES

    def chunk_count(self):
        return max(1, math.ceil(self.cout / OC_CHUNK)) if self.weights else 0


def load_layers(plan_dir: Path, layer_cycles: dict[str, float]) -> tuple[list[Layer], dict]:
    graph = json.loads((plan_dir / 'graph.json').read_text())
    plan = json.loads((plan_dir / 'plan.json').read_text())
    td = plan['tensor_descs']
    shape = lambda t: tuple(td[t]['shape'])
    dtype = lambda t: td[t]['dtype']

    nodes = graph['nodes']
    # Fold Requant/ReLU into their producer: map raw i32 tensor -> final tensor.
    final_of = {}
    for n in nodes:
        if n['op'] in ('Requant', 'ReLU'):
            final_of[n['inputs'][0]] = n['output']
    resolve = lambda t: final_of.get(t, t)
    # follow chains (Requant after Requant is not present, but keep it safe)
    def full(t):
        while t in final_of:
            t = final_of[t]
        return t

    layers: list[Layer] = []
    for n in nodes:
        if n['op'] in ('Requant', 'ReLU'):
            continue
        out = full(n['output'])
        ins = [full(i) for i in n['inputs']]
        a = n['attrs']
        name = n['output'].removesuffix('_i32')
        lay = Layer(name=name, op=n['op'], inputs=ins, output=out,
                    in_shape=shape(ins[0]), out_shape=shape(out),
                    k=(a.get('kernel') or [1])[0], stride=(a.get('stride') or [1])[0],
                    weights=list(a.get('weights') or []) if n['op'] in ('Conv', 'FC') else [])
        layers.append(lay)

    # measured cycles: layer keys look like "s1_b0_c1", "s2_b0_c1..s2_b0_c1_req", "gap..fc"
    for lay in layers:
        if lay.op in ('Conv',):
            keys = [k for k in layer_cycles if k.split('..')[0] == lay.name]
            if not keys and lay.name == 'stem':
                keys = [k for k in layer_cycles if k.startswith('stem')]
            assert keys, f'no measured cycles for {lay.name}'
            lay.cycles = sum(layer_cycles[k] for k in keys)
        elif lay.op == 'Add':
            lay.cycles = math.prod(lay.out_shape)  # ASSUMPTIONS['add_cycles']
    # Fuse each residual Add into the epilogue of the conv producing its non-skip operand:
    # the conv output row is added to the skip row and written in place (no separate pass).
    n_consumers = {}
    for q in layers:
        for t in q.inputs:
            n_consumers[t] = n_consumers.get(t, 0) + 1
    fused = []
    for lay in layers:
        if lay.op == 'Add' and fused:
            # the operand whose producer feeds nothing but this Add (the residual branch conv)
            prod = next((p for p in reversed(fused) if p.output in lay.inputs and p.op == 'Conv'
                         and n_consumers.get(p.output) == 1), None)
            if prod is not None:
                skip = [t for t in lay.inputs if t != prod.output]
                prod.inputs = prod.inputs + skip
                prod.output = lay.output
                prod.cycles += lay.cycles
                prod.name = prod.name + '+add'
                continue
        fused.append(lay)
    add_cycles = sum(math.prod(l.out_shape) for l in layers if l.op == 'Add')
    layers = fused
    fc_key = next(k for k in layer_cycles if k.startswith('gap'))
    gap_fc = [l for l in layers if l.op in ('AvgPool', 'FC')]
    for l in gap_fc:
        l.cycles = layer_cycles[fc_key] / len(gap_fc)
    tensors = {t: (tuple(v['shape']), v['dtype']) for t, v in td.items()}
    tensors[graph['input']['name']] = (tuple(graph['input']['shape']), graph['input']['dtype'])
    return layers, {'add_cycles': add_cycles, 'graph_input': graph['input']['name'], 'graph_output': graph['output'],
                    'tensors': tensors, 'summary': plan['summary'], 'steps': plan['steps']}


def tbytes(meta, t):
    s, d = meta['tensors'][t]
    return packed_bytes(s, d)


def row_bytes(meta, t):
    s, d = meta['tensors'][t]
    return packed_bytes((1,) + tuple(s[1:]), d)


# ----------------------------------------------------------------------------- measurements

def median_layers(frames):
    keys = frames[0]['layers'].keys()
    out = {}
    for k in keys:
        out[k] = {f: statistics.median(fr['layers'][k][f] for fr in frames)
                  for f in ('model_load_ms', 'tile_wall_ms', 'cycles', 'tiles', 'model_loads')}
    return out


def lstsq2(xs1, xs2, ys):
    """Least squares y = a*x1 + b*x2 (no numpy dependency)."""
    s11 = sum(a * a for a in xs1); s22 = sum(b * b for b in xs2); s12 = sum(a * b for a, b in zip(xs1, xs2))
    t1 = sum(a * y for a, y in zip(xs1, ys)); t2 = sum(b * y for b, y in zip(xs2, ys))
    det = s11 * s22 - s12 * s12
    return (t1 * s22 - t2 * s12) / det, (t2 * s11 - t1 * s12) / det


def calibrate_xdma(meta):
    xd = json.loads(XDMA_JSON.read_text())
    frames = xd['frames']
    layers = median_layers(frames)
    # per-layer bytes from plan manifests
    per_layer = {}
    for s in meta['steps']:
        if s['kind'] != 'program_group':
            continue
        man = json.loads((PLAN_DIR / 'programs' / s['dir'] / 'manifest.json').read_text())
        e = per_layer.setdefault(s['layer_name'], {'model': 0, 'io': 0, 'loads': 0, 'tiles': 0})
        e['model'] += man['model_bytes']; e['loads'] += 1
        e['io'] += len(s['calls']) * (man['input_bytes'] + man['output_bytes']); e['tiles'] += len(s['calls'])
    names = list(layers)
    # model load: ms = loads*T_load + bytes*c_load
    T_load, c_load = lstsq2([per_layer[n]['loads'] for n in names], [per_layer[n]['model'] for n in names],
                            [layers[n]['model_load_ms'] for n in names])
    # tile: (wall - compute) = tiles*T_tile + io_bytes*c_io
    ys = [layers[n]['tile_wall_ms'] - layers[n]['cycles'] / 50e3 for n in names]
    T_tile, c_io = lstsq2([per_layer[n]['tiles'] for n in names], [per_layer[n]['io'] for n in names], ys)
    wall = statistics.median(f['wall_ms'] for f in frames)
    host = statistics.median(f['host_ms'] for f in frames)
    explained = sum(layers[n]['model_load_ms'] + layers[n]['tile_wall_ms'] for n in names)
    other = wall - explained  # host post-ops, slicing, python glue outside per-layer timers
    f0 = frames[0]
    dma_h2c = f0['xdma_transfers']['h2c']; dma_c2h = f0['xdma_transfers']['c2h']
    bulk_w = f0['pcie_mailbox_ops']['BULK_WRITE']
    return {
        'layers': layers, 'per_layer_bytes': per_layer,
        'T_load_ms': T_load, 'c_load_ms_per_B': c_load,
        'T_tile_ms': T_tile, 'c_io_ms_per_B': c_io,
        'wall_ms': wall, 'host_ms': host, 'unattributed_ms': other,
        'dma_ms_per_B': (dma_h2c['wall_ms'] + dma_c2h['wall_ms']) / (dma_h2c['bytes'] + dma_c2h['bytes']),
        'bulk_write_ms': bulk_w['wall_ms'] / bulk_w['count'],
        'npu_ms': statistics.median(f['npu_compute_ms_at_50mhz'] for f in frames),
    }


def calibrate_jtag():
    models = json.loads(EGO1_MODELS_JSON.read_text())
    run = next(r for r in models['runs'] if abs(r['tck_mhz'] - 10.0) < 1e-6)
    rs = json.loads(EGO1_RESNET_JSON.read_text())
    rrun = next(r for r in rs['runs'] if abs(r['tck_mhz'] - 10.0) < 1e-6)['models']['resnet20']
    ps = rrun['plan_summary']
    r_transfer = rrun['breakdown_median_ms']['jtag_transfer']
    pts = []
    for m in run['models'].values():
        comp_ms = m['npu_cycles']['compute_us'] / 1e3
        pts.append({'model': m['model_bytes'], 'io': m['input_bytes'] + m['output_bytes'],
                    'load': m['cold']['load_model_ms'], 'warm': m['warm']['median_ms'] - comp_ms})
    c = 0.0
    for _ in range(50):  # fixed point: small-model means give T's, ResNet aggregate gives c
        T_load = statistics.mean(p['load'] - c * p['model'] for p in pts)
        T_tile = statistics.mean(p['warm'] - c * p['io'] for p in pts)
        c = (r_transfer - ps['program_groups'] * T_load - ps['tile_calls'] * T_tile) / ps['jtag_total_bytes']
    resid = [{'model_load_err_ms': T_load + c * p['model'] - p['load'],
              'warm_err_ms': T_tile + c * p['io'] - p['warm']} for p in pts]
    return {'T_load_ms': T_load, 'T_tile_ms': T_tile, 'c_ms_per_B': c,
            'resnet_coopt_transfer_ms': r_transfer, 'resnet_coopt_plan': ps,
            'max_abs_residual_ms': max(max(abs(r['model_load_err_ms']), abs(r['warm_err_ms'])) for r in resid)}


# ----------------------------------------------------------------------------- compression

def huffman_bits(counts):
    syms = [c for c in counts if c > 0]
    if len(syms) <= 1:
        return sum(syms)
    heap = [(c, i, 0) for i, c in enumerate(syms)]
    heapq.heapify(heap)
    total = 0
    uid = len(syms)
    while len(heap) > 1:
        a = heapq.heappop(heap); b = heapq.heappop(heap)
        total += a[0] + b[0]  # every merge adds one bit to every symbol beneath it
        heapq.heappush(heap, (a[0] + b[0], uid, 0)); uid += 1
    return total


def weight_stats(layer: Layer):
    w = layer.weights
    counts = [0] * 16
    for v in w:
        counts[v & 0xF] += 1
    n = len(w)
    ent = -sum(c / n * math.log2(c / n) for c in counts if c)
    huff_payload = math.ceil(huffman_bits(counts) / 8) + 8
    return {'n': n, 'entropy_bits': ent, 'zero_frac': counts[0] / n,
            'huffman_weight_bytes': huff_payload, 'raw_weight_bytes': (n + 1) // 2}


# ----------------------------------------------------------------------------- next-gen scheduler

@dataclass
class Segment:
    """One weight-resident execution step (one layer, a fused conv pair, or an oc chunk set)."""
    layers: list[str]
    weight_bytes: float       # bytes transferred for this segment's weights (per batch)
    act_footprint: int        # per-frame activation bytes resident while it runs
    resident_weights: float   # weight bytes that must sit in SRAM simultaneously
    chunk_bytes: float        # streaming chunk size (for double buffering)
    cycles: float             # per-frame compute
    mode: str


def schedule(layers: list[Layer], meta, wbytes, capacity=SRAM_BYTES):
    """Activation-resident layer-by-layer schedule with in-place writes and line-buffer fusion.

    wbytes(layer) -> weight bytes as transferred (raw or compressed) incl. params/descriptor.
    Returns list[Segment] or raises if some layer cannot fit at all.
    """
    consumers = {}
    for i, l in enumerate(layers):
        for t in l.inputs:
            consumers.setdefault(t, []).append(i)
    last_use = {t: max(v) for t, v in consumers.items()}
    out_name = meta['graph_output']

    def live_before(i):
        """Tensors resident when layer i starts (produced earlier, still needed at or after i)."""
        live = {meta['graph_input']} if i == 0 else set()
        for j in range(i):
            t = layers[j].output
            if last_use.get(t, -1) >= i or t == out_name:
                live.add(t)
        if i > 0 and last_use.get(meta['graph_input'], -1) >= i:
            live.add(meta['graph_input'])
        return live

    def footprint(i, out_ring_rows=None):
        l = layers[i]
        live = live_before(i)
        base = sum(tbytes(meta, t) for t in live)
        dying = [t for t in l.inputs if last_use.get(t) == i and t in live]
        out_b = tbytes(meta, l.output)
        if out_ring_rows is not None:
            return base + out_ring_rows * row_bytes(meta, l.output)
        # in-place over the largest dying input of >= size (ASSUMPTIONS['in_place'])
        best = max(dying, key=lambda t: tbytes(meta, t), default=None)
        if best is not None and tbytes(meta, best) >= out_b:
            return base + l.k * row_bytes(meta, best)
        return base + out_b

    segs: list[Segment] = []
    i = 0
    while i < len(layers):
        l = layers[i]
        wb = wbytes(l)
        chunks = l.chunk_count()
        chunk = wb / chunks if chunks else 0
        fp = footprint(i)
        if not l.weights or fp + 2 * chunk <= capacity or fp + chunk <= capacity:
            if fp + chunk > capacity:
                raise RuntimeError(f'{l.name}: footprint {fp} + chunk {chunk:.0f} > {capacity}')
            segs.append(Segment([l.name], wb, fp, chunk, chunk, l.cycles, 'layer' if l.weights else 'no-weight'))
            i += 1
            continue
        # try depth-first fusion with the single consumer conv (ASSUMPTIONS['line_buffer'])
        cons = consumers.get(l.output, [])
        if len(cons) == 1 and layers[cons[0]].op == 'Conv' and cons[0] == i + 1:
            nxt = layers[i + 1]
            ring = (nxt.k + 1) * row_bytes(meta, l.output)
            fp_pair = max(footprint(i, out_ring_rows=nxt.k + 1),
                          footprint(i + 1) - tbytes(meta, l.output) + ring)
            w_pair = wb + wbytes(nxt)
            if fp_pair + w_pair <= capacity:
                segs.append(Segment([l.name, nxt.name], w_pair, fp_pair, w_pair, w_pair,
                                    l.cycles + nxt.cycles, 'fused-line-buffer'))
                i += 2
                continue
        raise RuntimeError(f'{l.name}: no feasible schedule (footprint {fp} B, chunk {chunk:.0f} B)')
    return segs


def max_batch(seg: Segment, capacity=SRAM_BYTES, limit=MAX_BATCH):
    for n in range(limit, 0, -1):
        if n * seg.act_footprint + seg.resident_weights + (seg.chunk_bytes if seg.mode == 'layer' else 0) <= capacity:
            return n
    return 1


# ----------------------------------------------------------------------------- link/time model

@dataclass
class Link:
    name: str
    T_seg_ms: float     # fixed cost per weight segment (model load / stream burst)
    T_frame_ms: float   # fixed cost per inference transaction (input + start + poll + output)
    c_w_ms_per_B: float
    c_io_ms_per_B: float
    host_ms: float


def frame_time(segs, link: Link, io_bytes, batch=False, overlap=True, capacity=SRAM_BYTES):
    """Per-frame wall time (ms) and per-frame weight bytes for an activation-resident schedule."""
    t = link.T_frame_ms + io_bytes * link.c_io_ms_per_B + link.host_ms
    wbytes = 0.0
    nseg = 0.0
    for k, s in enumerate(segs):
        n = max_batch(s, capacity) if batch else 1
        xfer = s.weight_bytes * link.c_w_ms_per_B / n
        comp = s.cycles / CLK_HZ * 1e3
        nxt_chunk = segs[k + 1].chunk_bytes if k + 1 < len(segs) else 0
        can_overlap = overlap and (n * s.act_footprint + s.resident_weights + nxt_chunk <= capacity
                                   or s.mode == 'layer' and n * s.act_footprint + 2 * s.chunk_bytes <= capacity)
        if s.weight_bytes:
            t += link.T_seg_ms / n
            nseg += 1 / n
        t += max(xfer, comp) if can_overlap else xfer + comp
        wbytes += s.weight_bytes / n
    return t, wbytes, nseg


def multichip(layers, meta, wbytes, link: Link, io_bytes, direct_link=False):
    """Greedy partition: each chip keeps its layers' weights resident; activations stay on chip."""
    segs = schedule(layers, meta, wbytes)
    fp_of = {}
    for s in segs:
        for n in s.layers:
            fp_of[n] = s.act_footprint
    # Units = (layer, oc-chunk). A layer too large for one chip is split by output channels.
    units = []
    for li, l in enumerate(layers):
        n = l.chunk_count() or 1
        for c in range(n):
            units.append((li, c, n, wbytes(l) / n, l.cycles / n))
    chips, cur, cur_w, cur_fp = [], [], 0.0, 0
    for u in units:
        li, c, n, w, cy = u
        fp = fp_of[layers[li].name]
        if cur and cur_w + w + max(cur_fp, fp) > SRAM_BYTES:
            chips.append(cur); cur, cur_w, cur_fp = [], 0.0, 0
        if w + fp > SRAM_BYTES:
            raise RuntimeError(f'{layers[li].name} chunk alone exceeds one chip')
        cur.append(u); cur_w += w; cur_fp = max(cur_fp, fp)
    chips.append(cur)

    producer = {l.output: j for j, l in enumerate(layers)}
    cut_bytes = 0
    for chip in chips[:-1]:
        li, c, n, _, _ = chip[-1]
        if c + 1 < n:
            # cut inside a layer: next chip needs this layer's full inputs; finished output
            # channels must be gathered by whoever runs the following layer.
            l = layers[li]
            cut_bytes += sum(tbytes(meta, t) for t in l.inputs)
            cut_bytes += tbytes(meta, l.output) * (c + 1) / n
            # tensors still needed beyond this layer (skips) also cross
            for t, j in producer.items():
                if j < li and any(t in x.inputs for x in layers[li + 1:]) and t not in l.inputs:
                    cut_bytes += tbytes(meta, t)
        else:
            crossing = set()
            for x in layers[li + 1:]:
                for t in x.inputs:
                    if producer.get(t, -1) <= li:
                        crossing.add(t)
            cut_bytes += sum(tbytes(meta, t) for t in crossing)
    link_bytes = io_bytes + (0 if direct_link else 2 * cut_bytes)
    link_ms = link.T_frame_ms * (1 if direct_link else len(chips)) + link_bytes * link.c_io_ms_per_B + link.host_ms
    stage_ms = [sum(u[4] for u in ch) / CLK_HZ * 1e3 for ch in chips]

    def label(ch):
        names = []
        for li, c, n, _, _ in ch:
            nm = layers[li].name if n == 1 else f'{layers[li].name}[oc{c * OC_CHUNK}:{(c + 1) * OC_CHUNK}]'
            names.append(nm)
        return names
    return {'chips': len(chips), 'cut_bytes_per_frame': round(cut_bytes), 'link_bytes_per_frame': round(link_bytes),
            'throughput_ms_per_frame': max(max(stage_ms), link_ms), 'latency_ms': link_ms + sum(stage_ms),
            'max_stage_compute_ms': max(stage_ms),
            'chip_layers': [label(ch) for ch in chips]}


# ----------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--output', default=str(ROOT / 'build/nextgen_dataflow_model'))
    args = ap.parse_args()
    out = Path(args.output); out.mkdir(parents=True, exist_ok=True)

    xdma_probe = json.loads(XDMA_JSON.read_text())
    cyc = {k: v['cycles'] for k, v in median_layers(xdma_probe['frames']).items()}
    layers, meta = load_layers(PLAN_DIR, cyc)
    xd = calibrate_xdma(meta)
    jt = calibrate_jtag()
    base = meta['summary']

    io_bytes = tbytes(meta, meta['graph_input']) + tbytes(meta, meta['graph_output'])
    stats = {l.name: weight_stats(l) for l in layers if l.weights}
    raw_w = lambda l: l.raw_weight_bytes
    huff_w = lambda l: (stats[l.name]['huffman_weight_bytes'] + PARAM_BYTES_PER_CH * l.cout + DESC_BYTES) if l.weights else 0
    def int2_w(l):
        if not l.weights:
            return 0
        if l.op == 'Conv' and l.k == 3 and l.name != 'stem':
            return math.ceil(stats[l.name]['huffman_weight_bytes'] / 2) + PARAM_BYTES_PER_CH * l.cout + DESC_BYTES
        return huff_w(l)

    links = {
        'JTAG 10MHz 现有软件栈(校准)': Link('jtag_now', jt['T_load_ms'], jt['T_tile_ms'], jt['c_ms_per_B'], jt['c_ms_per_B'], xd['host_ms']),
        'JTAG Fast-Stream(推算)': Link('jtag_stream', 1.0, 1.0, 0.825e-3, 0.825e-3, xd['host_ms']),
        'PCIe XDMA 现有软件栈(校准)': Link('pcie_now', xd['T_load_ms'], xd['T_tile_ms'], xd['c_load_ms_per_B'], xd['c_io_ms_per_B'], xd['host_ms']),
        'PCIe 精简运行时(推算)': Link('pcie_lean', xd['bulk_write_ms'], 2 * xd['bulk_write_ms'], xd['dma_ms_per_B'], xd['dma_ms_per_B'], xd['host_ms']),
    }

    # Baseline (S0) time per link: current plan transaction counts and bytes
    def baseline_time(link: Link):
        t = 0.0
        for s in meta['steps']:
            if s['kind'] != 'program_group':
                continue
            man = json.loads((PLAN_DIR / 'programs' / s['dir'] / 'manifest.json').read_text())
            t += link.T_seg_ms + man['model_bytes'] * link.c_w_ms_per_B
            t += len(s['calls']) * (link.T_frame_ms + (man['input_bytes'] + man['output_bytes']) * link.c_io_ms_per_B)
        t += xd['npu_ms'] + link.host_ms
        if link.name == 'pcie_now':
            t += xd['unattributed_ms'] - link.host_ms  # measured host post-op/glue outside layer timers
        return t

    scen = []
    def add(key, title, bytes_w, bytes_io, times, note, extra=None):
        row = {'key': key, 'title': title, 'weight_bytes': bytes_w, 'io_bytes': bytes_io,
               'total_bytes': bytes_w + bytes_io, 'times_ms': times, 'note': note}
        row.update(extra or {})
        scen.append(row)

    add('S0', '现状：逐层装载 + 激活回传主机', base['jtag_model_bytes'],
        base['jtag_input_bytes'] + base['jtag_output_bytes'],
        {k: baseline_time(v) for k, v in links.items()}, '实测分片计划（33 次装载 / 39 次 tile）')

    # P1: implemented resident-activation extension, traffic measured on the byte-accurate
    # SRAM mock by software/host/run_resident_resnet.py (bit-exact on 10 golden frames).
    if P1_SUMMARY_JSON.exists():
        p1 = next(r for r in json.loads(P1_SUMMARY_JSON.read_text())['rows'] if r['mode'] == 'resident')
        def p1_time(link: Link):
            t = p1['model_loads'] * link.T_seg_ms + p1['model_bytes'] * link.c_w_ms_per_B
            t += p1['starts'] * link.T_frame_ms + (p1['host_write_bytes'] + p1['host_read_bytes']) * link.c_io_ms_per_B
            t += xd['npu_ms'] + link.host_ms
            if link.name == 'pcie_now':
                t += xd['unattributed_ms'] - link.host_ms
            return t
        add('P1', 'P1 已实现：驻留区 + 可配置来源记录（第 2 阶段驻留，实测）', p1['model_bytes'],
            p1['host_write_bytes'] + p1['host_read_bytes'], {k: p1_time(v) for k, v in links.items()},
            f"实测 {p1['model_loads']} 次装载 / {p1['starts']} 次启动，10 帧逐位一致",
            {'segments': p1['model_loads']})

    segs_raw = schedule(layers, meta, raw_w)
    segs_huff = schedule(layers, meta, huff_w)
    segs_int2 = schedule(layers, meta, int2_w)

    def ng(segs, **kw):
        res = {k: frame_time(segs, v, io_bytes, **kw) for k, v in links.items()}
        return {k: r[0] for k, r in res.items()}, next(iter(res.values()))[1], next(iter(res.values()))[2]

    t, wb, ns = ng(segs_raw, overlap=False)
    add('S1', '+ 激活片上驻留（原地写 + 行缓冲融合 + 片上残差 Add），权重仍"先装后算"', wb, io_bytes, t,
        f'{len(segs_raw)} 个权重段，全部满足 16 KiB', {'segments': ns})
    t, wb, ns = ng(segs_raw, overlap=True)
    add('S2', '+ 权重流式双缓冲（传输与计算重叠）', wb, io_bytes, t, '字节不变，只改时间', {'segments': ns})
    t, wb, ns = ng(segs_huff, overlap=True)
    add('S3', '+ 片上无损 Huffman 权重解码（精度不变）', wb, io_bytes, t, '用真实 INT4 权重统计', {'segments': ns})
    t, wb, ns = ng(segs_int2, overlap=True)
    add('S3b', '  (敏感性) + 3x3 卷积改 INT2/t2', wb, io_bytes, t, '精度未验证，仅为流量上界', {'segments': ns})
    t, wb, ns = ng(segs_huff, overlap=True, batch=True)
    add('S4', f'+ 多帧批处理（每段按 SRAM 余量取 N<= {MAX_BATCH}）', wb, io_bytes, t, '吞吐口径，单帧延迟变长', {'segments': ns})

    mc = {k: multichip(layers, meta, huff_w, v, io_bytes) for k, v in links.items()}
    mcd = {k: multichip(layers, meta, huff_w, v, io_bytes, direct_link=True) for k, v in links.items()}
    first = next(iter(mc.values())); firstd = next(iter(mcd.values()))
    add('S5', f'多芯片 JTAG 菊花链（{first["chips"]} 颗，权重常驻，经主机转发激活）', 0, first['link_bytes_per_frame'],
        {k: v['throughput_ms_per_frame'] for k, v in mc.items()}, '吞吐口径；权重一次性装载',
        {'chips': first['chips'], 'chip_layers': first['chip_layers']})
    add('S5d', f'多芯片 + 芯片间直连（{firstd["chips"]} 颗，需额外管脚）', 0, firstd['link_bytes_per_frame'],
        {k: v['throughput_ms_per_frame'] for k, v in mcd.items()}, '吞吐口径；与 7 管脚约束冲突', {'chips': firstd['chips']})

    # validation of the time model against measurements
    validation = {
        'pcie_now_baseline_model_ms': baseline_time(links['PCIe XDMA 现有软件栈(校准)']),
        'pcie_now_baseline_measured_ms': xd['wall_ms'],
        'jtag_fit_max_abs_residual_ms_on_7_models': jt['max_abs_residual_ms'],
        'jtag_note': 'JTAG constants are fitted to the 7 zoo models and the ResNet-20 co-opt plan (42 loads / 51 tiles / 533,040 B, 4242 ms). The public plan modeled here was not run over JTAG.',
    }

    seg_table = [{'layers': s.layers, 'mode': s.mode, 'weight_bytes_raw': round(s.weight_bytes),
                  'act_footprint': s.act_footprint, 'resident_weights': round(s.resident_weights),
                  'sram_used': round(s.act_footprint + s.resident_weights + (s.chunk_bytes if s.mode == 'layer' else 0)),
                  'max_batch': max_batch(s), 'cycles': s.cycles} for s in segs_raw]
    tot_raw = sum(stats[n]['raw_weight_bytes'] for n in stats)
    tot_huff = sum(stats[n]['huffman_weight_bytes'] for n in stats)
    result = {
        'inputs': {'plan': str(PLAN_DIR.relative_to(ROOT)), 'xdma': str(XDMA_JSON.relative_to(ROOT)),
                   'ego1_models': str(EGO1_MODELS_JSON.relative_to(ROOT)), 'ego1_resnet': str(EGO1_RESNET_JSON.relative_to(ROOT))},
        'constants': {'sram_bytes': SRAM_BYTES, 'clk_hz': CLK_HZ, 'oc_chunk': OC_CHUNK, 'max_batch': MAX_BATCH},
        'calibration': {'xdma': {k: v for k, v in xd.items() if k not in ('layers', 'per_layer_bytes')}, 'jtag': jt},
        'validation': validation,
        'compute': {'npu_cycles_conv_fc_measured': sum(l.cycles for l in layers) - meta['add_cycles'],
                    'add_cycles_estimated': meta['add_cycles'],
                    'compute_ms_at_50mhz': sum(l.cycles for l in layers) / CLK_HZ * 1e3},
        'weights': {'raw_int4_bytes': tot_raw, 'huffman_bytes': tot_huff,
                    'huffman_ratio': tot_raw / tot_huff,
                    'mean_entropy_bits': sum(stats[n]['entropy_bits'] * stats[n]['n'] for n in stats) / sum(stats[n]['n'] for n in stats),
                    'zero_frac': sum(stats[n]['zero_frac'] * stats[n]['n'] for n in stats) / sum(stats[n]['n'] for n in stats),
                    'per_layer': stats},
        'segments_S1': seg_table,
        'scenarios': scen,
        'multichip': {'via_host': mc, 'direct': mcd},
        'assumptions': ASSUMPTIONS,
    }
    (out / 'results.json').write_text(json.dumps(result, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
    (out / 'REPORT.md').write_text(render(result, links), encoding='utf-8')
    print((out / 'REPORT.md').read_text())


def fmt_ms(v):
    return f'{v:,.0f}' if v >= 100 else f'{v:,.1f}' if v >= 10 else f'{v:.2f}'


def render(r, links):
    L = list(links)
    s0 = r['scenarios'][0]
    lines = ['# 下一代数据流：周期与流量模型（ResNet-20，16 KiB SRAM 固定）', '',
             f"由 `docs/tools/nextgen_dataflow_model.py` 生成。输入：`{r['inputs']['plan']}`、VC707 XDMA 逐层实测、EGo1 JTAG 10 MHz 实测。", '',
             '## 每帧流量与时间', '',
             '| 场景 | 权重 B | 输入/输出 B | 合计 B | 流量倍数 | ' + ' | '.join(f'{k} ms' for k in L) + ' |',
             '|---|---:|---:|---:|---:|' + '---:|' * len(L)]
    for sc in r['scenarios']:
        red = s0['total_bytes'] / sc['total_bytes'] if sc['total_bytes'] else float('inf')
        lines.append(f"| {sc['key']} {sc['title']} | {sc['weight_bytes']:,.0f} | {sc['io_bytes']:,.0f} | {sc['total_bytes']:,.0f} | {red:.1f}x | "
                     + ' | '.join(fmt_ms(sc['times_ms'][k]) for k in L) + ' |')
    lines += ['', '各列加速比（相对 S0）：', '',
              '| 场景 | ' + ' | '.join(L) + ' |', '|---|' + '---:|' * len(L)]
    for sc in r['scenarios'][1:]:
        lines.append(f"| {sc['key']} | " + ' | '.join(f"{s0['times_ms'][k] / sc['times_ms'][k]:.1f}x" for k in L) + ' |')
    v = r['validation']; c = r['calibration']; w = r['weights']
    lines += ['', '## 校准与验证', '',
              f"- PCIe 现状：模型 {v['pcie_now_baseline_model_ms']:.1f} ms，实测中位数 {v['pcie_now_baseline_measured_ms']:.1f} ms。",
              f"  拟合：每次模型装载 {c['xdma']['T_load_ms']:.3f} ms + {c['xdma']['c_load_ms_per_B']*1e6:.1f} ns/B；每个 tile 固定 {c['xdma']['T_tile_ms']:.2f} ms + {c['xdma']['c_io_ms_per_B']*1e6:.1f} ns/B。"
              f" 纯 DMA 只有 {c['xdma']['dma_ms_per_B']*1e6:.1f} ns/B，tile 固定开销主要来自主机运行时。",
              f"- JTAG 现状：每次装载 {c['jtag']['T_load_ms']:.1f} ms、每次推理 {c['jtag']['T_tile_ms']:.1f} ms 固定开销，{c['jtag']['c_ms_per_B']*1e3:.2f} us/B"
              f"（等效 {1/c["jtag"]["c_ms_per_B"]:.0f} KB/s）；7 个模型上最大残差 {v['jtag_fit_max_abs_residual_ms_on_7_models']:.1f} ms。{v['jtag_note']}",
              f"- 计算：Conv/FC 实测 {r['compute']['npu_cycles_conv_fc_measured']:,.0f} 周期 + 片上 Add 估计 {r['compute']['add_cycles_estimated']:,.0f} 周期 = {r['compute']['compute_ms_at_50mhz']:.2f} ms @50 MHz。",
              f"- 权重：INT4 原始 {w['raw_int4_bytes']:,} B，Huffman {w['huffman_bytes']:,} B（{w['huffman_ratio']:.2f}x），平均熵 {w['mean_entropy_bits']:.2f} bit，零值占比 {w['zero_frac']*100:.1f}%。",
              '', '## S1 调度（16 KiB 可行性）', '',
              '| 段 | 模式 | 权重 B | 激活驻留 B | SRAM 占用 B | 最大批 N |', '|---|---|---:|---:|---:|---:|']
    for s in r['segments_S1']:
        lines.append(f"| {'+'.join(s['layers'])} | {s['mode']} | {s['weight_bytes_raw']:,} | {s['act_footprint']:,} | {s['sram_used']:,} | {s['max_batch']} |")
    mc = r['multichip']['via_host'][L[0]]
    lines += ['', '## 多芯片划分', '', f"- {mc['chips']} 颗芯片，每帧跨芯片激活 {mc['cut_bytes_per_frame']:,} B。"]
    for i, c in enumerate(mc['chip_layers']):
        lines.append(f"  - 芯片 {i}: {', '.join(c)}")
    lines += ['', '## 假设', ''] + [f'- **{k}**：{v}' for k, v in r['assumptions'].items()] + ['']
    return '\n'.join(lines)


if __name__ == '__main__':
    main()
