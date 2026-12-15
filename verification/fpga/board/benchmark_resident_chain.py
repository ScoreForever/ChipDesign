"""Compare resident program chains on the same EGo1 or Verilated JTAG pins."""
import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import random
from statistics import median
import struct
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT/'software/host'), str(ROOT/'hardware/npu/scripts'), str(ROOT)]
from nocpu_jtag import FtdiMpsseTransport, Npu, create_transport
from npu_program import compile_model, encode_tensor, reference
from npu_sequencer import Sequencer
from test_resident_activations import residual_block_chain, ChainRecorder
from test_command_sequencer import sequence_words


CHAIN_MODES = ('chain', 'compressed')
LIBRARY_MODES = ('library', 'library-legacy', *CHAIN_MODES)
HOST_CONTROL = ('legacy', 'library-legacy')


@dataclass
class Case:
    packages: list
    payload: bytes
    output_base: int
    expected: bytes


def residual_cases(size, count):
    full, first, jobs = residual_block_chain(h=size, w=size)
    packages = [compile_model(j['model'], placement=j['placement'], persist=j.get('persist', ()))
                for j in jobs]
    rng = random.Random(61214)
    for i in range(count):
        frame = first if i == 0 else [rng.randrange(-8, 8) for _ in first]
        expected = encode_tensor(reference(full, frame)['logits'], 'i32')
        yield Case(packages, encode_tensor(frame, 'i4'), packages[-1].manifest['output_base'], expected)


def resnet_cases(directory, count):
    from benchmark_resident_spill import load_fixtures
    from software.compiler.ir import oracle_reference
    from software.compiler.resident import HybridRuntime, SramMock
    plan, frames, _, _ = load_fixtures(directory)
    stage = HybridRuntime(Npu(SramMock()), plan)
    jobs = stage.jobs
    if (len(jobs) != 11 or len(jobs[0].writes) != 1 or any(j.writes for j in jobs[1:])
            or any(j.reads for j in jobs[:-1])):
        raise RuntimeError('expected the 11-program no-spill s2 schedule')
    base, length, name = jobs[-1].stage_out
    for frame in frames[:count]:
        tensors = oracle_reference(plan.graph, frame)
        off, payload = stage._payload(jobs[0], *jobs[0].writes[0], tensors)
        expected = encode_tensor(tensors[name].ravel().tolist(), plan.tensor_descs[name].dtype)
        if off or len(expected) != length:
            raise AssertionError('incompatible stage geometry')
        yield Case([j.package for j in jobs], payload, base, expected)


def run_jobs(npu, case, rice, mode):
    sizes = []
    for i, pkg in enumerate(case.packages):
        if mode in LIBRARY_MODES:
            npu.select_model(i)
            sizes.append(0)
        else:
            load = npu.load_model(pkg, rice=rice)
            sizes.append(load['payload_bytes'])
        writes = [(0, case.payload)] if i == 0 else []
        reads = [(case.output_base, len(case.expected))] if i == len(case.packages)-1 else []
        options = {} if mode in HOST_CONTROL else dict(sequenced=True)
        result = npu.run_resident(writes, reads, timeout=600, **options)
    return result[0], sizes


