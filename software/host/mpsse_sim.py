"""Virtual FT232H for FtdiMpsseTransport: MPSSE byte stream -> JTAG pins -> npu_jtag_transport model.

``VirtualFtdi`` implements the subset of pyftdi.Ftdi used by FtdiMpsseTransport
(write_data, read_data_bytes, close). It interprets MPSSE opcodes bit by bit, drives a
cycle-level Python port of hardware/soc/rtl/control/npu_jtag_transport.sv (TAP, IR 01h/
12h/13h/14h/15h/16h, sticky overrun, stream counters) and hands mailbox requests to a
backend with the nocpu_jtag.Op protocol (e.g. compiler.resident.SramMock).

It also keeps a virtual clock so host-protocol variants can be compared: every TCK costs
1/f_tck, every USB round trip (a read after a write) costs ``rtt_s``, and a mailbox
request completes ``latency_tcks(op)`` TCKs after it is issued. NPU jobs finish
``job_seconds`` after START (looked up from the committed model image).

Optionally records the pin stimulus (tms, tdi) and the sampled TDO of every TCK so the
same sequence can be replayed on the RTL (tb_npu_pin_replay.sv) and compared bit by bit.
"""
from __future__ import annotations

import hashlib
import math


TLR, RTI, SDR, CDR, SHDR, E1DR, PDR, E2DR, UDR, SIR, CIR, SHIR, E1IR, PIR, E2IR, UIR = range(16)
NEXT = {TLR: (RTI, TLR), RTI: (RTI, SDR), SDR: (CDR, SIR), CDR: (SHDR, E1DR), SHDR: (SHDR, E1DR),
        E1DR: (PDR, UDR), PDR: (PDR, E2DR), E2DR: (SHDR, UDR), UDR: (RTI, SDR), SIR: (CIR, TLR),
        CIR: (SHIR, E1IR), SHIR: (SHIR, E1IR), E1IR: (PIR, UIR), PIR: (PIR, E2IR), E2IR: (SHIR, UIR),
        UIR: (RTI, SDR)}
M72 = (1 << 72) - 1
M32 = (1 << 32) - 1


