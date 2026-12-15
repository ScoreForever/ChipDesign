"""Collect deployed S2 packed activations without changing any RTL or benchmark timings."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
from pathlib import Path
import tempfile

from benchmark_resident_chain import ROOT, Case, FtdiMpsseTransport, Npu, Sequencer, encode_tensor, measure
from benchmark_resident_spill import load_fixtures
from mpsse_sim import RtlFtdi
from software.compiler.ir import oracle_reference
from software.compiler.resident import HybridRuntime


def capture(args):
    image, fixtures, out, indices = args
    plan, frames, _, hashes = load_fixtures(fixtures)
    records = []
    with tempfile.TemporaryDirectory() as tmp:
        dev = RtlFtdi(image=image, root=ROOT, workdir=tmp, runner=None,
                      f_tck=1e6, sys_mhz=50, gap_ns=180000)
        tr = FtdiMpsseTransport(ftdi_dev=dev, fast=True, timeout=600)
        try:
            npu, seq = Npu(tr), Sequencer(tr)
            stage = HybridRuntime(npu, plan, sequenced=True, model_library=True)
            jobs = stage.jobs
            if len(jobs) != 11 or any(j.writes for j in jobs[1:]) or any(j.reads for j in jobs[:-1]):
                raise ValueError('expected the eleven-program S2 schedule without spills')
            names = ['s2_b0_c1', 's2_b0_ds', 's2_b0_ds', 's2_b0_out', 's2_b0_out',
                     's2_b1_c1', 's2_b1_out', 's2_b1_out', 's2_b2_c1', 's2_b2_out', 's2_b2_out']
            base, size, final = jobs[-1].stage_out
            for frame in indices:
                tensors = oracle_reference(plan.graph, frames[frame])
                offset, payload = stage._payload(jobs[0], *jobs[0].writes[0], tensors)
                if offset or len(payload) != 8192 or size != 4096:
                    raise ValueError('unexpected S2 boundary geometry')
                data = {stage.stage_input: payload}
                before = npu.read(0x2c)
                # Diagnostic reads only in this pass. Concatenate top/bottom in program order.
                for slot, (job, name) in enumerate(zip(jobs, names)):
                    npu.select_model(slot, expected_tag=stage.library['tag'])
                    m = job.package.manifest
                    part, = npu.run_resident([(0, payload)] if not slot else [],
                                            [(m['output_base'], m['output_bytes'])],
                                            sequenced=True, timeout=600)
                    data[name] = data.get(name, b'') + part
                if (npu.read(0x2c), npu.read(0x30)) != (before+11, before+11):
                    raise AssertionError('incomplete diagnostic frame')
                samples = []
                for name, raw in data.items():
                    desc = plan.tensor_descs[name]
                    expected = encode_tensor(tensors[name].ravel().tolist(), desc.dtype)
                    if raw != expected:
                        raise AssertionError(f'frame {frame}, tensor {name} differs from oracle')
                    role = 'in' if name == stage.stage_input else 'out' if name == final else 'resident'
                    path = f'{frame:02d}-{name}.bin'
                    (out/path).write_bytes(raw)
                    samples.append(dict(name=name, path=path, role=role, dtype=desc.dtype, shape=desc.shape,
                                        sha256=hashlib.sha256(raw).hexdigest()))
                # Re-run without taps on intermediate tensors for a clean warmed baseline.
                case = Case([j.package for j in jobs], payload, base, data[final])
                timing = measure(npu, seq, dev, case, 'auto', 'library')
                records.append(dict(frame=frame, samples=samples, timing=timing))
                print(frame, timing, flush=True)
        finally:
            tr.close()
    return records, hashes


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--verilated', type=Path, required=True)
    p.add_argument('--fixtures', type=Path, default=ROOT/'build/resnet20_public_vc707')
    p.add_argument('--out', type=Path, default=ROOT/'build/activation_eval')
    p.add_argument('--workers', type=int, choices=range(1,11), default=1)
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    batches = [(a.verilated.resolve(), a.fixtures, a.out, range(i,10,a.workers)) for i in range(a.workers)]
    with ProcessPoolExecutor(a.workers) as pool:
        results = list(pool.map(capture, batches))
    frames = sorted([r for batch, _ in results for r in batch], key=lambda r:r['frame'])
    evidence = dict(fixtures=results[0][1], frames=frames,
                    timing=dict(tck_hz=1000000, sys_hz=50000000, gap_us=180))
    (a.out/'capture.json').write_text(json.dumps(evidence, indent=2)+'\n')


if __name__ == '__main__':
    main()