def measure(npu, seq, dev, case, rice, mode, chain=None):
    # Freeze all command words outside the timed interval for the full-script variants.
    script = None
    if mode in ('full', 'batched'):
        rec = ChainRecorder()
        _, sizes = run_jobs(Npu(rec), case, rice, 'legacy')
        script, _ = sequence_words(rec.rows, jobs=len(case.packages), output_words=(len(case.expected)+3)//4)
    before = npu.read(0x2c)
    start = dev.snapshot() if dev else time.perf_counter_ns()
    if mode in CHAIN_MODES:
        actual = npu.run_resident_chain(chain, case.payload, readback=(case.output_base, len(case.expected)),
                                        timeout=600, activation_compression=mode == 'compressed')
        sizes = []
    elif script is not None:
        opts = dict(batch_refills=True) if mode == 'batched' else {}
        state = seq.run(script, burst=True, poll_interval=0 if dev else 0.001, timeout=600, **opts)
        if state.word_count != len(script) or state.free_slots != 8 or state.busy:
            raise RuntimeError(f'bad terminal status: {state}')
        seq.clear()
        actual = npu.read_activation(case.output_base, len(case.expected))
    else:
        actual, sizes = run_jobs(npu, case, rice, mode)
    if dev:
        row = dict(ms=round((dev.time-start['time'])*1000, 6),
                   tcks=dev.tcks-start['tcks'], rtts=dev.rtts-start['rtts'])
    else:
        row = dict(ms=(time.perf_counter_ns()-start)/1e6)
    end = (before + len(case.packages)) & 0xffffffff
    if (npu.read(0x2c), npu.read(0x30)) != (end, end):
        raise AssertionError(f'{mode}: job count mismatch')
    if actual != case.expected:
        raise AssertionError(f'{mode}: output mismatch at byte {next((i for i,(a,b) in enumerate(zip(actual,case.expected)) if a!=b), len(actual))}')
    row.update(last_cycles=npu.read(0x38), model_bytes=sum(sizes),
               script_words=len(script) if script else (0 if mode in HOST_CONTROL or mode in CHAIN_MODES else 8*len(case.packages)))
    if mode in CHAIN_MODES:
        from npu_sequencer import CHAIN_CYCLES
        row.update(chain_cycles=npu.read(CHAIN_CYCLES), **npu.transport.last_activation_transfer)
    return row


def benchmark(tr, dev, cases, modes, rice, warmup):
    npu, seq = Npu(tr), Sequencer(tr)
    if npu.features() & 3 != 3:
        raise RuntimeError('requires resident activation and Rice extensions')
    rows = []
    install = chain = script_install = None
    for index, case in enumerate(cases):
        if any(m in LIBRARY_MODES for m in modes):
            if not index:
                programs = [(bytes(p.image), dict(p.manifest)) for p in case.packages]
                start = dev.snapshot() if dev else time.perf_counter_ns()
                install = npu.install_model_library(case.packages)
                if dev:
                    install.update(ms=round((dev.time-start['time'])*1000, 6),
                                   tcks=dev.tcks-start['tcks'], rtts=dev.rtts-start['rtts'])
                else:
                    install['ms'] = (time.perf_counter_ns()-start)/1e6
                if any(m in CHAIN_MODES for m in modes):
                    start = dev.snapshot() if dev else time.perf_counter_ns()
                    chain = npu.install_resident_chain()
                    script_install = dict(instructions=len(chain.slots), script_id=chain.script_id)
                    if dev:
                        script_install.update(ms=round((dev.time-start['time'])*1000, 6),
                                              tcks=dev.tcks-start['tcks'], rtts=dev.rtts-start['rtts'])
                    else:
                        script_install['ms'] = (time.perf_counter_ns()-start)/1e6
            elif programs != [(bytes(p.image), p.manifest) for p in case.packages]:
                raise ValueError('model set changed between frames')
        if warmup and not index:
            for mode in modes:
                measure(npu, seq, dev, case, rice, mode, chain)
        order = modes if index%2 == 0 else modes[::-1]
        measurements = {mode: measure(npu, seq, dev, case, rice, mode, chain) for mode in order}
        if len({r['model_bytes'] for k,r in measurements.items() if k not in LIBRARY_MODES}) > 1:
            raise AssertionError('unequal model payload')
        rows.append(dict(index=index, jobs=len(case.packages), host_write_bytes=len(case.payload),
                         host_read_bytes=len(case.expected), output_sha256=hashlib.sha256(case.expected).hexdigest(),
                         measurements=measurements))
        print(index, {k:v['ms'] for k,v in measurements.items()}, flush=True)
    medians = {mode: {key: median(r['measurements'][mode][key] for r in rows)
                      for key in rows[0]['measurements'][mode]} for mode in modes}
    result = dict(verified_frames=len(rows), median=medians, frames=rows)
    if install:
        result['install'] = install
    if script_install:
        result['script_install'] = script_install
    return result


def benchmark_io(tr, dev, cases):
    """Raw S2 input to SRAM and back, including handshakes but no inference."""
    npu = Npu(tr)
    rows = []
    for i, case in enumerate(cases):
        if i == 0:
            npu.install_model_library(case.packages)
            npu.select_model(0)
            base = npu.read(0x18)
            jobs = npu.read(0x2c)
        size = len(case.payload)
        words = struct.unpack(f'<{size // 4}I', case.payload)
        span = (1 << 31) | (size << 16)
        start = dev.snapshot() if dev else time.perf_counter()
        tr._prepare_sequenced_frame(0x20000 + base, words, span, resident_script=True)
        mid = dev.snapshot() if dev else time.perf_counter()
        data = npu.read_activation(base, size)
        end = dev.snapshot() if dev else time.perf_counter()
        if data != case.payload or npu.read(0x2c) != jobs:
            raise AssertionError(f'frame {i}: SRAM readback or job count mismatch')
        row = dict(index=i, payload_bytes=size, sha256=hashlib.sha256(data).hexdigest())
        for key, a, b in [('write', start, mid), ('read', mid, end)]:
            seconds = b['time'] - a['time'] if dev else b - a
            row[key] = dict(ms=seconds * 1000, MBps=size / seconds / 1e6)
            if dev:
                row[key].update({k: b[k] - a[k] for k in ('tcks', 'rtts', 'usb_writes')})
        rows.append(row)
    return dict(verified_frames=len(rows), frames=rows, io_only=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    backend = parser.add_mutually_exclusive_group(required=True)
    backend.add_argument('--verilated', type=Path)
    backend.add_argument('--ftdi-url')
    parser.add_argument('--case', choices=['8x8','16x16','resnet20-s2'], default='8x8')
    parser.add_argument('--fixtures', type=Path, default=ROOT/'build/resnet20_public_vc707')
    parser.add_argument('--frames', type=int, choices=range(1,11), default=3)
    parser.add_argument('--rice', choices=['off','on','auto'], default='auto')
    parser.add_argument('--modes', nargs='+', choices=['legacy','control',*LIBRARY_MODES,'full','batched'])
    parser.add_argument('--tck-khz', type=int, choices=[1000, 2000, 3000, 5000, 6000, 7500],
                        default=1000, help='above 1 MHz use the fast timing profile')
    parser.add_argument('--batch-stream', action='store_true', help='larger Fast-Stream transfers')
    parser.add_argument('--gap-us', type=int, default=180)
    parser.add_argument('--io-only', action='store_true', help='raw S2 input write/read bandwidth, no GO')
    parser.add_argument('--cold', action='store_true', help='omit per-mode warm-up')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    stage = args.case == 'resnet20-s2'
    if args.io_only and (not stage or args.modes):
        parser.error('--io-only requires --case resnet20-s2 without --modes')
    modes = args.modes or (['legacy','control'] if stage else ['legacy','control','full','batched'])
    if args.gap_us < 0 or len(set(modes)) != len(modes):
        parser.error('negative USB gap or duplicate modes')
    cases = resnet_cases(args.fixtures, args.frames) if stage else residual_cases(int(args.case.split('x')[0]), args.frames)
    with tempfile.TemporaryDirectory() as tmp:
        dev = None
        if args.verilated:
            from mpsse_sim import RtlFtdi
            dev = RtlFtdi(image=args.verilated.resolve(), root=ROOT, workdir=tmp, runner=None,
                          f_tck=args.tck_khz*1000, sys_mhz=50, gap_ns=args.gap_us*1000)
            tr = FtdiMpsseTransport(ftdi_dev=dev, fast=True, timeout=600,
                                     frequency=args.tck_khz*1000, batch_stream=args.batch_stream)
            close = tr.close
        else:
            tr, close = create_transport('mpsse', ftdi_url=args.ftdi_url, fast=True,
                                         tck_khz=args.tck_khz, batch_stream=args.batch_stream)
        try:
            if args.io_only:
                result = benchmark_io(tr, dev, cases)
            else:
                result = benchmark(tr, dev, cases, modes, {'off':False,'on':True,'auto':'auto'}[args.rice], not args.cold)
            result.update(backend='rtl' if dev else 'board', tck_hz=tr.frequency, sys_hz=tr.sys_clk_hz,
                          gap_us=args.gap_us if dev else None, case=args.case, rice=args.rice,
                          batch_stream=args.batch_stream, warmup=not (args.cold or args.io_only))
        finally:
            close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2)+'\n')


if __name__ == '__main__':
    main()