class TapModel:
    """Python port of npu_jtag_transport's TCK domain (posedge update, negedge TDO)."""

    def __init__(self, backend, idcode=1, latency=lambda op: 4):
        self.backend = backend; self.idcode = idcode; self.latency = latency
        self.tap = TLR; self.ir = 1; self.ir_shift = 1; self.dr = 0
        self.req_payload = 0; self.pending = False; self.have_reply = False; self.overrun = False
        self.reply_data = 0; self.reply_error = 0
        self.burst_word = 0; self.burst_request = False; self.burst_error_pending = False
        self.stream_cnt = 0; self.td_o = 0
        self.countdown = 0; self.inflight = None

    def _issue(self, payload, burst):
        self.req_payload = payload; self.pending = True; self.have_reply = False
        self.burst_word = (self.burst_word + 1) & ((1 << 30) - 1); self.burst_request = burst
        op = (payload >> 64) & 255
        self.inflight = payload; self.countdown = self.latency(op)

    def _complete(self):
        payload = self.inflight
        op, addr, data = (payload >> 64) & 255, (payload >> 32) & M32, payload & M32
        try:
            value = self.backend.exchange(op, addr, data) or 0; err = 0
        except Exception as e:                    # backend protocol error -> NPU error code
            value = 0; err = getattr(e, 'npu_error', 5)
        return value & M32, err

    def posedge(self, tms, tdi):
        old = dict(tap=self.tap, ir=self.ir, dr=self.dr, pending=self.pending,
                   stream_cnt=self.stream_cnt, burst_error_pending=self.burst_error_pending,
                   reply_error=self.reply_error, reply_data=self.reply_data, have_reply=self.have_reply)
        self.tap = NEXT[old['tap']][tms]
        # sticky overrun from a burst reply carrying an error
        self.burst_error_pending = False
        if old['burst_error_pending'] and old['reply_error'] != 0:
            self.overrun = True
        if old['pending']:
            if self.countdown <= 0:
                self.pending = False; self.have_reply = True
                self.reply_data, self.reply_error = self._complete()
                self.burst_error_pending = self.burst_request
            else:
                self.countdown -= 1
        t = old['tap']; ir = old['ir']; dr = old['dr']; pend = old['pending']
        if t == TLR:
            self.ir = 1; self.overrun = False; self.burst_error_pending = False
        elif t == CIR:
            self.ir_shift = 0b00101
        elif t == SHIR:
            self.ir_shift = (tdi << 4) | (self.ir_shift >> 1)
        elif t == UIR:
            self.ir = self.ir_shift
        elif t == CDR:
            self.stream_cnt = 0
            if ir == 1:
                self.dr = self.idcode
            elif ir == 0x12:
                ovr = self.overrun or (old['burst_error_pending'] and old['reply_error'] != 0)
                self.dr = (int(old['have_reply']) << 71) | (int(pend) << 70) | (int(ovr) << 69) | \
                          (old['reply_error'] << 64) | (((self.req_payload >> 32) & M32) << 32) | old['reply_data']
            elif ir == 0x14:
                self.dr = old['reply_data']
            elif ir == 0x16:
                self.dr = old['reply_data']
                if pend: self.overrun = True
                else: self._issue((1 << 64) | (self.burst_word << 34), True)
            else:
                self.dr = 0
        elif t == SHDR:
            if ir == 0x12:
                self.dr = (tdi << 71) | (dr >> 1)
            elif ir in (1, 0x13, 0x14):
                self.dr = (tdi << 31) | ((dr & M32) >> 1)
            elif ir == 0x15:
                self.dr = (tdi << 31) | ((dr & M32) >> 1)
                self.stream_cnt = (old['stream_cnt'] + 1) & 31
                if old['stream_cnt'] == 31:
                    if pend: self.overrun = True
                    else: self._issue((2 << 64) | (self.burst_word << 34) | (tdi << 31) | ((dr & M32) >> 1), True)
            elif ir == 0x16:
                self.stream_cnt = (old['stream_cnt'] + 1) & 31
                if old['stream_cnt'] == 31 and not tms:
                    if pend: self.overrun = True
                    else:
                        self.dr = old['reply_data']
                        self._issue((1 << 64) | (self.burst_word << 34), True)
                else:
                    self.dr = (dr & M32) >> 1
            else:
                self.dr = tdi
        elif t == UDR:
            if ir == 0x12 and (dr >> 64) & 255:
                if pend: self.overrun = True
                else:
                    self.req_payload = dr; self.pending = True; self.have_reply = False; self.overrun = False
                    self.inflight = dr; self.countdown = self.latency((dr >> 64) & 255)
                    self.burst_word = ((dr >> 34) + 1) & ((1 << 30) - 1); self.burst_request = False
            elif ir in (0x13, 0x14):
                if pend: self.overrun = True
                else:
                    payload = ((2 if ir == 0x13 else 1) << 64) | (self.burst_word << 34) | ((dr & M32) if ir == 0x13 else 0)
                    self._issue(payload, True)

    def negedge(self):
        self.td_o = (self.ir_shift & 1) if self.tap == SHIR else (self.dr & 1)


