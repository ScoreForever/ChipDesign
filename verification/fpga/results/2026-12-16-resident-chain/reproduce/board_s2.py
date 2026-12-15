import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path.cwd()
sys.path[:0] = [str(ROOT / "verification/fpga/board"),
                str(ROOT / "software/host"), str(ROOT)]
from benchmark_resident_chain import Case, benchmark, benchmark_io
from board_special import connect
from directed_s2_fixture import fixture
from nocpu_jtag import Npu
from software.compiler.resident import HybridRuntime, SramMock
from software.compiler.ir import oracle_reference
from software.compiler.runtime import encode_tensor_np


def cases():
    plan, frames = fixture()
    runner = HybridRuntime(Npu(SramMock()), plan)
    jobs = runner.jobs
    assert len(jobs) == 5
    assert len(jobs[0].writes) == 1 and not any(job.writes for job in jobs[1:])
    assert not any(job.reads for job in jobs[:-1])
    base, size, name = jobs[-1].stage_out
    for frame in [*frames, np.zeros_like(frames[0])]:
        reference = oracle_reference(plan.graph, frame)
        offset, payload = runner._payload(jobs[0], *jobs[0].writes[0], reference)
        expected = encode_tensor_np(reference[name].ravel(), runner.plan.tensor_descs[name].dtype)
        assert offset == 0 and len(payload) == 8192 and len(expected) == size == 4096
        yield Case([job.package for job in jobs], payload, base, expected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--tck-khz", type=int, required=True)
    parser.add_argument("--batch-stream", action="store_true")
    parser.add_argument("--io-only", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    inputs = list(cases())
    npu, close = connect(options.tck_khz, options.batch_stream)
    try:
        transport = npu.transport
        if options.io_only:
            result = benchmark_io(transport, None, inputs)
        else:
            result = benchmark(transport, None, inputs, ["legacy", "chain", "compressed"], "auto", False)
            assert any(frame["measurements"]["compressed"]["input_packed"] for frame in result["frames"])
        result.update(backend="board", tck_hz=transport.frequency, batch_stream=options.batch_stream,
                      case="directed-s2-five-program", passed=True)
        options.output.write_text(json.dumps(result, indent=2) + "\n")
        print(f"PASS {result['verified_frames']} directed S2 frames at {transport.frequency} Hz", flush=True)
    finally:
        close()
