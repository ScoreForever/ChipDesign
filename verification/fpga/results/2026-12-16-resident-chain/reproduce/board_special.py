import argparse
import json
import random
import struct
import sys
import unittest
from pathlib import Path

from pyftdi.ftdi import Ftdi

ROOT = Path.cwd()
sys.path[:0] = [str(ROOT / "verification/fpga/board"), str(ROOT / "software/host"), str(ROOT)]
Ftdi.PRODUCT_IDS = {0x0403: {"232h": 0x6014}}

import check_activation_codec as activation
import check_model_library as library
from benchmark_resident_chain import Npu, residual_cases
from nocpu_jtag import Op, create_transport
from npu_sequencer import Sequencer

URL = "ftdi://ftdi:232h:210512180081/1"

def connect(tck_khz, batch_stream):
    transport, close = create_transport("mpsse", ftdi_url=URL, fast=True, tck_khz=tck_khz,
                                        batch_stream=batch_stream)
    try:
        npu = Npu(transport)
        npu.command(Op.RESET)
        Sequencer(transport).clear()
    except BaseException:
        close()
        raise
    return npu, close

def sram_check(tck_khz, batch_stream):
    npu, close = connect(tck_khz, batch_stream)
    try:
        counters = (npu.read(0x2c), npu.read(0x30))
        model = next(residual_cases(16, 1)).packages[0]
        npu.install_model_library([model])
        npu.select_model(0)
        base, size = npu.read(0x18), npu.read(0x1c)
        assert size > 0 and size % 4 == 0
        rng = random.Random(61215)
        payloads = (bytes(size), bytes([255]) * size, rng.randbytes(size))
        for data in payloads:
            words = struct.unpack(f"<{size//4}I", data)
            npu.transport._prepare_sequenced_frame(0x20000 + base, words, (1 << 31) | (size << 16),
                                                    resident_script=True)
            assert npu.read_activation(base, size) == data, "SRAM byte mismatch"
        assert (npu.read(0x2c), npu.read(0x30)) == counters, "SRAM write launched a job"
        return {"tck_hz": npu.transport.frequency, "batch_stream": batch_stream,
                "patterns": len(payloads), "bytes_per_pattern": size, "passed": True}
    finally:
        close()

class RelativeCounterNpu(Npu):
    """Model a fresh testbench while reading real monotonic hardware counters."""

    def __init__(self, transport):
        self.counter_origin = {}
        super().__init__(transport)
        self.counter_origin = {address: self.read(address) for address in (0x2c, 0x30)}

    def read(self, address):
        actual = super().read(address)
        return (actual - self.counter_origin.get(address, 0)) & 0xffffffff


def outcomes(tck_khz, batch_stream):
    class ActivationBoard(activation.ActivationTests):
        def setUp(self):
            npu, close = connect(tck_khz, batch_stream)
            self.addCleanup(close)
            self.n = RelativeCounterNpu(npu.transport)
            self.case = next(residual_cases(16, 1))
            self.n.install_model_library(self.case.packages)
            self.chain = self.n.install_resident_chain()
            self.n.select_model(0)
            self.base, self.size = self.n.read(0x18), self.n.read(0x1c)
            self.assertEqual(self.n.read(activation.codec.ID), activation.codec.SIGNATURE)

    class LibraryBoard(library.LibraryTests):
        def setUp(self):
            npu, close = connect(tck_khz, batch_stream)
            self.addCleanup(close)
            self.n = RelativeCounterNpu(npu.transport)
            self.case = next(residual_cases(8, 1))

    activation.FIXTURES = None
    suite = unittest.TestSuite()
    suite.addTests(ActivationBoard(name) for name in
                   ("test_wire_roundtrip", "test_invalid_streams", "test_chain_and_bypass"))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(LibraryBoard))
    result = unittest.TextTestRunner(verbosity=2, failfast=True).run(suite)
    return {"tck_khz": tck_khz, "batch_stream": batch_stream, "tests_run": result.testsRun,
            "failed": [str(case) for case, _ in result.failures + result.errors], "passed": result.wasSuccessful()}

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", choices=["sram", "special"])
    parser.add_argument("--tck-khz", type=int, required=True)
    parser.add_argument("--batch-stream", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    check = sram_check if options.suite == "sram" else outcomes
    result = check(options.tck_khz, options.batch_stream)
    options.output.write_text(json.dumps(result, indent=2) + "\n")
    print(result, flush=True)
    sys.exit(0 if result["passed"] else 1)