class VirtualFtdi:
    """pyftdi.Ftdi stand-in executing MPSSE commands against TapModel."""

    RX_FIFO = 1024    # FT232H hardware RX FIFO (bytes not yet read by the host)

    def __init__(self, backend, *, f_tck=10e6, f_sys=50e6, rtt_s=0.0, job_seconds=None,
                 sys_cycles=None, record=False):
        """Timing: a USB write reaches the chip rtt_s/2 later, the MPSSE engine clocks its
        TCKs (after any earlier write finishes), and its RX bytes reach the host rtt_s/2
        after that. A read blocks only until its bytes have arrived, so a write issued
        before reading earlier data overlaps with it. For write-then-read this is exactly
        rtt_s + TCK time, the model fitted to the EGo1 measurements."""
        self.f_tck = f_tck; self.f_sys = f_sys; self.rtt_s = rtt_s
        self.engine_free = 0.0; self.rx_ready = []   # arrival time of every queued RX byte
        self.sys_cycles = sys_cycles or {}
        self.tap = TapModel(backend, latency=self._latency)
        self.backend = backend
        self.job_seconds = job_seconds or (lambda image_sha: 0.0)
        self.rx = bytearray(); self.wrote_since_read = False
        self.time = 0.0; self.tcks = 0; self.rtts = 0; self.usb_writes = 0; self.usb_bytes = 0
        self.job_done_at = None
        self.record = record; self.pins = []
        self._wrap_backend()

    # mailbox latency in TCKs: sys-domain work plus the two-flop return synchronizer
    def _latency(self, op):
        cycles = self.sys_cycles.get(op, 24)
        return math.ceil(cycles * self.f_tck / self.f_sys) + 2

    def _wrap_backend(self):
        inner = self.backend.exchange
        def exchange(op, addr=0, data=0):
            if op == 1 and addr == 4:                     # status: done only after the job time
                value = inner(op, addr, data)
                if self.job_done_at is not None and self.time < self.job_done_at:
                    value = (value & ~8) | 1
                return value
            value = inner(op, addr, data)
            if op == 7:                                   # START
                image = getattr(self.backend, 'active', None)
                sha = hashlib.sha256(image[1]).hexdigest() if image else ''
                self.job_done_at = self.time + self.job_seconds(sha)
                if hasattr(self.backend, 'regs'):          # cycle counter as the RTL reports it
                    self.backend.regs[0x38] = int(round(self.job_seconds(sha) * self.f_sys))
            return value
        self.backend.exchange = exchange

    # ---------------------------------------------------------------- pins
    def _clock(self, tms, tdi, read):
        """Clock one TCK on the backend; returns the sampled TDO."""
        tdo = self.tap.td_o
        self.tap.posedge(tms, tdi)
        self.tap.negedge()
        self.tcks += 1; self.time += 1.0 / self.f_tck
        if self.record:
            self.pins.append((tms, tdi, tdo))
        return tdo

    def _parse(self, data):
        """MPSSE bytes -> (ticks [(tms, tdi)], rx recipes [(kind, first_tick, nbits)])."""
        ticks, recipes = [], []
        i = 0
        while i < len(data):
            op = data[i]
            if op == 0x80:                                  # set low byte (pins) -- no clocking
                i += 3
            elif op in (0x4b, 0x6b):                        # TMS bits (LSB first), TDI = bit 7
                n = data[i + 1] + 1; b = data[i + 2]; tdi = b >> 7
                if op == 0x6b: recipes.append(('bits', len(ticks), n))
                ticks.extend(((b >> k) & 1, tdi) for k in range(n))
                i += 3
            elif op in (0x19, 0x39):                        # bytes out (and in), LSB first
                n = data[i + 1] + (data[i + 2] << 8) + 1
                for byte in data[i + 3:i + 3 + n]:
                    if op == 0x39: recipes.append(('byte', len(ticks), 8))
                    ticks.extend((0, (byte >> k) & 1) for k in range(8))
                i += 3 + n
            elif op in (0x1b, 0x3b):                        # bits out (and in), LSB first
                n = data[i + 1] + 1; b = data[i + 2]
                if op == 0x3b: recipes.append(('bits', len(ticks), n))
                ticks.extend((0, (b >> k) & 1) for k in range(n))
                i += 3
            elif op == 0x8f:                                # clock n*8 TCKs, no data (TMS low)
                ticks.extend([(0, 0)] * ((data[i + 1] + (data[i + 2] << 8) + 1) * 8)); i += 3
            elif op == 0x8e:                                # clock n TCKs, no data
                ticks.extend([(0, 0)] * (data[i + 1] + 1)); i += 2
            elif op == 0x87:                                # send immediate
                i += 1
            elif op in (0x8a, 0x8b, 0x8c, 0x8d, 0x97, 0x85, 0xab):  # clock/loopback config
                i += 1
            elif op == 0x86:                                # clock divisor
                i += 3
            else:
                raise ValueError(f'unsupported MPSSE opcode 0x{op:02x} at {i}')
        return ticks, recipes

    @staticmethod
    def _assemble(tdo, recipes):
        out = bytearray()
        for kind, first, n in recipes:
            acc = 0
            if kind == 'byte':
                for k in range(8): acc |= tdo[first + k] << k
            else:                                           # MPSSE bit reads fill from the MSB side
                for k in range(n): acc = (acc >> 1) | (tdo[first + k] << 7)
            out.append(acc & 0xff)
        return out

    def _run_ticks(self, ticks):
        return [self._clock(tms, tdi, False) for tms, tdi in ticks]

    def write_data(self, data):
        data = bytes(data); self.usb_writes += 1; self.usb_bytes += len(data); self.wrote_since_read = True
        ticks, recipes = self._parse(data)
        start = max(self.time + self.rtt_s / 2, self.engine_free)
        host_time = self.time
        self.time = start                      # the engine's clock: mailbox/job timing follows TCKs
        tdo = self._run_ticks(ticks)
        self.engine_free = self.time
        self.time = host_time                  # the host continues immediately after a write
        if recipes is not None:
            self._deliver(tdo, recipes)
        if len(self.rx) > self.RX_FIFO:
            raise OSError(f'FT232H RX FIFO overflow: {len(self.rx)} > {self.RX_FIFO} unread bytes')
        return len(data)

    def _deliver(self, tdo, recipes):
        got = self._assemble(tdo, recipes)
        self.rx.extend(got); self.rx_ready.extend([self.engine_free + self.rtt_s / 2] * len(got))

    def read_data_bytes(self, size, attempt=1):
        n = min(size, len(self.rx))
        if n:
            arrive = self.rx_ready[n - 1]
            if arrive > self.time:
                self.rtts += 1; self.time = arrive    # blocked waiting for the chip
        self.wrote_since_read = False
        out = bytes(self.rx[:n]); del self.rx[:n]; del self.rx_ready[:n]
        return out

    def close(self):
        pass

    def snapshot(self):
        return dict(time=self.time, tcks=self.tcks, rtts=self.rtts, usb_writes=self.usb_writes, usb_bytes=self.usb_bytes)


