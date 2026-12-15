"""Resident-activation execution (hardware feature bit 0: SCRATCH_BASE / HOST_SPAN).

Three pieces:

* ``SramMock`` -- an in-process NPU whose 16 KiB activation SRAM is modeled byte for byte,
  including the shared model tail, the MODEL_COMMIT provenance scratch and every
  materialized intermediate. Residency bugs (a scratch, model image or temporary landing
  on data a later job needs) corrupt results here exactly as they would on silicon.
* ``resnet_stage_jobs`` -- builds the resident job chain for one ResNet stage of
  16x16x32 basic blocks (ResNet-20 stage 2) from the GraphIR, with a fixed SRAM layout
  that fits the 16 KiB envelope without in-place convolution or channel-strided output.
* ``HybridRuntime`` -- runs a TiledPlan, replacing the stage's per-layer program groups
  and host residual Adds with the resident chain.

Layout of the 16x16x32 stage (T = 4096 B per tensor, R = 256 B per row):

    [0, T)        block temporary C (output of c1), read by c2 through 9-row windows
    [T, 2T)       block input / skip X; block output is written in place over it
    [2T, 2T+T/2)  c2 half-output temporary (i4) before the residual Add
    [T+6R, T+6R+8192)  input of the split s2_b0 downsampling block

For the unpadded stride-2 s2_b0 projection, c1 runs first. The projection writes
its first six output rows into the gap after C, then writes the other ten into
input rows that the first projection has consumed. The two half-height Adds
read the resulting contiguous skip. Other downsampling blocks use a host spill.
c2 + Add exceeds the 16 KiB envelope as one job (C + X + tmp + 4.8 KiB weights), so it
runs as two half-height jobs that reuse the same weights (one extra 4.8 KiB load each).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import sys
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT / 'software/host',):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import npu_program as abi  # noqa: E402
from nocpu_jtag import Op  # noqa: E402
from rice_codec import decode_stream  # noqa: E402
from .ir import GraphIR  # noqa: E402
from .runtime import (NpuBackend, TiledRuntime, decode_tensor_np, encode_tensor_np,  # noqa: E402
                      _TELEMETRY)
from .tiler import HostPostOp, ProgramGroup, TiledPlan, _node_to_abi_dict  # noqa: E402

SRAM = 16384


# ----------------------------------------------------------------------------- SRAM-accurate mock

class SramMock:
    """Mailbox-protocol NPU over one shared 16 KiB SRAM (activations low, model image high).

    Programs are executed with npu_program.reference; every allocated tensor of the
    program is written to its manifest address in program order, the model image is
    written into the SRAM tail and MODEL_COMMIT fills the provenance scratch with a
    poison pattern, so any overlap with data still needed is observable."""
    supports_pipeline_rpc = False
    is_mock = True

    def __init__(self, *, rice=False):
        self.mem = bytearray(SRAM)
        self.regs = {0: abi.ABI, 0x50: SRAM, 0x54: 8192, 0x58: (8 << 16) | 8, 0x5c: 1024, 0x60: 128,
                     0x6c: abi.NUMERIC_FORMAT, 0x78: 0, 0x7c: 0, 0x80: 3 if rice else 1}
        self.registry: dict[str, dict] = {}
        self.active = None
        self.model_words = []
        self.model_window = None
        self.model_valid = self.done = False
        self.input_cursor = None
        self.burst_addr = 0
        self.stats = dict(model_loads=0, model_bytes=0, model_image_bytes=0, rice_model_loads=0,
                          host_write_bytes=0, host_read_bytes=0, starts=0, commands=0)

    def register(self, model: dict, package: abi.Package) -> None:
        self.registry[hashlib.sha256(package.image).hexdigest()] = model

    # protocol -------------------------------------------------------------
    def exchange(self, op, addr=0, data=0):
        self.stats['commands'] += 1
        op = Op(op)
        if op in (Op.READ, Op.WRITE):
            self.burst_addr = addr + 4
        if op == Op.READ:
            return self._read(addr)
        if op == Op.WRITE:
            self._write(addr, data); return 0
        if op == Op.MODEL_BEGIN:
            self.model_valid = False; self.model_words = []; self.regs[0x78] = 0; self.regs[0x7c] = 0
            self.model_window = None
        elif op == Op.MODEL_COMMIT:
            coded = self.model_window == 0x30000
            if coded:
                image = decode_stream(self.model_words, self.regs[0x10])
            else:
                image = b''.join(w.to_bytes(4, 'little') for w in self.model_words)
            if len(image) != self.regs[0x10]:
                raise RuntimeError('mock: incomplete model')
            key = hashlib.sha256(image).hexdigest()
            if key not in self.registry:
                raise RuntimeError('mock: unregistered model image')
            self.active = (self.registry[key], image)
            sb = self.regs.get(0x78, 0); n = 4 * (self.regs[0x14] + 1)
            if sb + n > SRAM - len(image):
                raise RuntimeError('mock: scratch outside usable SRAM')
            self.mem[sb:sb + n] = b'\xa5' * n             # provenance records clobber the scratch
            self.mem[SRAM - len(image):] = image             # shared tail
            self.model_valid = True
            self.stats['model_loads'] += 1
            self.stats['model_bytes'] += 4 * len(self.model_words)
            self.stats['model_image_bytes'] += len(image)
            self.stats['rice_model_loads'] += int(coded)
        elif op == Op.INPUT_BEGIN:
            span = self.regs.get(0x7c, 0)
            off, length = (span & 0xffff, (span >> 16) & 0x7fff) if span >> 31 else (0, self.regs[0x1c])
            if off + length > self.regs[0x1c]:
                raise RuntimeError('mock: host span outside the input span')
            self.input_cursor = [self.regs[0x18] + off, length, 0]
        elif op == Op.INPUT_COMMIT:
            if self.input_cursor[2] < self.input_cursor[1]:
                raise RuntimeError('mock: incomplete input')
            self.input_cursor = None
        elif op == Op.START:
            self._run(); self.stats['starts'] += 1; return 1
        elif op == Op.ACK:
            self.done = False
        elif op == Op.RESET:
            self.model_valid = self.done = False
        return 0

    def burst_write(self, words):
        for w in words:
            self._write(self.burst_addr, w); self.burst_addr += 4

    def burst_read(self, count):
        out = []
        for _ in range(count):
            out.append(self._read(self.burst_addr)); self.burst_addr += 4
        return out

    def _read(self, addr):
        if addr == 4:
            return (2 if self.model_valid else 0) | (8 if self.done else 0)
        if 0x20000 <= addr < 0x20000 + SRAM:
            at = addr - 0x20000
            self.stats['host_read_bytes'] += 4
            return int.from_bytes(self.mem[at:at + 4], 'little')
        return self.regs.get(addr, 0)

    def _write(self, addr, data):
        data &= 0xffffffff
        if 0x10000 <= addr < 0x12000 or 0x30000 <= addr < 0x34000:
            window = addr & 0xf0000
            if window == 0x30000 and not self.regs[0x80] & 2:
                raise RuntimeError('mock: Rice model load is disabled')
            if self.model_window not in (None, window) or addr != window + 4 * len(self.model_words):
                raise RuntimeError('mock: non-sequential model write')
            self.model_window = window
            self.model_words.append(data)
        elif 0x20000 <= addr < 0x20000 + SRAM:
            cur = self.input_cursor
            if cur is None:
                raise RuntimeError('mock: activation write outside an input transaction')
            at = addr - 0x20000
            if at != cur[0] + cur[2]:
                raise RuntimeError('mock: non-sequential input write')
            n = min(4, cur[1] - cur[2])
            self.mem[at:at + n] = data.to_bytes(4, 'little')[:n]
            cur[2] += 4; self.stats['host_write_bytes'] += n
        else:
            self.regs[addr] = data

    def _run(self):
        model, image = self.active
        m = self._manifest_of(model, image)
        tensors = m['tensors']

        def load(name):
            t = tensors[name]
            return list(abi.decode_tensor(bytes(self.mem[t['base']:t['base'] + t['bytes']]), t['dtype'],
                                          int(np.prod(t['shape']))))
        if 'input2' in model:
            # The compiler packs both host inputs into SRAM. The scalar ABI
            # reference accepts the second seed through its resident argument.
            model = dict(model)
            model['resident'] = [*model.get('resident', ()), model.pop('input2')]
        resident = {r['name']: load(r['name']) for r in model.get('resident', [])}
        values = abi.reference(model, load(model['input']['name']), resident=resident)
        seed = {model['input']['name']} | set(resident)
        for name, t in tensors.items():               # dict order = allocation order
            if name in seed:
                continue
            payload = abi.encode_tensor(values[name], t['dtype'])
            self.mem[t['base']:t['base'] + len(payload)] = payload
        self.done = True

    _manifest_cache: dict = {}

    def _manifest_of(self, model, image):
        key = hashlib.sha256(image).hexdigest()
        hit = self._manifest_cache.get(key)
        if hit is None:
            raise RuntimeError('mock: manifest not registered')
        return hit

    def register_package(self, model: dict, package: abi.Package) -> None:
        self.register(model, package)
        self._manifest_cache[hashlib.sha256(package.image).hexdigest()] = package.manifest


# ----------------------------------------------------------------------------- job chain

@dataclass
class Job:
    name: str
    model: dict
    package: abi.Package
    writes: list[tuple[str, str]] = field(default_factory=list)  # (tensor in job, host buffer name)
    reads: list[tuple[str, str]] = field(default_factory=list)   # (tensor in job, host buffer name)


def _nodes_by_output(graph: GraphIR) -> dict:
    return {n.output: n for n in graph.nodes}


def _abi(graph_nodes, out, **override) -> dict:
    row = _node_to_abi_dict(graph_nodes[out])
    row = {k: (list(v) if isinstance(v, np.ndarray) else v) for k, v in row.items()}
    row.update(override)
    return row


def _row_window_conv(conv: dict, src: str, dst: str, top: bool) -> dict:
    p = list(conv['pads'])
    conv = dict(conv, input=src, output=dst)
    conv['pads'] = [p[0], p[1], 0, p[3]] if top else [0, p[1], p[2], p[3]]
    return conv


def resnet_stage_jobs(graph: GraphIR, stage: str, blocks: list[str], stage_input: str, *,
                      split_downsample: bool = True) -> list[Job]:
    """Resident job chain for one stage of 3x3 basic blocks with a 16x16x32 working shape."""
    N = _nodes_by_output(graph)
    shape = {}
    from .ir import infer_tensors
    td = infer_tensors(graph)
    for k, v in td.items():
        shape[k] = (list(v.shape), v.dtype)
    H, W, C = shape[f'{blocks[0]}_out'][0]
    T = H * W * C // 2; R = W * C // 2; half = H // 2
    assert (H, W, C) == (16, 16, 32) and T == 4096, 'layout is specific to the 16x16x32 stage'

    def decl(name, real, rows=None, row0=0):
        s, d = shape[real]
        s = [rows if rows is not None else s[0], s[1], s[2]]
        return dict(name=name, shape=s, dtype=d)

    jobs: list[Job] = []

    def add_job(name, model, placement, persist=(), writes=(), reads=(), reserved=()):
        pkg = abi.compile_model(model, placement=placement, persist=persist, reserved=reserved)
        jobs.append(Job(name, model, pkg, list(writes), list(reads)))

    C_BASE, X_BASE = 0, T
    for bi, blk in enumerate(blocks):
        has_ds = f'{blk}_ds_i32' in N
        c1 = _abi(N, f'{blk}_c1_i32'); q1 = _abi(N, f'{blk}_c1')
        c2 = _abi(N, f'{blk}_c2_i32'); q2 = _abi(N, f'{blk}_c2')
        add = _abi(N, f'{blk}_add_i32'); qa = _abi(N, f'{blk}_out')
        skip_real = add['input']                       # graph Add inputs: [skip, conv branch]
        skip_written = False
        if has_ds:
            xin = stage_input
            ds = _abi(N, f'{blk}_ds_i32'); qd = _abi(N, f'{blk}_ds')
            input_shape, input_dtype = shape[xin]
            split_projection = (
                split_downsample and blk == 's2_b0'
                and input_shape == [32, 32, 16] and input_dtype in ('i4', 'u4')
                and abi.pair(ds.get('kernel', 3), 'kernel') == (1, 1)
                and abi.pair(ds.get('stride', 1), 'stride') == (2, 2)
                and not any(ds.get('pads', ()))
            )
            if split_projection:
                first_rows = 6
                first_tile = first_rows * R
                input_base = X_BASE + first_tile
                input_rows, input_width, input_channels = input_shape
                input_row_bytes = input_width * input_channels // 2
                first_input_rows = 2 * first_rows
                rest_input_rows = input_rows - first_input_rows
                rest_input_base = input_base + first_input_rows * input_row_bytes
                add_job(f'{blk}.c1', dict(input=decl('X', xin), nodes=[dict(c1, input='X'), dict(q1, output='C')]),
                        {'X': input_base, 'C': C_BASE}, writes=[('X', xin)])
                projection = [dict(ds, input='X'), dict(qd, output='D')]
                add_job(f'{blk}.ds.first', dict(input=decl('X', xin, first_input_rows), nodes=projection),
                        {'X': input_base, 'D': X_BASE},
                        reserved=[(C_BASE, T), (rest_input_base, rest_input_rows * input_row_bytes)])
                add_job(f'{blk}.ds.rest', dict(input=decl('X', xin, rest_input_rows), nodes=projection),
                        {'X': rest_input_base, 'D': X_BASE + first_tile},
                        reserved=[(C_BASE, T + first_tile)])
            else:
                add_job(f'{blk}.ds', dict(input=decl('X', xin), nodes=[dict(ds, input='X'), dict(qd, output='D')]),
                        {'X': X_BASE, 'D': C_BASE}, persist={'X'}, writes=[('X', xin)], reads=[('D', skip_real)])
                add_job(f'{blk}.c1', dict(input=decl('X', xin), nodes=[dict(c1, input='X'), dict(q1, output='C')]),
                        {'X': X_BASE, 'C': C_BASE})
                skip_written = True
        else:
            add_job(f'{blk}.c1', dict(input=decl('X', skip_real), nodes=[dict(c1, input='X'), dict(q1, output='C')]),
                    {'X': X_BASE, 'C': C_BASE}, persist={'X'})
        for top in (True, False):
            r0 = 0 if top else half - 1                # 9-row window incl. one halo row
            win = decl('Cw', f'{blk}_c1', rows=half + 1)
            sk_mine = decl('Sh', skip_real, rows=half)
            sk_other = decl('So', skip_real, rows=half)
            nodes = [_row_window_conv(c2, 'Cw', 'b32', top), dict(q2, input='b32', output='b'),
                     dict(add, input='Sh', input2='b', output='a32'), dict(qa, input='a32', output='Y')]
            mine = X_BASE + (0 if top else half * R); other = X_BASE + (half * R if top else 0)
            placement = {'Cw': C_BASE + r0 * R, 'Sh': mine, 'Y': mine}
            model = dict(input=win, resident=[sk_mine] + ([sk_other] if top else []), nodes=nodes)
            if top:
                placement['So'] = other
            writes = [('Sh', f'{skip_real}@top'), ('So', f'{skip_real}@bot')] if (top and skip_written) else []
            reads = [] if top or bi + 1 < len(blocks) else [('__stage_out__', f'{blk}_out')]
            # top job: rows of C outside its window are still needed by the bottom job;
            # bottom job: must not place its temporary/scratch over the finished top half
            keep = [(C_BASE + (half + 1) * R, T - (half + 1) * R)] if top else [(X_BASE, half * R)]
            add_job(f'{blk}.c2add.{"top" if top else "bot"}', model, placement,
                    persist={'So'} if top else (), writes=writes, reads=reads, reserved=keep)
    jobs[-1].stage_out = (X_BASE, T, f'{blocks[-1]}_out')
    return jobs


# ----------------------------------------------------------------------------- hybrid runtime

class HybridRuntime:
    """TiledPlan with a resident stage. Opt in to one on-chip control segment
    per program with sequenced=True on a Fast-Stream MPSSE transport.
    model_library=True installs this stage once on a compatible FPGA.
    resident_script=True additionally runs a no-spill stage in one GO.
    activation_compression=True enables that mode with lossless FPGA transport."""

    def __init__(self, npu, plan: TiledPlan, stage: str = 's2', mock: SramMock | None = None, *,
                 rice='auto', split_downsample: bool = True, sequenced: bool = False,
                 model_library: bool = False, resident_script: bool = False,
                 activation_compression: bool = False):
        self.activation_compression = activation_compression
        resident_script = resident_script or activation_compression
        self.sequenced = sequenced
        self.npu = npu; self.plan = plan; self.stage = stage
        self.backend = NpuBackend(npu, read_cycles=not getattr(npu.transport, 'is_mock', False), rice=rice)
        self.tiled = TiledRuntime(self.backend)
        names = [n.output for n in plan.graph.nodes]
        self.blocks = sorted({o.rsplit('_', 1)[0] for o in names if o.startswith(stage + '_b') and o.endswith('_out')})
        first = [s for s in plan.steps if isinstance(s, ProgramGroup) and s.layer_name.startswith(stage + '_')][0]
        self.stage_input = first.calls[0].src_name
        self.jobs = resnet_stage_jobs(plan.graph, stage, self.blocks, self.stage_input,
                                     split_downsample=split_downsample)
        if mock is not None:
            for s in plan.steps:
                if isinstance(s, ProgramGroup):
                    mock.register_package(s.sub_model, s.package)
            for j in self.jobs:
                mock.register_package(j.model, j.package)
        self.stats = dict(resident_jobs=len(self.jobs))
        if resident_script:
            first = self.jobs[0]
            if (len(first.writes) != 1 or any(j.writes for j in self.jobs[1:])
                    or any(j.reads for j in self.jobs[:-1])
                    or self.jobs[-1].reads != [('__stage_out__', self.jobs[-1].stage_out[2])]):
                raise ValueError('resident script requires a no-spill stage')
            manifest = first.package.manifest
            tensor = manifest['tensors'][first.writes[0][0]]
            if (tensor['base'], tensor['bytes']) != (manifest['input_base'], manifest['input_bytes']):
                raise ValueError('resident script requires one complete input')
        self.library = (npu.install_model_library(j.package for j in self.jobs)
                        if model_library or resident_script else None)
        self.chain = npu.install_resident_chain() if resident_script else None

    def _in_stage(self, step) -> bool:
        if isinstance(step, ProgramGroup):
            return step.layer_name.startswith(self.stage + '_')
        return step.output.startswith(self.stage + '_')

    def _payload(self, job: Job, tensor: str, src: str, buffers) -> tuple[int, bytes]:
        m = job.package.manifest
        t = m['tensors'][tensor]
        name, _, part = src.partition('@')
        arr = np.asarray(buffers[name])
        if part:
            h = arr.shape[0] // 2
            arr = arr[:h] if part == 'top' else arr[h:]
        return t['base'] - m['input_base'], encode_tensor_np(arr.reshape(-1), t['dtype'])

    def run(self, frame) -> tuple[np.ndarray, dict]:
        plan = self.plan
        buffers = {plan.graph.input.name: np.asarray(frame, dtype=np.int64).reshape(plan.graph.input.shape)}
        done_stage = False
        for step in plan.steps:
            if self._in_stage(step):
                if not done_stage:
                    self._run_stage(buffers); done_stage = True
                continue
            self.tiled._run_step(plan, step, buffers)
        return buffers[plan.graph.output], dict(self.stats)

    def _run_stage(self, buffers):
        td = self.plan.tensor_descs
        if self.chain is not None:
            first = self.jobs[0]
            _, payload = self._payload(first, *first.writes[0], buffers)
            base, size, dst = self.jobs[-1].stage_out
            self.backend.resident_key = None
            raw = self.npu.run_resident_chain(self.chain, payload, readback=(base, size),
                                              activation_compression=self.activation_compression)
            d = td[dst]
            buffers[dst] = decode_tensor_np(raw, d.dtype, int(np.prod(d.shape))).reshape(d.shape)
            return
        for slot, job in enumerate(self.jobs):
            if self.library is None:
                self.npu.load_model(job.package, rice=self.backend.rice)
            else:
                self.npu.select_model(slot, expected_tag=self.library['tag'])
            writes = [self._payload(job, t, src, buffers) for t, src in job.writes]
            reads = []
            for t, dst in job.reads:
                if t == '__stage_out__':
                    base, n, _ = job.stage_out
                else:
                    base, n = job.package.manifest['tensors'][t]['base'], job.package.manifest['tensors'][t]['bytes']
                reads.append((base, n))
            if self.sequenced:
                got = self.npu.run_resident(writes=writes, reads=reads, sequenced=True)
            else:
                got = self.npu.run_resident(writes=writes, reads=reads)
            for (t, dst), raw in zip(job.reads, got):
                d = td[dst]
                buffers[dst] = decode_tensor_np(raw, d.dtype, int(np.prod(d.shape))).reshape(d.shape)
        self.backend.resident_key = None   # the plan's next program must be reloaded