class RtlFtdi(VirtualFtdi):
    """Same MPSSE parser, but the pins drive my_soc_top in iverilog (tb_npu_pin_cosim).

    Ticks are queued until the host reads; then they go through a FIFO to the
    simulator, which idles ``gap_ns`` of simulated time (a USB turnaround with the
    system clock running) and returns TDO."""

    def __init__(self, *, image, root, f_tck=10e6, sys_mhz=57.143, gap_ns=650_000, workdir=None,
                 runner="vvp"):
        import os, subprocess, tempfile
        self.workdir = workdir or tempfile.mkdtemp(prefix='cosim_')
        os.makedirs(self.workdir, exist_ok=True)
        self.fin = os.path.join(self.workdir, 'in.fifo'); self.fout = os.path.join(self.workdir, 'out.fifo')
        for f in (self.fin, self.fout):
            if os.path.exists(f): os.remove(f)
            os.mkfifo(f)
        command = [runner, str(image)] if runner else [str(image)]  # Verilator --binary
        self.proc = subprocess.Popen([*command, f'+IN={self.fin}', f'+OUT={self.fout}',
                                      f'+TCK_NS={1e9 / f_tck:.3f}', f'+GAP_NS={gap_ns}',
                                      f'+SYS_HALF_NS={500.0 / sys_mhz:.4f}'],
                                     cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.win = open(self.fin, 'w'); self.rout = open(self.fout, 'r')
        self.f_tck = f_tck; self.rtt_s = gap_ns * 1e-9
        self.rx = bytearray(); self.wrote_since_read = False
        self.time = 0.0; self.tcks = 0; self.rtts = 0; self.usb_writes = 0; self.usb_bytes = 0
        self.queue_ticks = []; self.queue_recipes = []
        self.record = False; self.pins = []

    def write_data(self, data):
        data = bytes(data); self.usb_writes += 1; self.usb_bytes += len(data); self.wrote_since_read = True
        ticks, recipes = self._parse(data)
        base = len(self.queue_ticks)
        self.queue_ticks.extend(ticks)
        self.queue_recipes.extend((k, f + base, n) for k, f, n in recipes)
        self.tcks += len(ticks); self.time += len(ticks) / self.f_tck
        return len(data)

    def read_data_bytes(self, size, attempt=1):
        if self.queue_ticks or self.wrote_since_read:
            self.win.write(''.join('0123'[(tms << 1) | tdi] for tms, tdi in self.queue_ticks) + 'F')
            self.win.flush()
            line = self.rout.readline().strip()
            if len(line) != len(self.queue_ticks):
                raise RuntimeError(f'co-simulation returned {len(line)} TDO bits for {len(self.queue_ticks)} ticks')
            tdo = [int(ch) for ch in line]
            self.rx.extend(self._assemble(tdo, self.queue_recipes))
            self.queue_ticks = []; self.queue_recipes = []
            self.rtts += 1; self.time += self.rtt_s; self.wrote_since_read = False
        out = bytes(self.rx[:size]); del self.rx[:size]
        return out

    def close(self):
        try:
            self.win.write('Q'); self.win.flush()
            self.proc.wait(timeout=60)
        finally:
            for f in (self.win, self.rout):
                try: f.close()
                except Exception: pass
        with self.proc.stdout as output:
            return output.read()
