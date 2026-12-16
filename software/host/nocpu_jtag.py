#!/usr/bin/env python3
"""INT4 NPU host for the ABI defined by npu_program."""
from __future__ import annotations
import argparse
from enum import IntEnum
from functools import lru_cache
import json
import hashlib
import struct
from pathlib import Path
import socket
import time

from npu_program import ABI, NUMERIC_FORMAT, encode_tensor, decode_tensor
import rice_codec
import activation_codec as act_codec
import delta_stream


@lru_cache(maxsize=128)
def _encode_rice_image(image, op_count):
    words, stats = rice_codec.encode_image(image, op_count)
    return tuple(words), {**stats, 'modes': tuple(stats['modes'])}


LIB_ID, LIB_OPEN, LIB_SEAL, LIB_SELECT = 0x3f010, 0x3f014, 0x3f018, 0x3f01c
LIB_IMAGE, LIB_DIRECTORY = 0x50000, 0x58000
LIB_SIGNATURE = 0x4d4c0100


class Op(IntEnum):
    READ=1; WRITE=2; MODEL_BEGIN=3; MODEL_COMMIT=4; INPUT_BEGIN=5
    INPUT_COMMIT=6; START=7; ACK=8; RESET=9; CLEAR_ERROR=10

ERRORS={1:'opcode',2:'address',3:'alignment',4:'busy',5:'state',6:'order',
        7:'incomplete',8:'parameter',9:'result pending',10:'timeout',
        17:'program header',18:'descriptor',19:'shape',20:'range',21:'uninitialized source',22:'quantization'}

PERF_NAMES=(
    'active_cycles','model_requests','model_stall_cycles','model_max_stall',
    'model_responses','model_wait_response_cycles',
    'activation_requests','activation_stall_cycles','activation_max_stall',
    'activation_responses','activation_wait_response_cycles','writes','mac_issues',
    'mac_wait_activation_cycles','mac_wait_weight_cycles','mac_wait_slot_cycles',
    'kernel_prepare_cycles','result_slots_peak','weight_banks_peak','inflight_peak',
    'post_lanes','gather_contiguous_groups','gather_scalar_groups','gather_zero_groups')


class TclRpc:
    def __init__(self, host='127.0.0.1', port=6666, timeout=5):
        self.socket=socket.create_connection((host,port),timeout)
        self.socket.settimeout(timeout)
        self.timeout = timeout
        self.buffer = b''
        self._poisoned = False
        self._closed = False

    def execute(self, command, timeout=None):
        if self._poisoned or self._closed:
            raise ConnectionError('Tcl RPC connection is closed')
        duration = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + duration
        try:
            self.socket.settimeout(max(0.001, deadline - time.monotonic()))
            self.socket.sendall(command.encode('ascii') + b'\x1a')
            while b'\x1a' not in self.buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('Tcl RPC deadline expired')
                self.socket.settimeout(remaining)
                block = self.socket.recv(4096)
                if not block:
                    raise ConnectionError('OpenOCD closed Tcl RPC connection')
                self.buffer += block
                if len(self.buffer) > 1_000_000:
                    raise ConnectionError('oversized Tcl RPC response')
                if b'\x1a' not in self.buffer and time.monotonic() >= deadline:
                    raise TimeoutError('Tcl RPC deadline expired')
            result, self.buffer = self.buffer.split(b'\x1a', 1)
            return result.decode('utf-8').strip()
        except (OSError, UnicodeDecodeError):
            self._poisoned = True
            self.close()
            raise

    def close(self):
        if not self._closed:
            self._closed = True
            self.socket.close()


# Execute the existing mailbox handshake inside OpenOCD, without removing
# any scan or replaying a command after an uncertain outcome. Keep 32/32/8
# fields separate: OpenOCD Jim Tcl need not support 72-bit integers.
_EXCHANGE_TCL = r"""
proc chipdesign_scan_v5 {tap data addr op} {
    drscan $tap 32 $data 32 $addr 8 $op -endstate IDLE
}
proc chipdesign_checked_v5 {tap timeout_ms op addr data} {
    set r [chipdesign_exchange_v5 $tap $op $addr $data $timeout_ms]
    if {[lindex $r 0] ne "OK"} { error $r }
    if {[llength $r] != 4} { error "BAD_REPLY $r" }
    foreach field [lrange $r 1 3] pattern {{^[0-9a-fA-F]{1,8}$} {^[0-9a-fA-F]{1,8}$} {^[0-9a-fA-F]{1,2}$}} {
        if {![regexp $pattern $field]} { error "BAD_REPLY $r" }
    }
    set status [expr "0x[lindex $r 3]"]
    if {($status & 0x20) || ($status & 0xc0) != 0x80} { error "BAD_REPLY $r" }
    if {[expr "0x[lindex $r 2]"] != $addr} { error "ADDR_MISMATCH $addr $r" }
    set code [expr {$status & 31}]
    if {$code} { error "NPU_ERR $code $op $addr" }
    return [format 0x%08x [expr {"0x[lindex $r 1]" & 0xffffffff}]]
}
proc chipdesign_reads_v5 {tap timeout_ms addrs} {
    if {[catch {
    set vals {}
    foreach addr $addrs { lappend vals [chipdesign_checked_v5 $tap $timeout_ms 0x01 $addr 0x0] }
    return "OK [join $vals]"
    } err]} { return $err }
}
proc chipdesign_check_scan_fields_v5 {reply} {
    if {[llength $reply] != 3} { error "BAD_REPLY $reply" }
    foreach field $reply pattern {{^(0x)?[0-9a-fA-F]{1,8}$} {^(0x)?[0-9a-fA-F]{1,8}$} {^(0x)?[0-9a-fA-F]{1,2}$}} {
        if {![regexp $pattern $field]} { error "BAD_REPLY $reply" }
    }
}
proc chipdesign_wblock_v5 {tap timeout_ms burst addr words} {
    if {![llength $words]} { return }
    chipdesign_checked_v5 $tap $timeout_ms 0x02 $addr [lindex $words 0]
    if {$burst && [llength $words] > 1} {
        irscan $tap 0x13 -endstate IDLE
        foreach v [lrange $words 1 end] {
            set w [format 0x%08x [expr {$v & 0xffffffff}]]
            drscan $tap 32 $w -endstate IDLE
        }
        irscan $tap 0x12 -endstate IDLE
        set chk [chipdesign_scan_v5 $tap 0x0 0x0 0x0]
        chipdesign_check_scan_fields_v5 $chk
        if {[expr "0x[string map {0x {}} [lindex $chk 2]]"] & 0x20} { error BURST_FAULT }
    } else {
        set i 1
        foreach v [lrange $words 1 end] {
            chipdesign_checked_v5 $tap $timeout_ms 0x02 [format 0x%08x [expr {($addr+4*$i) & 0xffffffff}]] $v
            incr i
        }
    }
}
proc chipdesign_rblock_v5 {tap timeout_ms burst addr count} {
    if {$count <= 0} { return {} }
    set first_hex [chipdesign_checked_v5 $tap $timeout_ms 0x01 $addr 0x0]
    if {$burst && $count > 1} {
        irscan $tap 0x14 -endstate IDLE
        set _r {}
        for {set i 1} {$i < $count} {incr i} { lappend _r [drscan $tap 32 0]; runtest 4 }
        irscan $tap 0x12 -endstate IDLE
        set last [chipdesign_scan_v5 $tap 0x0 0x0 0x0]
        chipdesign_check_scan_fields_v5 $last
        if {[expr "0x[string map {0x {}} [lindex $last 2]]"] & 0x20} { error BURST_FAULT }
        set vals [concat [list $first_hex] [lrange $_r 1 end] [list [lindex $last 0]]]
        set result [list $first_hex]
        foreach v [lrange $vals 1 end] {
            if {![regexp {^(0x)?[0-9a-fA-F]{1,8}$} $v]} { error BAD_REPLY }
            regsub {^0x} $v {} v
            lappend result [format 0x%08x [expr {"0x$v" & 0xffffffff}]]
        }
        return $result
    }
    set vals [list $first_hex]
    for {set i 1} {$i < $count} {incr i} {
        lappend vals [chipdesign_checked_v5 $tap $timeout_ms 0x01 [format 0x%08x [expr {($addr+4*$i) & 0xffffffff}]] 0x0]
    }
    return $vals
}
proc chipdesign_load_v5 {tap timeout_ms burst regs_flat image_words {image_addr 0x10000}} {
    if {[catch {
    chipdesign_checked_v5 $tap $timeout_ms 0x03 0 0
    foreach {addr data} $regs_flat { chipdesign_checked_v5 $tap $timeout_ms 0x02 $addr $data }
    chipdesign_wblock_v5 $tap $timeout_ms $burst $image_addr $image_words
    chipdesign_checked_v5 $tap $timeout_ms 0x04 0 0
    return OK
    } err]} { return $err }
}
proc chipdesign_infer_v5 {tap cmd_timeout_ms infer_timeout_ms burst expected_in_bytes frame_words} {
    if {[catch {
    set in_base [chipdesign_checked_v5 $tap $cmd_timeout_ms 1 0x18 0]
    set in_bytes [chipdesign_checked_v5 $tap $cmd_timeout_ms 1 0x1c 0]
    if {$in_bytes != $expected_in_bytes} { return "IN_LEN $in_bytes" }
    chipdesign_checked_v5 $tap $cmd_timeout_ms 5 0 0
    chipdesign_wblock_v5 $tap $cmd_timeout_ms $burst [format 0x%08x [expr {(0x20000+$in_base) & 0xffffffff}]] $frame_words
    chipdesign_checked_v5 $tap $cmd_timeout_ms 6 0 0
    set t0 [clock milliseconds]
    chipdesign_checked_v5 $tap $cmd_timeout_ms 7 0 0
    while {1} {
        set s [chipdesign_checked_v5 $tap $cmd_timeout_ms 1 4 0]
        if {$s & 64} {
            set err [chipdesign_checked_v5 $tap $cmd_timeout_ms 1 8 0]
            set op [chipdesign_checked_v5 $tap $cmd_timeout_ms 1 0x34 0]
            return "NPU_FAULT $err $op"
        }
        if {$s & 8} { break }
        if {[clock milliseconds] >= $t0+$infer_timeout_ms} { return INFER_TIMEOUT }
        after 1
    }
    set wait_ms [expr {[clock milliseconds]-$t0}]
    set base [chipdesign_checked_v5 $tap $cmd_timeout_ms 1 0x20 0]
    set bytes [chipdesign_checked_v5 $tap $cmd_timeout_ms 1 0x24 0]
    set words [chipdesign_rblock_v5 $tap $cmd_timeout_ms $burst [format 0x%08x [expr {(0x20000+$base) & 0xffffffff}]] [expr {($bytes+3)/4}]]
    return "OK $wait_ms $bytes [join $words]"
    } err]} { return $err }
}
proc chipdesign_exchange_v5 {tap op addr data timeout_ms} {
    set previous [chipdesign_scan_v5 $tap 0x0 0x0 0x0]
    set status [expr "0x[lindex $previous 2]"]
    if {$status & 0x40} { return BUSY }
    chipdesign_scan_v5 $tap $data $addr $op
    set deadline [expr {[clock milliseconds] + $timeout_ms}]
    while {[clock milliseconds] < $deadline} {
        set reply [chipdesign_scan_v5 $tap 0x0 0x0 0x0]
        set status [expr "0x[lindex $reply 2]"]
        if {$status & 0x20} { return OVERRUN }
        if {($status & 0xc0) == 0x80} { return "OK $reply" }
    }
    return TIMEOUT
}
"""


class JtagTransport:
    def __init__(self, rpc, tap='npu.tap', timeout=5, batch_rpc=True):
        if not tap or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-' for c in tap):
            raise ValueError('invalid TAP name')
        self.rpc,self.tap,self.timeout=rpc,tap,timeout
        self.batch_rpc=batch_rpc
        self.supports_pipeline_rpc=bool(batch_rpc)
        if batch_rpc:
            reply=self.rpc.execute(_EXCHANGE_TCL)
            # Jim Tcl returns the procedure name; Tcl commonly returns empty.
            if reply not in ('', 'chipdesign_exchange_v5'):
                raise RuntimeError(f'OpenOCD mailbox helper failed: {reply}')
        self.rpc.execute(f'irscan {tap} 0x12 -endstate IDLE')

    @staticmethod
    def _hexlist(values):
        values=list(values)
        if any(not 0 <= int(v) < 2**32 for v in values):
            raise ValueError('word outside uint32 range')
        return '{'+' '.join(f'0x{int(v):08x}' for v in values)+'}'

    def _pipeline(self, command, timeout=None):
        try:
            reply=self.rpc.execute(command, timeout=timeout)
        except (TimeoutError, ConnectionError) as exc:
            raise type(exc)('JTAG RPC failed; operation may have executed') from exc
        fields=reply.split()
        token=fields[0] if fields else ''
        if token=='OK': return fields[1:]
        if token=='IN_LEN': raise ValueError(f'expected {int(fields[1],0)} input bytes')
        if token=='NPU_FAULT': raise RuntimeError(f'NPU fault {int(fields[1],0)}, operator {int(fields[2],0)}')
        if token=='NPU_ERR':
            code,op,addr=(int(v,0) for v in fields[1:])
            raise RuntimeError(f"NPU error {code}: {ERRORS.get(code, 'unknown')} (op={op}, address=0x{addr:x})")
        if token=='BUSY': raise RuntimeError('JTAG mailbox is occupied')
        if token in ('TIMEOUT','INFER_TIMEOUT'): raise TimeoutError(f'{reply}; operation may have executed')
        raise RuntimeError(f'{reply or "unexpected reply"}; operation may have executed')

    @staticmethod
    def _words(fields):
        try:
            words=[int(v,16) for v in fields]
            if any(not 0<=v<2**32 for v in words): raise ValueError()
            return words
        except ValueError as exc:
            raise RuntimeError('BAD_REPLY invalid uint32 output; operation may have executed') from exc

    def read_words_batch(self, addrs):
        return self._words(self._pipeline(f'chipdesign_reads_v5 {self.tap} {max(1,int(self.timeout*1000))} {self._hexlist(addrs)}'))

    supports_image_addr = True

    def pipeline_load_model(self, reg_pairs, image_words, burst=True, image_addr=0x10000):
        self._pipeline(f'chipdesign_load_v5 {self.tap} {max(1,int(self.timeout*1000))} {int(burst)} {self._hexlist(v for pair in reg_pairs for v in pair)} {self._hexlist(image_words)} 0x{image_addr:x}', max(self.timeout*2,10.0))

    def pipeline_infer(self, frame_words, expected_in_bytes, timeout=10, burst=True):
        fields=self._pipeline(f'chipdesign_infer_v5 {self.tap} {max(1,int(self.timeout*1000))} {max(1,int(timeout*1000))} {int(burst)} {expected_in_bytes} {self._hexlist(frame_words)}', max(self.timeout,timeout)+max(2.0,self.timeout))
        try:
            wait_ms=int(fields[0]); out_bytes=int(fields[1],0)
            words=self._words(fields[2:])
            if out_bytes<0 or len(words)!=(out_bytes+3)//4: raise ValueError()
        except (ValueError,IndexError) as exc:
            raise RuntimeError('BAD_REPLY output length; operation may have executed') from exc
        return b''.join(v.to_bytes(4,'little') for v in words)[:out_bytes],wait_ms

    def scan(self, packet):
        # OpenOCD defaults unprefixed numbers to decimal. Use explicit hexadecimal
        # data/address/opcode fields and reassemble its three returned fields.
        reply=self.rpc.execute(
            f'drscan {self.tap} 32 0x{packet & 0xffffffff:08x} '
            f'32 0x{(packet >> 32) & 0xffffffff:08x} '
            f'8 0x{(packet >> 64) & 0xff:02x} -endstate IDLE')
        return self._decode_scan(reply)

    @staticmethod
    def _decode_scan(reply):
        try:
            words=reply.split()
            if len(words)!=3:
                raise ValueError
            fields=[int(word,16) for word in words]
            if any(len(word)>width//4 or not 0<=value<2**width
                   for word,value,width in zip(words,fields,(32,32,8))):
                raise ValueError
            return fields[0] | (fields[1]<<32) | (fields[2]<<64)
        except ValueError as exc:
            raise RuntimeError(f'OpenOCD drscan failed: {reply}') from exc

    def exchange(self, op, addr=0, data=0):
        if not 0<int(op)<256 or not 0<=addr<2**32 or not -(2**31)<=data<2**32:
            raise ValueError('command field outside packet range')
        if self.batch_rpc:
            command=(f'chipdesign_exchange_v5 {self.tap} 0x{int(op):02x} '
                     f'0x{addr:08x} 0x{int(data)&0xffffffff:08x} '
                     f'{max(1,int(self.timeout*1000))}')
            try:
                reply=self.rpc.execute(command)
            except TimeoutError as exc:
                raise TimeoutError('JTAG RPC timed out; operation may have executed; '
                                   'inspect status before retrying') from exc
            except ConnectionError as exc:
                raise ConnectionError('JTAG RPC connection lost; operation may have executed; '
                                      'inspect status before retrying') from exc
            if reply=='BUSY':
                raise RuntimeError('JTAG mailbox is occupied; poll/recover the previous operation first')
            if reply=='OVERRUN':
                raise RuntimeError('JTAG mailbox overrun; the original operation may have executed')
            if reply=='TIMEOUT':
                raise TimeoutError('JTAG response timed out; operation may have executed; '
                                   'inspect status before retrying')
            if not reply.startswith('OK '):
                raise RuntimeError(f'OpenOCD mailbox transaction failed; operation may have executed: {reply}')
            response=self._decode_scan(reply[3:]);status=response>>64
            if status&0x20 or status&0xc0!=0x80:
                raise RuntimeError('Invalid completed JTAG response; inspect status before retrying')
            if (response>>32)&0xffffffff != addr:
                raise RuntimeError('JTAG response address mismatch')
            code=status&31
            if code:
                raise RuntimeError(f'NPU error {code}: {ERRORS.get(code,"unknown")} (op={int(op)}, address=0x{addr:x})')
            return response&0xffffffff
        # Poll before submission: never overwrite somebody else's pending command.
        previous=self.scan(0)
        if (previous>>70)&1:
            raise RuntimeError('JTAG mailbox is occupied; poll/recover the previous operation first')
        self.scan((int(op)<<64)|(addr<<32)|(int(data)&0xffffffff))
        deadline=time.monotonic()+self.timeout
        while time.monotonic()<deadline:
            response=self.scan(0)
            status=response>>64
            if status&0x20:
                raise RuntimeError('JTAG mailbox overrun; the original operation may have executed')
            if status&0x80 and not status&0x40:
                if (response>>32)&0xffffffff != addr:
                    raise RuntimeError('JTAG response address mismatch')
                code=status&31
                if code:
                    raise RuntimeError(f'NPU error {code}: {ERRORS.get(code,"unknown")} (op={int(op)}, address=0x{addr:x})')
                return response&0xffffffff
        # In particular, do not automatically retry START/COMMIT after timeout.
        raise TimeoutError('JTAG response timed out; operation may have executed; inspect status before retrying')

    # Burst transfers: one 32-bit scan per word at the address following the
    # last IR=12h command; many scans travel in one Tcl RPC round trip.
    def burst_write(self, words):
        self.rpc.execute(f'irscan {self.tap} 0x13 -endstate IDLE')
        for i in range(0,len(words),64):
            self.rpc.execute(' ; '.join(f'drscan {self.tap} 32 0x{w&0xffffffff:08x} -endstate IDLE' for w in words[i:i+64]))
        self.burst_check()

    def burst_read(self, count):
        """Read `count` words after the last command's address."""
        if count<=0:return []
        self.rpc.execute(f'irscan {self.tap} 0x14 -endstate IDLE')
        values=[]
        for i in range(0,count,64):
            n=min(64,count-i)
            # Tcl returns only the last command's value, so collect explicitly.
            # runtest 4: the read must cross back through the TCK synchronizer
            # before the next Capture-DR returns it.
            script='set _r {}; '+' ; '.join(f'lappend _r [drscan {self.tap} 32 0] ; runtest 4' for _ in range(n))+' ; set _r'
            values.extend(int(v,16) for v in self.rpc.execute(script).split())
        last=self.burst_check()
        # Each scan returned the previous read; the first one is stale.
        return (values[1:]+[last&0xffffffff])

    def burst_check(self):
        self.rpc.execute(f'irscan {self.tap} 0x12 -endstate IDLE')
        response=self.scan(0)
        if (response>>69)&1:
            raise RuntimeError('JTAG burst fault (busy mailbox or NPU error); the transfer is incomplete')
        return response


def _ensure_libusb_backend():
    """Wire bundled libusb_package into pyusb when system libusb is absent."""
    import usb.backend.libusb1
    if usb.backend.libusb1.get_backend() is not None:
        return
    try:
        import libusb_package
    except ImportError:
        return
    orig_get_backend = usb.backend.libusb1.get_backend
    if getattr(orig_get_backend, '_chipdesign_libusb_wrapped', False):
        return
    def _wrapped_get_backend(find_library=None):
        backend = orig_get_backend(find_library)
        if backend is None and find_library is None:
            backend = orig_get_backend(find_library=libusb_package.find_library)
        return backend
    _wrapped_get_backend._chipdesign_libusb_wrapped = True
    usb.backend.libusb1.get_backend = _wrapped_get_backend


_IO_GEOMETRY_REGS = (0x18, 0x1c, 0x20, 0x24)
RX72 = 10   # RX bytes of one 72-bit MPSSE read scan
_TIGHT_POLL_S = 0.003
_POLL_SLEEP_S = 0.0005


class FtdiMpsseTransport(JtagTransport):
    """Direct FT232H MPSSE transport; all scans start and finish in RTI."""
    supports_pipeline_rpc = True

    # FT232H has a 1024 B hardware RX FIFO; burst_read queues 5 RX bytes per
    # 32-bit word before draining via _read(), so 128 words = 640 B fits safely.
    def __init__(self, url='ftdi://ftdi:232h/1', frequency=1_000_000, timeout=5.0, *, sys_clk_hz=50_000_000, burst_read_sys_cycles=24, expected_idcode=1, ftdi_dev=None, write_chunk_words=None, read_chunk_words=None, fast=False, batch_stream=False):
        """fast=True selects the low-round-trip protocol (see the "fast path" section):
        merged submit/poll scans, batched register commands and IR 15h/16h streams."""
        import math
        if batch_stream and not fast:
            raise ValueError('batch_stream requires fast MPSSE')
        if write_chunk_words is None:
            # Only pure IR 15h writes can span several USB chunks. The short
            # command batch with pending register replies stays capped at 1 KiB.
            write_chunk_words = 2048 if batch_stream else 512
        if read_chunk_words is None:
            # Standalone IR 16h reads drain every chunk, including the extra
            # byte used for the last bit. They carry no register responses.
            read_chunk_words = 240 if batch_stream else 128
        if batch_stream:
            # At most 881 stream bytes, four 10-byte replies and up to six
            # 10-byte head replies, within the existing 1000-byte RX budget.
            self.OUT_CHUNK = 220
        if min(frequency, sys_clk_hz, burst_read_sys_cycles, timeout, write_chunk_words, read_chunk_words) <= 0:
            raise ValueError('frequencies, latency bound, timeout and chunk sizes must be positive')
        self.timeout, self.batch_rpc = timeout, False
        self.write_chunk_words, self.read_chunk_words = write_chunk_words, read_chunk_words
        self.burst_read_sys_cycles = int(burst_read_sys_cycles)
        self._closed = False
        # Last IR shifted into the TAP (None = unknown) and the committed model's
        # (input_base, input_bytes, output_base, output_bytes); both are dropped on
        # any error, RESET, MODEL_BEGIN or close so a stale value is never reused.
        self._cur_ir = None
        self._cached_io_geometry = None
        if ftdi_dev is None:
            _ensure_libusb_backend()
            from pyftdi.ftdi import Ftdi
            ftdi_dev = Ftdi()
            frequency = ftdi_dev.open_mpsse_from_url(url, frequency=frequency, initial=0x18, direction=0x1b)
        self.ftdi = ftdi_dev
        # Worst-case RTL idle/done read roundtrip in clk_sys (3 req_sync + 2 controller
        # + up to 16 activation-store queue drain + 3 SRAM/reply = 24 cycles) plus 4 TCKs
        # so ack_toggle crosses the 2-flop ack_sync chain and latches reply_data before next CDR.
        self.idle_tcks = max(4, math.ceil(self.burst_read_sys_cycles * frequency / sys_clk_hz) + 4)
        self.fast = bool(fast); self.frequency, self.sys_clk_hz = frequency, sys_clk_hz
        self._mailbox_idle = False      # proven idle by our own last completed command
        self._seq_clean = False  # trusted only following our own checked CLEAR
        self._expected_job_cycles = {}  # committed image key -> last measured NPU cycles
        try:
            self.ftdi.write_data(bytes([0x80, 0x18, 0x1b, 0x4b, 5, 0x1f]))
            actual = self.read_idcode()
            if expected_idcode is not None and actual != expected_idcode:
                raise RuntimeError(f'JTAG IDCODE mismatch: 0x{actual:08x}')
            self.irscan(0x12)
        except Exception:
            self.close()
            raise

    def _invalidate_residency(self):
        self._seq_clean = False
        self._cur_ir = None
        self._cached_io_geometry = None
        self._mailbox_idle = False

    def exchange(self, op, addr=0, data=0):
        try:
            if op != Op.READ:
                self._seq_clean = False
            if op in (Op.RESET, Op.MODEL_BEGIN) or (op == Op.WRITE and addr == LIB_SELECT):
                self._cached_io_geometry = None
            if getattr(self, 'fast', False):
                return self._fast_exchange(op, addr, data)
            return super().exchange(op, addr, data)
        except Exception:
            self._invalidate_residency()
            raise

    # ------------------------------------------------------------------ fast path
    # One USB round trip per command (or per batch of short commands): the submit scan,
    # enough Run-Test/Idle TCKs for the mailbox to finish (idle_tcks covers the worst-case
    # sys-domain latency plus the reply synchronizer) and the poll scan travel in a single
    # write. A poll that is not yet complete falls back to ordinary polling. Bulk data use
    # IR 15h/16h: one Shift-DR state for the whole block, 32 TCKs per word, no TAP moves.
    _SLOW_OPS = (Op.MODEL_COMMIT, Op.INPUT_COMMIT)
    # (a 72-bit read scan returns 8 whole bytes + 7 bits + the TMS bit = 10 RX bytes)

    def _idle(self, n):
        """n TCKs in Run-Test/Idle (TMS low) without data: 0x8F (bytes) + 0x8E (bits)."""
        out = bytearray()
        full, rem = divmod(int(n), 8)
        while full:
            k = min(full, 65536); out.extend((0x8f, (k-1)&255, (k-1)>>8)); full -= k
        if rem:
            out.extend((0x8e, rem-1))
        return bytes(out)

    def _cmd_bytes(self, op, addr, data, idle=None):
        packet = (int(op)<<64)|(addr<<32)|(int(data)&0xffffffff)
        return (self._encode_scan(72, packet, False) + self._idle(self.idle_tcks if idle is None else idle)
                + self._encode_scan(72, 0, True))

    def _check(self, response, op, addr, *, pending_ok=False):
        status = response >> 64
        if status & 0x20:
            raise RuntimeError('JTAG mailbox overrun; the original operation may have executed')
        if not status & 0x80 or status & 0x40:
            if pending_ok: return None
            raise RuntimeError(f'JTAG command not complete within the idle window (op={int(op)}); state uncertain')
        if (response>>32)&0xffffffff != addr:
            raise RuntimeError('JTAG response address mismatch')
        code = status & 31
        if code:
            raise RuntimeError(f'NPU error {code}: {ERRORS.get(code,"unknown")} (op={int(op)}, address=0x{addr:x})')
        return response & 0xffffffff

    def _ensure_idle(self):
        if not self._mailbox_idle:
            self.irscan(0x12)
            if (self.scan(0)>>70)&1:
                raise RuntimeError('JTAG mailbox is occupied; poll/recover the previous operation first')
            self._mailbox_idle = True

    def _poll_until(self, op, addr):
        deadline = time.monotonic()+self.timeout
        while time.monotonic() < deadline:
            value = self._check(self.scan(0), op, addr, pending_ok=True)
            if value is not None: return value
        raise TimeoutError('JTAG response timed out; operation may have executed; inspect status before retrying')

    def select_library_slot(self, token, manifest):
        """Submit SELECT once. Budget local word replay and validation before polling."""
        words = manifest['model_bytes']//4
        idle = self._commit_idle(words, manifest['op_count'])
        idle += int((64 + 6*words)*self.frequency/self.sys_clk_hz)
        self._cached_io_geometry = None
        try:
            self._fast_exchange(Op.WRITE, LIB_SELECT, token, idle=idle)
            self._cached_io_geometry = tuple(manifest[k] for k in
                                             ('input_base','input_bytes','output_base','output_bytes'))
            self._image_key = ('library', token)
        except Exception:
            self._invalidate_residency()
            raise

    def _fast_exchange(self, op, addr=0, data=0, *, idle=None):
        if not 0<int(op)<256 or not 0<=addr<2**32 or not -(2**31)<=data<2**32:
            raise ValueError('command field outside packet range')
        self._ensure_idle(); self.irscan(0x12)
        self._mailbox_idle = False
        self.ftdi.write_data(self._cmd_bytes(op, addr, data, idle) + b'\x87')
        value = self._check(self._decode(self._read(RX72), 72), op, addr, pending_ok=True)
        if value is None: value = self._poll_until(op, addr)
        self._mailbox_idle = True
        return value

    def exchange_batch(self, commands, tail=b'', tail_read=0):
        """Run short commands [(op, addr, data), ...] in one USB round trip; every one must
        complete inside its idle window (they are register/SRAM accesses, not COMMIT/START).
        tail: extra MPSSE bytes appended in the same write (e.g. a stream), returning
        tail_read bytes. Returns ([values], tail_bytes)."""
        commands = list(commands)
        if tail or any(op != Op.READ for op, _, _ in commands):
            self._seq_clean = False
        if any(op in self._SLOW_OPS or op == Op.START for op, _, _ in commands):
            raise ValueError('exchange_batch is for short commands only')
        try:
            self._ensure_idle(); self.irscan(0x12)
            self._mailbox_idle = False
            self.ftdi.write_data(b''.join(self._cmd_bytes(*c) for c in commands) + tail + b'\x87')
            raw = self._read(RX72*len(commands) + tail_read)
            values = [self._check(self._decode(raw[RX72*i:RX72*i+RX72], 72), op, addr) for i, (op, addr, _) in enumerate(commands)]
            self._mailbox_idle = True
            return values, raw[RX72*len(commands):]
        except Exception:
            self._invalidate_residency()
            raise

    def _stream_scan(self, nbits, value, read):
        """One Shift-DR from RTI back to RTI, split into <=64 KiB MPSSE byte commands."""
        out = bytearray(self._tms(1, 3))
        full, rem = divmod(nbits-1, 8)
        payload = (value & ((1 << (8*full))-1)).to_bytes(full, 'little') if full else b''
        for i in range(0, full, 65536):
            chunk = payload[i:i+65536]
            out.extend((0x39 if read else 0x19, (len(chunk)-1)&255, (len(chunk)-1)>>8)); out.extend(chunk)
        if rem:
            out.extend((0x3b if read else 0x1b, rem-1, (value >> (8*full)) & ((1 << rem)-1)))
        out.extend((0x6b if read else 0x4b, 0, ((value >> (nbits-1)) << 7) | 1))
        out.extend(self._tms(1, 2))
        return bytes(out)

    def _stream_write_bytes(self, words):
        # Pack once instead of repeatedly growing a multi-kilobyte integer.
        payload = struct.pack(f'<{len(words)}I', *(int(w) & 0xffffffff for w in words))
        value = int.from_bytes(payload, 'little')
        return bytes(self._encode_ir(0x15)) + self._stream_scan(32*len(words), value, False) + bytes(self._encode_ir(0x12))

    def _encode_ir(self, ir_val):
        self._cur_ir = ir_val
        return self._encode_scan(5, ir_val, False, True)

    def stream_write(self, words):
        """IR 15h: words continue at the address after the last IR 12h command."""
        words = list(words)
        if not words: return
        try:
            self._seq_clean = False
            if len(words) <= 1000:
                self.ftdi.write_data(self._stream_write_bytes(words))
            else:
                # Keep Shift-DR across USB writes. Every MPSSE command is
                # complete and fits in 4096 bytes. Only the final bit raises
                # TMS and the sticky burst status covers the entire transfer.
                prefix = self._encode_ir(0x15) + self._tms(1, 3)
                for start in range(0, len(words), 1000):
                    chunk = words[start:start+1000]
                    data = struct.pack(f'<{len(chunk)}I', *(int(w) & 0xffffffff for w in chunk))
                    last = start + len(chunk) == len(words)
                    size = len(data) - int(last)
                    packet = prefix + struct.pack('<BH', 0x19, size-1) + data[:size]
                    if last:
                        packet += bytes((0x1b, 6, data[-1] & 0x7f, 0x4b, 0, (data[-1] & 0x80) | 1))
                        packet += self._tms(1, 2) + self._encode_ir(0x12)
                    self.ftdi.write_data(packet)
                    prefix = b''
            self.burst_check()
        except Exception:
            self._invalidate_residency()
            raise

    def _stream_read_scan(self, n):
        """RTI -> Shift-DR (IR 16h capture issues the next read) -> n*32 bits in -> RTI."""
        out = bytearray(self._tms(1, 3))
        nb = 4*n-1
        out.extend((0x39, (nb-1)&255, (nb-1)>>8)); out.extend(b'\x00'*nb)
        out.extend((0x3b, 6, 0)); out.extend((0x6b, 0, 1)); out.extend(self._tms(1, 2))
        return bytes(out)

    @staticmethod
    def _stream_read_decode(raw, n):
        body = bytes(raw[:4*n-1]) + bytes([(raw[4*n-1] >> 1) | ((raw[4*n] >> 7) << 7)])
        return [int.from_bytes(body[j:j+4], 'little') for j in range(0, 4*n, 4)]

    def stream_read(self, count):
        """IR 16h after an IR 12h READ of the first word: returns the count words that follow
        it. The scan stays in Shift-DR across USB chunks (the clock just pauses), so the
        1 KiB RX FIFO is drained between chunks without leaving the stream."""
        if count <= 0: return []
        try:
            self.ftdi.write_data(self._encode_ir(0x16))
            values = []
            total_bits = 32*count             # word0 again + count-1 new words; the last via IR 12h
            n_out = count                     # words shifted out in the stream (word0..word[count-1] of the block)
            chunk = self.read_chunk_words   # stay within the RX FIFO bound of PR #31
            done = 0
            first = True
            while done < n_out:
                k = min(chunk, n_out-done)
                last = done+k == n_out
                cmd = bytearray(self._tms(1, 3) if first else b'')
                nbits = 32*k
                if last:
                    cmd.extend((0x39, (4*k-2)&255, (4*k-2)>>8)) if 4*k-1 > 0 else None
                    cmd.extend(b'\x00'*(4*k-1))
                    cmd.extend((0x3b, 6, 0)); cmd.extend((0x6b, 0, 1)); cmd.extend(self._tms(1, 2))
                else:
                    cmd.extend((0x39, (4*k-1)&255, (4*k-1)>>8)); cmd.extend(b'\x00'*(4*k))
                self.ftdi.write_data(bytes(cmd) + b'\x87')
                raw = self._read(4*k + (1 if last else 0) if not last else 4*k-1 + 2)
                if last:
                    body = raw[:4*k-1]; bits7 = raw[4*k-1] >> 1; top = raw[4*k] >> 7
                    raw = body + bytes([bits7 | (top << 7)])
                values.extend(int.from_bytes(raw[j:j+4], 'little') for j in range(0, 4*k, 4))
                done += k; first = False
            self._cur_ir = 0x16
            tail = self.burst_check() & 0xffffffff
            return values[1:] + [tail]
        except Exception:
            self._invalidate_residency()
            raise

    @staticmethod
    def _tms(bits, count):
        return bytes((0x4b, count-1, bits))

    def _encode_scan(self, nbits, value, read=True, ir=False):
        if nbits < 1 or value < 0 or value >= 1 << nbits:
            raise ValueError('scan value outside bit range')
        out = bytearray(self._tms(3 if ir else 1, 4 if ir else 3))
        full, rem = divmod(nbits-1, 8)
        if full:
            # FTDI AN_108: 0x39 = clock bytes in(+ve)/out(-ve) LSB first; 0x19 = bytes out(-ve) LSB first.
            out.extend((0x39 if read else 0x19, (full-1)&255, (full-1)>>8))
            out.extend((value & ((1 << (8*full))-1)).to_bytes(full, 'little'))
        if rem:
            # FTDI AN_108: 0x3b = clock bits in(+ve)/out(-ve) LSB first; 0x1b = bits out(-ve) LSB first.
            out.extend((0x3b if read else 0x1b, rem-1, (value >> (8*full)) & ((1 << rem) - 1)))
        out.extend((0x6b if read else 0x4b, 0, ((value >> (nbits-1)) << 7) | 1))
        out.extend(self._tms(1, 2))
        return bytes(out)

    def _read(self, size):
        result = bytearray()
        deadline = time.monotonic()+self.timeout
        try:
            while len(result) < size:
                result.extend(self.ftdi.read_data_bytes(size-len(result), 1))
                if time.monotonic() >= deadline and len(result) < size:
                    raise TimeoutError('MPSSE USB response timed out; operation may have executed')
            return result
        except Exception:
            self._invalidate_residency()
            raise

    @staticmethod
    def _decode(raw, nbits):
        full, rem = divmod(nbits-1, 8)
        value = int.from_bytes(raw[:full], 'little')
        if rem:
            value |= (raw[full] >> (8-rem)) << (8*full)
        return value | ((raw[-1] >> 7) << (nbits-1))

    def irscan(self, ir_val):
        if getattr(self, '_cur_ir', None) == ir_val:
            return
        self._cur_ir = None
        try:
            self.ftdi.write_data(self._encode_scan(5, ir_val, False, True))
        except Exception:
            self._invalidate_residency()
            raise
        self._cur_ir = ir_val

    def drscan(self, nbits, value, read=True):
        try:
            self.ftdi.write_data(self._encode_scan(nbits, value, read) + (b'\x87' if read else b''))
            return self._decode(self._read((nbits-1)//8 + bool((nbits-1)%8) + 1), nbits) if read else None
        except Exception:
            self._invalidate_residency()
            raise

    def scan(self, packet):
        return self.drscan(72, packet)

    def read_idcode(self):
        self.irscan(1)
        return self.drscan(32, 0)

    def burst_write(self, words):
        words = list(words)
        if not words: return
        if getattr(self, 'fast', False): return self.stream_write(words)
        try:
            scans = [self._encode_scan(32, int(w)&0xffffffff, False) for w in words]
            self.irscan(0x13)
            prefix = b''
            for i in range(0, len(scans), self.write_chunk_words):
                self.ftdi.write_data(prefix + b''.join(scans[i:i+self.write_chunk_words]))
                prefix = b''
            self.burst_check()
        except Exception:
            self._invalidate_residency()
            raise

    def burst_read(self, count):
        if count <= 0: return []
        if getattr(self, 'fast', False): return self.stream_read(count)
        try:
            self.irscan(0x14)
            values = []
            idle = b''.join(self._tms(0, min(7, self.idle_tcks-i)) for i in range(0, self.idle_tcks, 7))
            for i in range(0, count, self.read_chunk_words):
                n = min(self.read_chunk_words, count-i)
                self.ftdi.write_data((self._encode_scan(32, 0)+idle)*n+b'\x87')
                raw = self._read(n*5)
                values.extend(self._decode(raw[j:j+5], 32) for j in range(0, n*5, 5))
            return values[1:]+[self.burst_check() & 0xffffffff]
        except Exception:
            self._invalidate_residency()
            raise

    def burst_check(self):
        try:
            self.irscan(0x12)
            deadline = time.monotonic() + self.timeout
            while True:
                response = self.scan(0)
                status = response >> 64
                if status & 0x20:
                    raise RuntimeError('JTAG burst fault: overrun')
                if (status & 0xc0) == 0x80:
                    code = status & 31
                    if code:
                        raise RuntimeError(f'JTAG burst fault: NPU error {code}: {ERRORS.get(code, "unknown")}')
                    return response
                if time.monotonic() >= deadline:
                    raise TimeoutError('JTAG burst completion timed out; transfer state is uncertain')
        except Exception:
            self._invalidate_residency()
            raise


    def _block(self, addr, words, burst):
        words = list(words)
        if not words: return
        self.exchange(Op.WRITE, addr, words[0])
        if burst and len(words) > 1: self.burst_write(words[1:])
        else:
            for i, word in enumerate(words[1:], 1): self.exchange(Op.WRITE, addr+4*i, word)

    def pipeline_load_model(self, reg_pairs, image_words, burst=True, image_addr=0x10000):
        self._cached_io_geometry = None
        if getattr(self, 'fast', False): return self._fast_load_model(reg_pairs, list(image_words), image_addr)
        try:
            self.exchange(Op.MODEL_BEGIN)
            for addr, data in reg_pairs: self.exchange(Op.WRITE, addr, data)
            self._block(image_addr, image_words, burst)
            self.exchange(Op.MODEL_COMMIT)
            # Read back what the hardware committed, once per model load.
            self._cached_io_geometry = tuple(self.read_words_batch(_IO_GEOMETRY_REGS))
        except Exception:
            self._invalidate_residency()
            raise

    def pipeline_infer(self, frame_words, expected_in_bytes, timeout=10, burst=True):
        if getattr(self, 'fast', False): return self._fast_infer(list(frame_words), expected_in_bytes, timeout)
        try:
            geometry = getattr(self, '_cached_io_geometry', None)
            if geometry is None:
                in_geom = tuple(self.read_words_batch((0x18, 0x1c)))
                out_geom = None
            else:
                in_geom, out_geom = geometry[:2], geometry[2:]
            base, length = in_geom
            if length != expected_in_bytes: raise ValueError(f'expected {length} input bytes')
            self.exchange(Op.INPUT_BEGIN)
            self._block(0x20000+base, frame_words, burst)
            self.exchange(Op.INPUT_COMMIT)
            started = time.monotonic()
            self.exchange(Op.START)
            while True:
                status = self.exchange(Op.READ, 4)
                if status & 64: raise RuntimeError(f'NPU fault {self.exchange(Op.READ, 8)}, operator {self.exchange(Op.READ, 0x34)}')
                if status & 8: break
                elapsed = time.monotonic()-started
                if elapsed >= timeout: raise TimeoutError('inference still active')
                # Tight poll for the first 3 ms (short tiles), then yield the CPU.
                if elapsed >= _TIGHT_POLL_S:
                    time.sleep(_POLL_SLEEP_S)
            wait_ms = int((time.monotonic()-started)*1000)
            base, length = out_geom if out_geom is not None else tuple(self.read_words_batch((0x20, 0x24)))
            count = (length+3)//4
            words = []
            if count:
                words = [self.exchange(Op.READ, 0x20000+base)]
                words += self.burst_read(count-1) if burst else self.read_words_batch(0x20000+base+4*i for i in range(1,count))
            return b''.join(w.to_bytes(4,'little') for w in words)[:length], wait_ms
        except Exception:
            self._invalidate_residency()
            raise

    # ------------------------------------------------------------------ fast load / infer
    # RX budget: unread bytes in the FT232H RX FIFO never exceed RX_BUDGET (< 1024 B,
    # the bound PR #31 established), including writes issued ahead of earlier reads.
    RX_BUDGET = 1000
    OUT_CHUNK = 110          # output words per stream chunk; two chunks in flight fit the budget
    _CONST_REGS = (0x50, 0x54, 0x58, 0x5c, 0x60, 0x6c)

    def _commit_idle(self, n_words, op_count):
        # MODEL_COMMIT validation: descriptor/parameter fetch plus the provenance scans.
        cycles = 400 + 8*n_words + 64*op_count*op_count
        return int(cycles*self.frequency/self.sys_clk_hz) + self.idle_tcks

    # Limit writes with pending register replies to one default PyFtdi write
    # chunk on EGo1. Pure IR 15h writes have no pending reads.
    MODEL_BATCH_BYTES = 1024

    # Batch short uploads. For larger images, drain replies between transactions
    # so the FT232H can complete each bounded stream before accepting more data.
    def _fast_load_model(self, reg_pairs, image_words, image_addr=0x10000):
        try:
            # These writes target only the model window and controller. MODEL_BEGIN
            # restores HOST_SPAN but cannot change an idle sequencer's FIFO.
            seq_clean = self._seq_clean
            regs = dict(reg_pairs)
            cmds = [(Op.MODEL_BEGIN, 0, 0)] + [(Op.WRITE, a, d) for a, d in reg_pairs]
            if image_words: cmds.append((Op.WRITE, image_addr, image_words[0]))
            batch = None
            if len(image_words) <= self.write_chunk_words and 4*len(image_words) < self.MODEL_BATCH_BYTES:
                self._ensure_idle()
                self.irscan(0x12)
                out = bytearray(b''.join(self._cmd_bytes(*c) for c in cmds))
                n_rx = RX72 * (len(cmds) + 1)  # register replies and COMMIT
                if len(image_words) > 1:
                    out += self._stream_write_bytes(image_words[1:]) + self._encode_scan(72, 0, True)
                    n_rx += RX72
                idle = self._commit_idle(regs.get(0x10, 4*len(image_words))//4, regs.get(0x14, 1))
                out += self._cmd_bytes(Op.MODEL_COMMIT, 0, 0, idle) + b'\x87'
                if len(out) <= self.MODEL_BATCH_BYTES:
                    batch = bytes(out)
            if batch is None:
                # Drain the register replies before a large upload. Bound each
                # IR 15h transaction and check it before continuing the window.
                self.exchange_batch(cmds)
                for start in range(1, len(image_words), self.write_chunk_words):
                    self.stream_write(image_words[start:start + self.write_chunk_words])
                self.exchange(Op.MODEL_COMMIT)
            else:
                self._mailbox_idle = False
                self.ftdi.write_data(batch)
                raw = self._read(n_rx); at = 0
                for op, addr, _ in cmds:
                    self._check(self._decode(raw[at:at+RX72], 72), op, addr); at += RX72
                if len(image_words) > 1:
                    last = image_addr+4*(len(image_words)-1)
                    if self._check(self._decode(raw[at:at+RX72], 72), Op.WRITE, last, pending_ok=True) is None:
                        raise RuntimeError('model stream write not complete before MODEL_COMMIT; state uncertain')
                    at += RX72
                if self._check(self._decode(raw[at:at+RX72], 72), Op.MODEL_COMMIT, 0, pending_ok=True) is None:
                    self.commit_misses = getattr(self, 'commit_misses', 0) + 1
                    self._poll_until(Op.MODEL_COMMIT, 0)
            self._mailbox_idle = True
            self._cached_io_geometry = tuple(regs[r] for r in _IO_GEOMETRY_REGS)
            self._image_key = hash(tuple(image_words))
            self._seq_clean = seq_clean
        except Exception:
            self._invalidate_residency()
            raise

    def read_words_batch(self, addrs):
        addrs = list(addrs)
        if not getattr(self, 'fast', False): return [self.exchange(Op.READ, a) for a in addrs]
        cache = self.__dict__.setdefault('_const_cache', {})
        missing = [a for a in addrs if not (a in self._CONST_REGS and a in cache)]
        if missing:
            for a, v in zip(missing, self.exchange_batch([(Op.READ, a, 0) for a in missing])[0]):
                if a in self._CONST_REGS: cache[a] = v
                else: cache.setdefault('_tmp', {})[a] = v
        tmp = cache.pop('_tmp', {})
        return [cache[a] if a in self._CONST_REGS else tmp[a] for a in addrs]

    def _out_chunk_bytes(self, n, enter, leave):
        """IR 16h stream piece of n words: optionally enter (IR select + RTI->Shift-DR) and
        leave (last bit with TMS=1, back to RTI, IR 12h). Returns (bytes, rx_count)."""
        out = bytearray()
        if enter: out += self._encode_ir(0x16) + self._tms(1, 3)
        if leave:
            nb = 4*n-1
            if nb: out += bytes((0x39, (nb-1)&255, (nb-1)>>8)) + b'\x00'*nb
            out += bytes((0x3b, 6, 0, 0x6b, 0, 1)) + self._tms(1, 2) + self._encode_ir(0x12)
            return bytes(out), 4*n+1
        out += bytes((0x39, (4*n-1)&255, (4*n-1)>>8)) + b'\x00'*(4*n)
        return bytes(out), 4*n

    @staticmethod
    def _out_chunk_decode(raw, n, leave):
        if leave: raw = bytes(raw[:4*n-1]) + bytes([(raw[4*n-1] >> 1) | ((raw[4*n] >> 7) << 7)])
        return [int.from_bytes(raw[j:j+4], 'little') for j in range(0, 4*n, 4)]

    def _output_plan(self, out_base, count, finish=(Op.ACK, 0, 0)):
        """Chunks of the output read: [READ word0] + IR 16h stream of count-1 words + final
        poll + READ cycles + ACK or sequencer CLEAR. Returns a list of (bytes, rx, parser) pieces."""
        pieces = []
        first = self._cmd_bytes(Op.READ, 0x20000+out_base, 0)
        n = count-1
        if n == 0:
            tail = self._cmd_bytes(Op.READ, 0x38, 0) + self._cmd_bytes(*finish)
            return [(first + tail, 3*RX72, ('word0+tail', 0))]
        sizes = []
        while n > 0:
            k = min(self.OUT_CHUNK, n); sizes.append(k); n -= k
        for i, k in enumerate(sizes):
            leave = i == len(sizes)-1
            body, rx = self._out_chunk_bytes(k, i == 0, leave)
            pre = first if i == 0 else b''
            post = (self._encode_scan(72, 0, True) + self._cmd_bytes(Op.READ, 0x38, 0) + self._cmd_bytes(*finish)) if leave else b''
            pieces.append((pre + body + post, (RX72 if i == 0 else 0) + rx + (3*RX72 if leave else 0), (i, k, leave)))
        return pieces

    def _parse_output(self, raws, pieces, out_base, count, finish=(Op.ACK, 0, 0)):
        words = []; cycles = None
        at_words = []
        for raw, (_, _, meta) in zip(raws, pieces):
            at = 0
            if meta[0] == 'word0+tail':
                words.append(self._check(self._decode(raw[:RX72], 72), Op.READ, 0x20000+out_base))
                cycles = self._check(self._decode(raw[RX72:2*RX72], 72), Op.READ, 0x38)
                self._check(self._decode(raw[2*RX72:], 72), *finish[:2])
                return words, cycles
            i, k, leave = meta
            if i == 0:
                words.append(self._check(self._decode(raw[:RX72], 72), Op.READ, 0x20000+out_base)); at = RX72
            n_rx = 4*k+1 if leave else 4*k
            at_words += self._out_chunk_decode(raw[at:at+n_rx], k, leave); at += n_rx
            if leave:
                tail = self._decode(raw[at:at+RX72], 72); at += RX72
                last = 0x20000+out_base+4*(count-1)
                if self._check(tail, Op.READ, last, pending_ok=True) is None:
                    raise RuntimeError('JTAG stream read: last word not complete; state uncertain')
                cycles = self._check(self._decode(raw[at:at+RX72], 72), Op.READ, 0x38); at += RX72
                self._check(self._decode(raw[at:at+RX72], 72), *finish[:2])
                words += at_words[1:] + [tail & 0xffffffff]
        return words, cycles

    def _run_pieces(self, head, head_rx, pieces):
        """Write head+pieces[0], keep writing further pieces while the unread RX stays
        within budget, read in order. Returns (head_raw, [piece_raw...])."""
        writes = [(head + pieces[0][0], head_rx + pieces[0][1])] + [(b, r) for b, r, _ in pieces[1:]]
        if any(rx > self.RX_BUDGET for _, rx in writes):
            raise ValueError('output batch exceeds MPSSE RX budget')
        raws = []; inflight = []; nxt = 0; outstanding = 0
        while nxt < len(writes) or inflight:
            while nxt < len(writes) and (not inflight or outstanding + writes[nxt][1] <= self.RX_BUDGET):
                b, r = writes[nxt]
                self.ftdi.write_data(b + b'\x87'); inflight.append(r); outstanding += r; nxt += 1
            r = inflight.pop(0); raws.append(self._read(r)); outstanding -= r
        head_raw = raws[0][:head_rx]
        return head_raw, [raws[0][head_rx:]] + raws[1:]

    def refill_sequencer(self, words):
        """One credited FIFO batch plus a fresh credit report, in one USB round trip."""
        from npu_sequencer import FIFO_DEPTH, SEQ_PUSH, SEQ_STATUS
        if not self.fast or not 1 <= len(words) <= FIFO_DEPTH:
            raise ValueError('requires Fast-Stream and one FIFO batch')
        try:
            self._ensure_idle()
            self.irscan(0x12)
            tail = b''
            if len(words) > 1:
                tail = self._stream_write_bytes(words[1:]) + self._encode_scan(72, 0, True)
            tail += self._cmd_bytes(Op.READ, SEQ_STATUS, 0)
            _, raw = self.exchange_batch([(Op.WRITE, SEQ_PUSH, words[0])], tail,
                                         RX72 * (2 if len(words) > 1 else 1))
            if len(words) > 1:
                self._check(self._decode(raw[:RX72], 72), Op.WRITE, SEQ_PUSH+4*(len(words)-1))
            return self._check(self._decode(raw[-RX72:], 72), Op.READ, SEQ_STATUS)
        except Exception:
            self._invalidate_residency()
            raise

    def _prepare_sequenced_frame(self, base, words, span=None, *, resident_script=False, unpack_size=0):
        """Optionally preload the FIFO, then commit the input. Never send GO here."""
        from npu_sequencer import SEQ_PUSH, SINGLE_FRAME

        # Record the expected address of every reply, including both stream tails.
        packet = bytearray()
        replies = []

        def command(op, addr=0, data=0, idle=None):
            packet.extend(self._cmd_bytes(op, addr, data, idle))
            replies.append((op, addr))

        def stream(addr, data):
            packet.extend(self._stream_write_bytes(data))
            if addr == act_codec.INPUT_WINDOW and self.frequency > 1_000_000:
                packet.extend(self._idle(idle))
            packet.extend(self._encode_scan(72, 0, True))
            replies.append((Op.WRITE, addr + 4*len(data)))

        self._ensure_idle()
        self.irscan(0x12)
        if not resident_script:
            command(Op.WRITE, SEQ_PUSH, SINGLE_FRAME[0])
        idle = max(self.idle_tcks, int(128*self.frequency/self.sys_clk_hz) + 4)
        split = False
        if not words:
            # The FIFO tail, HOST_SPAN and BEGIN each return their response during
            # the next IR 12h submit. Only COMMIT needs a separate poll. No GO is
            # in this packet, even if an earlier response is late or faulty.
            packet.extend(self._stream_write_bytes(SINGLE_FRAME[1:]))
            replies.append((Op.WRITE, SEQ_PUSH + 4*(len(SINGLE_FRAME)-1)))
            for op, addr, data in ((Op.WRITE, 0x7c, span), (Op.INPUT_BEGIN, 0, 0),
                                   (Op.INPUT_COMMIT, 0, 0)):
                packet.extend(self._encode_scan(72, (int(op)<<64) | (addr<<32) | data, True))
                packet.extend(self._idle(idle if op == Op.INPUT_COMMIT else self.idle_tcks))
                replies.append((op, addr))
            packet.extend(self._encode_scan(72, 0, True))
        else:
            if not resident_script:
                stream(SEQ_PUSH, SINGLE_FRAME[1:])
            if span is not None:
                command(Op.WRITE, 0x7c, span)
            command(Op.INPUT_BEGIN)
            if unpack_size:
                command(Op.WRITE, act_codec.UNPACK, (unpack_size << 16) | (base - 0x20000))
                base = act_codec.INPUT_WINDOW
            # The decoder consumes 32 bits and may issue several SRAM writes
            # before replying. At high TCK a normal register wait is too short.
            first_idle = idle if unpack_size and self.frequency > 1_000_000 else None
            command(Op.WRITE, base, words[0], first_idle)
            split = len(words) > self.write_chunk_words or 4*len(words) >= self.MODEL_BATCH_BYTES
            if not split:
                prefix_bytes, prefix_replies = len(packet), len(replies)
                if len(words) > 1:
                    stream(base, words[1:])
                command(Op.INPUT_COMMIT, idle=idle)
                if len(packet)+1 > self.MODEL_BATCH_BYTES:
                    # Account for the encoded command overhead too.
                    split = True
                    del packet[prefix_bytes:]
                    del replies[prefix_replies:]
        self._mailbox_idle = False
        self.ftdi.write_data(bytes(packet) + b'\x87')
        raw = self._read(RX72*len(replies))
        for i, (op, addr) in enumerate(replies):
            response = self._decode(raw[i*RX72:(i+1)*RX72], 72)
            if self._check(response, op, addr, pending_ok=op == Op.INPUT_COMMIT) is None:
                self._poll_until(op, addr)
        self._mailbox_idle = True
        if split:
            # All register replies have been drained before the write-only IR 15h transfers.
            for start in range(1, len(words), self.write_chunk_words):
                self.stream_write(words[start:start+self.write_chunk_words])
            self.exchange(Op.INPUT_COMMIT)

    def sequenced_infer(self, words, geometry, timeout, *, span=None, readback=None, chain=None,
                        packed_input=None, pack_output=False):
        """Fast-Stream data, one FIFO segment or one resident chain. Single producer, no automatic replay."""
        import math
        from npu_sequencer import (CHAIN_CYCLES, CHAIN_GO, CLEAR, FIFO_DEPTH, GO, SEQ_CONTROL, SEQ_ID, SEQ_SIGNATURE,
                                   SEQ_STATUS, SINGLE_FRAME, SequencerFault, SequencerStatus)
        if not self.fast:
            raise ValueError('sequenced inference requires MPSSE fast=True')
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('timeout must be positive and finite')
        in_base, in_len, out_base, out_len = geometry
        if span is not None:
            in_base += span & 0xffff
            in_len = (span >> 16) & 0x7fff
        if readback is not None:
            out_base, out_len = readback
        if chain is not None and (not in_len or not out_len):
            raise ValueError('resident script requires external input and readback')
        if len(words) != (in_len+3)//4 or (span is None and not in_len) or out_len < 0:
            raise ValueError('invalid sequenced input/output size')
        started = time.monotonic()
        deadline = started + timeout

        def check_timeout():
            if time.monotonic() >= deadline:
                raise TimeoutError('sequencer timeout; inspect state before retrying')

        try:
            if not self._seq_clean:
                signature, state, old_span = self.read_words_batch([SEQ_ID, SEQ_STATUS, 0x7c])
                if signature != SEQ_SIGNATURE:
                    raise RuntimeError('sequencer signature mismatch')
                status = SequencerStatus.decode(state)
                if status.faulted:
                    raise SequencerFault(status)
                if state != FIFO_DEPTH:
                    raise RuntimeError('sequencer busy or contains prior state; inspect before clearing')
                if old_span and span is None:
                    self.exchange(Op.WRITE, 0x7c, 0)
            self._seq_clean = False
            actual = self._cached_io_geometry or tuple(self.read_words_batch(_IO_GEOMETRY_REGS))
            if actual != geometry:
                raise RuntimeError('model geometry changed; reload the model')
            self._cached_io_geometry = actual
            check_timeout()
            self._prepare_sequenced_frame(0x20000 + in_base, packed_input or words, span,
                                           resident_script=chain is not None,
                                           unpack_size=in_len if packed_input else 0)
            uploaded = time.monotonic()
            check_timeout()

            # GO is issued only after successful upload. A prediction miss only reads status.
            key = getattr(self, '_image_key', None)
            go = (Op.WRITE, SEQ_CONTROL, GO)
            terminal_count = len(SINGLE_FRAME)
            if chain is not None:
                key = ('chain', chain.script_id, chain.tag)
                go = (Op.WRITE, CHAIN_GO, chain.script_id)
                terminal_count = len(chain.slots)
            expected = self._expected_job_cycles.get(key, 0)
            if span is not None:
                # GO can execute during its 77-TCK reply and the 77-TCK status
                # submit. Leave a small margin and poll on a late completion.
                wait = max(0, math.ceil(expected * 1.01 * self.frequency / self.sys_clk_hz) + 8 - 154)
            else:
                wait = int(expected * 1.05 * self.frequency / self.sys_clk_hz) + 32
            wait = min(wait, 2_000_000)
            tail = self._idle(wait) + self._cmd_bytes(Op.READ, SEQ_STATUS, 0)
            _, raw = self.exchange_batch([go], tail, RX72)
            state = self._check(self._decode(raw, 72), Op.READ, SEQ_STATUS)
            while True:
                status = SequencerStatus.decode(state)
                if status.faulted:
                    raise SequencerFault(status)
                if status.done:
                    if (status.busy or status.free_slots != FIFO_DEPTH
                            or status.word_count != terminal_count or status.error_code):
                        raise RuntimeError(f'invalid sequencer completion: {status}')
                    break
                if not status.busy:
                    raise RuntimeError('sequencer stopped without completing the frame')
                check_timeout()
                state = self.exchange(Op.READ, SEQ_STATUS)
            completed = time.monotonic()
            check_timeout()

            # ACK was executed on chip. Only a verified DONE permits CLEAR.
            finish = (Op.WRITE, SEQ_CONTROL, CLEAR)
            packed_size = 0
            if pack_output:
                # PACK replies with the actual encoded byte count, or zero
                # if the raw words are shorter. Never replay a pending PACK.
                idle = math.ceil(out_len * 14 * self.frequency / self.sys_clk_hz) + self.idle_tcks
                packed_size = self._fast_exchange(Op.WRITE, act_codec.PACK, (out_len << 16) | out_base,
                                                  idle=idle)
                if packed_size >= out_len or packed_size % 4:
                    raise RuntimeError('invalid FPGA activation size')
                if packed_size:
                    # _output_plan uses addresses relative to the activation aperture.
                    out_base = act_codec.OUTPUT_WINDOW - 0x20000
                check_timeout()
            count = ((packed_size or out_len)+3)//4
            if count:
                pieces = self._output_plan(out_base, count, finish)
                self._mailbox_idle = False
                _, raws = self._run_pieces(b'', 0, pieces)
                output, cycles = self._parse_output(raws, pieces, out_base, count, finish)
            else:
                # Intermediate activations stay in SRAM. Learn the wait once per
                # image; subsequent steps need only CLEAR, never a host ACK.
                output = []
                if expected:
                    self.exchange(*finish)
                    cycles = None
                else:
                    values, _ = self.exchange_batch([(Op.READ, 0x38, 0), finish])
                    cycles = values[0]
            self._mailbox_idle = self._seq_clean = True
            self.last_cycles = cycles
            if chain is not None:
                # 0x38 is only the final job. Learn the entire script once.
                if not expected:
                    self._expected_job_cycles[key] = self.exchange(Op.READ, CHAIN_CYCLES)
                self._cached_io_geometry = None
                self._image_key = None
            elif key is not None and cycles:
                self._expected_job_cycles[key] = cycles
            if chain is not None:
                self.last_activation_transfer = dict(input_wire_bytes=4*len(packed_input or words),
                                                     output_wire_bytes=4*count,
                                                     input_packed=bool(packed_input),
                                                     output_packed=bool(packed_size))
            self.last_sequenced_ms = dict(upload_ms=(uploaded-started)*1000,
                                          run_ms=(completed-uploaded)*1000,
                                          read_clear_ms=(time.monotonic()-completed)*1000)
            if packed_size:
                return act_codec.decode_output(output, out_len)
            return b''.join(w.to_bytes(4, 'little') for w in output)[:out_len]
        except Exception:
            self._invalidate_residency()
            raise

    # One write for a warm inference: input (INPUT_BEGIN, first word, IR 15h stream, poll),
    # INPUT_COMMIT, START, an idle wait sized from the model's last cycle count, a status
    # poll, then -- speculatively -- the output read, cycle counter and ACK, with later
    # output chunks pipelined behind it. The output is used only if that status poll shows
    # the job done; otherwise it is discarded (refused accesses only set the sticky
    # overrun, which the next command clears) and the output is read after polling.
    def _fast_infer(self, frame_words, expected_in_bytes, timeout, *, with_exit=False):
        try:
            geometry = self._cached_io_geometry or tuple(self.read_words_batch(_IO_GEOMETRY_REGS))
            self._cached_io_geometry = geometry
            in_base, in_len, out_base, out_len = geometry
            if in_len != expected_in_bytes: raise ValueError(f'expected {in_len} input bytes')
            key = getattr(self, '_image_key', None)
            expected = self._expected_job_cycles.get(key)
            count = (out_len+3)//4
            commit_idle = max(self.idle_tcks, int(128 * self.frequency / self.sys_clk_hz) + 4)
            self._ensure_idle(); self.irscan(0x12); self._mailbox_idle = False
            cmds = [(Op.INPUT_BEGIN, 0, 0)]
            if frame_words: cmds.append((Op.WRITE, 0x20000+in_base, frame_words[0]))
            head = bytearray(b''.join(self._cmd_bytes(*c) for c in cmds)); head_rx = RX72*len(cmds)
            if len(frame_words) > 1:
                head += self._stream_write_bytes(frame_words[1:]) + self._encode_scan(72, 0, True); head_rx += RX72
            wait = int((expected or 0) * 1.05 * self.frequency / self.sys_clk_hz) + 32 if expected else 0
            head += (self._cmd_bytes(Op.INPUT_COMMIT, 0, 0, commit_idle) + self._cmd_bytes(Op.START, 0, 0)
                     + self._idle(min(wait, 2_000_000)) + self._cmd_bytes(Op.READ, 4, 0))
            head_rx += 3*RX72
            # Sample EXIT_STATUS in the same USB transfer as the done poll.
            # A premature sample is discarded and read again after completion.
            if with_exit:
                head += self._cmd_bytes(Op.READ, 0x70, 0)
                head_rx += RX72
            started = time.monotonic()
            pieces = self._output_plan(out_base, count) if (expected and count) else []
            if pieces:
                head_raw, praws = self._run_pieces(bytes(head), head_rx, pieces)
            else:
                self.ftdi.write_data(bytes(head) + b'\x87'); head_raw = self._read(head_rx); praws = []
            at = 0
            for op, addr, _ in cmds:
                self._check(self._decode(head_raw[at:at+RX72], 72), op, addr); at += RX72
            if len(frame_words) > 1:
                last = 0x20000+in_base+4*(len(frame_words)-1)
                if self._check(self._decode(head_raw[at:at+RX72], 72), Op.WRITE, last, pending_ok=True) is None:
                    raise RuntimeError('input stream write not complete before INPUT_COMMIT; state uncertain')
                at += RX72
            self._check(self._decode(head_raw[at:at+RX72], 72), Op.INPUT_COMMIT, 0); at += RX72
            self._check(self._decode(head_raw[at:at+RX72], 72), Op.START, 0); at += RX72
            status = self._decode(head_raw[at:at+RX72], 72)
            st = status >> 64
            done = (st & 0x80) and not (st & 0x40) and not (st & 0x3f) and ((status>>32)&0xffffffff) == 4 \
                and (status & 8) and not (status & 64)
            words = None; cycles = None
            if done and pieces:
                try:
                    words, cycles = self._parse_output(praws, pieces, out_base, count)
                except RuntimeError:
                    words = None
            if words is None:
                self.speculation_misses = getattr(self, 'speculation_misses', 0) + 1
                self._mailbox_idle = False
                status = self.exchange(Op.READ, 4)     # a fresh submit also clears a sticky overrun
                while True:
                    if status & 64: raise RuntimeError(f'NPU fault {self.exchange(Op.READ, 8)}, operator {self.exchange(Op.READ, 0x34)}')
                    if status & 8: break
                    if time.monotonic()-started >= timeout: raise TimeoutError('inference still active')
                    status = self.exchange(Op.READ, 4)
                if count:
                    pieces = self._output_plan(out_base, count)
                    _, praws = self._run_pieces(b'', 0, pieces)
                    words, cycles = self._parse_output(praws, pieces, out_base, count)
                else:
                    cycles = self.exchange(Op.READ, 0x38); self.exchange(Op.ACK)
                    words = []
            self._mailbox_idle = True
            self.acked = True
            self.last_cycles = cycles
            if key is not None and cycles: self._expected_job_cycles[key] = cycles
            wait_ms = int((time.monotonic()-started)*1000)
            output = b''.join(w.to_bytes(4,'little') for w in words)[:out_len]
            if with_exit:
                exit_status = (self._check(self._decode(head_raw[-RX72:], 72), Op.READ, 0x70)
                               if done else self.exchange(Op.READ, 0x70))
                return output, exit_status
            return output, wait_ms
        except Exception:
            self._invalidate_residency()
            raise

    def close(self):
        self._invalidate_residency()
        self.ftdi.close()


def create_transport(backend='openocd', *, host='127.0.0.1', port=6666, ftdi_url='ftdi://ftdi:232h/1', tck_khz=1000, timeout=5.0, batch_rpc=True, sys_clk_mhz=50.0, fast=False, batch_stream=False):
    if batch_stream and (backend != 'mpsse' or not fast):
        raise ValueError('batch_stream requires fast MPSSE')
    if backend == 'mpsse':
        extra = {'fast': True} if fast else {}
        if batch_stream:
            extra['batch_stream'] = True
        transport = FtdiMpsseTransport(ftdi_url, tck_khz*1000, timeout, sys_clk_hz=int(round(sys_clk_mhz * 1e6)), **extra)
        return transport, transport.close
    if backend != 'openocd': raise ValueError('unknown JTAG backend')
    rpc = TclRpc(host, port, timeout)
    try:
        return JtagTransport(rpc, timeout=timeout, batch_rpc=batch_rpc), rpc.close
    except Exception:
        rpc.close()
        raise


def signed32(value):
    return value if value<2**31 else value-2**32


class Npu:
    def __init__(self,transport):
        self.transport=transport
        actual_abi = self.read(0)
        if actual_abi != ABI:
            raise RuntimeError(
                f'NPU ABI mismatch: host expects 0x{ABI:08x}, hardware reports 0x{actual_abi:08x}'
            )
    def command(self,op,addr=0,data=0):
        if op == Op.RESET or (op == Op.WRITE and addr == LIB_OPEN):
            self.__dict__.pop('_library', None)
            self.__dict__.pop('_resident_chain', None)
        if op == Op.RESET or (op == Op.WRITE and addr == LIB_SELECT):
            self.__dict__.pop('manifest', None)
            self.__dict__.pop('rice_stats', None)
        return self.transport.exchange(op,addr,data)
    def write_block(self,addr,words):
        """Write consecutive words; bursts after the first when the transport can."""
        if not words:return
        if hasattr(self.transport,'write_block'):
            return self.transport.write_block(addr, words)
        self.write(addr,words[0])
        if len(words)>1 and hasattr(self.transport,'burst_write'):self.transport.burst_write(list(words[1:]))
        else:
            for i,w in enumerate(words[1:],1):self.write(addr+4*i,w)
    def read_block(self,addr,count):
        if count<=0:return []
        if hasattr(self.transport,'read_block'):
            return self.transport.read_block(addr, count)
        first=self.read(addr)
        if count>1 and hasattr(self.transport,'burst_read'):return [first]+self.transport.burst_read(count-1)
        return [first]+[self.read(addr+4*i) for i in range(1,count)]
    def read(self,addr):return self.command(Op.READ,addr)
    def write(self,addr,data):return self.command(Op.WRITE,addr,int(data)&0xffffffff)
    def status(self):
        s=self.read(4)
        return dict(busy=bool(s&1),model_ready=bool(s&2),input_ready=bool(s&4),done=bool(s&8),
                    faulted=bool(s&64),error=self.read(8),error_op=self.read(0x34),
                    cycles=self.read(0x38),issues=self.read(0x3c),writes=self.read(0x40))
    def performance(self):
        """Read a completed/idle job's passive counters; never reset or ACK it."""
        if self.read(0x68)!=0x00010018:
            raise RuntimeError('requires performance extension v1 with 24 counters')
        job=self.read(0x2c)
        status=self.read(4)
        if status&1:
            raise RuntimeError('performance counters require an idle/completed NPU')
        values={name:self.read(0x100+4*i) for i,name in enumerate(PERF_NAMES)}
        if self.read(0x2c)!=job or self.read(4)!=status:
            raise RuntimeError('job changed during performance read; discard counters')
        return dict(job=job,**values)
    def configure_trace(self, pc=0, offset=0, trigger_slot=False, enabled=True):
        """Arm the next job; caller must ACK any completed result first."""
        if not 0<=pc<128 or not 0<=offset<2**32:
            raise ValueError('trace PC must be 0..127 and offset must fit uint32')
        self.write(0x188,(pc<<4)|(int(bool(trigger_slot))<<1)|int(bool(enabled)))
        self.write(0x18c,offset)
    def trace(self, include_samples=True):
        from npu_trace import decode_sample
        status=self.read(4);job=self.read(0x2c)
        if status&1:raise RuntimeError('trace requires an idle/completed NPU')
        if self.read(0x180)!=0x00040080:raise RuntimeError('requires INT4 trace extension v4, 128-bit samples')
        header={name:self.read(addr) for name,addr in (
            ('depth',0x184),('configured_control',0x188),('configured_offset',0x18c),
            ('flags',0x190),('count',0x194),('first_cycle',0x198),('last_cycle',0x19c),
            ('sample_stride',0x1a0),('operator_stride',0x1a4),('max_ops',0x1a8),
            ('captured_control',0x1ac),('captured_offset',0x1b0))}
        if header['depth'] not in (0,1024) or header['count']>header['depth'] or header['sample_stride']!=16 or header['operator_stride']!=32 or header['max_ops'] not in (0,128):
            raise RuntimeError('unsupported/corrupt trace geometry')
        if include_samples and header['depth']==0:
            raise RuntimeError('waveform trace is not enabled in this hardware build; use trace(include_samples=False) for operator summaries')
        if not include_samples and header['max_ops']==0:
            raise RuntimeError('per-operator summaries are not enabled in this hardware build (ASIC default); the global performance counters remain available')
        # Summaries absent (max_ops 0): waveform-only capture, no operator rows.
        op_count=self.read(0x14) if header['max_ops'] else 0
        if op_count>128:raise RuntimeError('corrupt trace operator count')
        names=('start_cycle','end_cycle','descriptor','flags','wait_activation_cycles','wait_weight_cycles','wait_slot_cycles','mac_issues')
        operators=[]
        for pc in range(op_count):
            row={name:self.read(0x200+pc*32+i*4) for i,name in enumerate(names)}
            row.update(pc=pc,opcode=row['descriptor']&255)
            row['duration_cycles']=((row['end_cycle']-row['start_cycle'])&0xffffffff) if row['flags']&6 else None
            operators.append(row)
        samples=[]
        if include_samples:
            for index in range(header['count']):
                words=[self.read(0x2000+index*16+i*4) for i in range(4)]
                samples.append(dict(words=words,**decode_sample(words)))
            if samples and (samples[0]['cycle']!=header['first_cycle'] or samples[-1]['cycle']!=header['last_cycle']):
                raise RuntimeError('trace timestamps do not match header')
            if any(((b['cycle']-a['cycle'])&0xffffffff)!=1 for a,b in zip(samples,samples[1:])):
                raise RuntimeError('trace samples are not consecutive')
            if any(x['pc']!=((header['captured_control'] >>4)&255) for x in samples):
                raise RuntimeError('trace PC does not match capture configuration')
        if self.read(0x2c)!=job or self.read(4)!=status:
            raise RuntimeError('job changed during trace read; discard capture')
        return dict(version=4,job=job,status=status,header=header,operators=operators,samples=samples)
    def _model_stream(self, package, rice, transport_supports_rice):
        image = package.image
        stats = None
        encode_ms = 0.0
        if rice is not False and rice is not None:
            if transport_supports_rice and self.features() & 2:
                start = time.perf_counter()
                words, stats = _encode_rice_image(image, package.manifest['op_count'])
                encode_ms = (time.perf_counter() - start) * 1000
                if rice is True or 4 * len(words) < len(image):
                    return 0x30000, words, stats, encode_ms
            elif rice is True:
                raise RuntimeError('transport or hardware lacks the Rice model-load extension')
        words = [int.from_bytes(image[o:o+4], 'little') for o in range(0, len(image), 4)]
        return 0x10000, words, stats, encode_ms

    def _model_config(self, package):
        m=package.manifest
        # All host checks happen before MODEL_BEGIN invalidates the old model.
        pipeline=getattr(self.transport,'supports_pipeline_rpc',False)
        regs=(0x50,0x54,0x58,0x5c,0x60,0x6c)
        caps=dict(zip(regs,self.transport.read_words_batch(regs))) if pipeline else {r:self.read(r) for r in regs}
        if caps[0x6c]!=NUMERIC_FORMAT or m.get('numeric_format')!=NUMERIC_FORMAT or m.get('packing')!='low_nibble_first':
            raise ValueError('requires packed INT4 / INT32 / Q15 model format')
        if m['abi']!=ABI or m.get('rows')!=(caps[0x58]>>16) or m['cols']!=(caps[0x58]&65535):raise ValueError('ABI/array mismatch; recompile package')
        if len(package.image)!=m['model_bytes'] or len(package.image)%4 or len(package.image)>caps[0x54]:raise ValueError('model capacity/length')
        if not 0<m['op_count']<=caps[0x60] or (m['activation_peak']>caps[0x50] or any(t['base']+t['bytes']>caps[0x50]-len(package.image) for t in m['tensors'].values())):raise ValueError('program/activation capacity')
        pairs=list(zip(range(0x10,0x28,4),(m[k] for k in ('model_bytes','op_count','input_base','input_bytes','output_base','output_bytes'))))
        pairs.append((0x64,int(m['input_dtype']=='i32')))
        if m.get('scratch_base',0):pairs.append((0x78,m['scratch_base']))
        return pairs

    def install_model_library(self, packages):
        """Install a complete FPGA model set in slot order. Leaves the active model intact."""
        packages = tuple(packages)
        if not 1 <= len(packages) <= 16:
            raise ValueError('library needs 1..16 programs')
        if not getattr(self.transport, 'fast', False) or not hasattr(self.transport, 'select_library_slot'):
            raise RuntimeError('model library requires fast MPSSE')
        if self.read(LIB_ID) != LIB_SIGNATURE:
            raise RuntimeError('FPGA model library unavailable')
        image = bytearray()
        tails = {}
        directory = []
        for pkg in packages:
            regs = dict(self._model_config(pkg))
            split = 64*regs[0x14]
            if split > len(pkg.image):
                raise ValueError('incomplete descriptors')
            head = len(image)//4
            image.extend(pkg.image[:split])
            tail = bytes(pkg.image[split:])
            if tail not in tails:
                tails[tail] = len(image)//4 if tail else 0
                image.extend(tail)
            if len(image) > 32768:
                raise ValueError('32 KiB model library capacity exceeded')
            directory.extend(regs[r] for r in range(0x10,0x28,4))
            directory.extend([regs[0x64] | (regs.get(0x78,0)<<16), head | (tails[tail]<<16)])
        count = len(image)//4
        packed = struct.pack(f'<{len(directory)}I', *directory)
        digest = hashlib.sha256(packed + image).digest()
        tag = (int.from_bytes(digest[:4], 'little') & 0xfffffff) or 1
        # Replacing a set immediately invalidates all previous handles. SEAL
        # checks both append counts before any selection is permitted.
        self.write(LIB_OPEN, tag)
        self.write_block(LIB_DIRECTORY, directory)
        words = struct.unpack(f'<{count}I', image)
        chunk = self.transport.write_chunk_words
        for i in range(0, count, chunk):
            self.write_block(LIB_IMAGE+4*i, words[i:i+chunk])
        self.write(LIB_SEAL, (len(packages)<<16) | count)
        self._library = (tag, tuple(dict(p.manifest) for p in packages))
        return dict(tag=tag, slots=len(packages), model_bytes=len(image), directory_bytes=len(packed),
                    raw_bytes=sum(len(p.image) for p in packages))

    def select_model(self, slot, *, expected_tag=None):
        """Restore a validated model from this Npu's last installed library."""
        if not hasattr(self, '_library'):
            raise RuntimeError('install model library first')
        tag, manifests = self._library
        if expected_tag is not None and expected_tag != tag:
            raise RuntimeError('model library replaced')
        if not isinstance(slot, int) or not 0 <= slot < len(manifests):
            raise ValueError('invalid model slot')
        self.__dict__.pop('manifest', None)
        self.__dict__.pop('rice_stats', None)
        self.transport.select_library_slot((tag<<4) | slot, manifests[slot])
        self.manifest = dict(manifests[slot])
        self._host_span_set = False

    def install_resident_chain(self, slots=None):
        """Store one FPGA script. The caller supplies a no-spill program order."""
        from npu_sequencer import (CHAIN_ID, CHAIN_OPEN, CHAIN_PUSH, CHAIN_SEAL,
                                   CHAIN_SIGNATURE, FIFO_DEPTH, SEQ_STATUS, ResidentChain)
        if not hasattr(self, '_library'):
            raise RuntimeError('install model library first')
        tag, manifests = self._library
        slots = tuple(range(len(manifests)) if slots is None else slots)
        if not 1 <= len(slots) <= 16 or any(type(i) is not int or not 0 <= i < len(manifests) for i in slots):
            raise ValueError('script needs 1..16 valid library slots')
        if self.read(CHAIN_ID) != CHAIN_SIGNATURE:
            raise RuntimeError('FPGA resident script unavailable')
        if self.read(SEQ_STATUS) != FIFO_DEPTH:
            raise RuntimeError('sequencer not empty or in terminal state')
        digest = hashlib.sha256(struct.pack('<I', tag) + bytes(slots)).digest()
        script_id = int.from_bytes(digest[:4], 'little') or 1
        self.__dict__.pop('_resident_chain', None)
        self.write(CHAIN_OPEN, script_id)
        self.write_block(CHAIN_PUSH, slots)
        self.write(CHAIN_SEAL, (tag << 4) | (len(slots) - 1))
        self._resident_chain = ResidentChain(tag, script_id, slots)
        return self._resident_chain

    def run_resident_chain(self, chain, payload, *, readback=None, timeout=10, activation_compression=False):
        """Select and feed the first job, issue one GO, read the final activation range."""
        if not hasattr(self, '_library') or self._library[0] != chain.tag:
            raise RuntimeError('model library missing or replaced')
        if getattr(self, '_resident_chain', None) != chain:
            raise RuntimeError('resident script missing or replaced')
        manifests = self._library[1]
        first, last = manifests[chain.slots[0]], manifests[chain.slots[-1]]
        payload = bytes(payload)
        if len(payload) != first['input_bytes']:
            raise ValueError('chain requires the complete first input')
        if readback is None:
            readback = (last['output_base'], last['output_bytes'])
        base, size = readback
        # Split top/bottom outputs can span more than the last job's own result.
        limit = self.transport.read_words_batch([0x50])[0] - last['model_bytes']
        if base < 0 or base % 4 or size <= 0 or base + size > limit:
            raise ValueError('invalid final activation range')
        words = [int.from_bytes(payload[i:i+4], 'little') for i in range(0, len(payload), 4)]
        geometry = tuple(first[k] for k in ('input_base', 'input_bytes', 'output_base', 'output_bytes'))
        packed_input = None
        pack_output = False
        if activation_compression:
            # At 1 MHz a separate 159-TCK UNPACK header costs about 20 B.
            # Smaller outputs rarely amortize PACK and an extra round trip.
            if len(payload) >= 32 and len(payload) % 4 == 0:
                candidate = act_codec.encode_input(payload)
                if 4*len(candidate) + 20 < len(payload):
                    packed_input = candidate
            pack_output = 256 <= size <= 4096 and size % 4 == 0
            if (packed_input or pack_output) and not getattr(self, '_activation_profile', None):
                sig = self.read(act_codec.ID)
                if sig == act_codec.SIGNATURE:
                    self._activation_profile = 'full'
                elif sig == act_codec.SIGNATURE_UNPACK_ONLY:
                    self._activation_profile = 'unpack'
                else:
                    raise RuntimeError('FPGA activation profile unavailable')
            if getattr(self, '_activation_profile', None) == 'unpack':
                pack_output = False
        self.select_model(chain.slots[0], expected_tag=chain.tag)
        self.__dict__.pop('manifest', None)
        result = self.transport.sequenced_infer(words, geometry, timeout, span=(1 << 31) | (len(payload) << 16),
                                                readback=readback, chain=chain,
                                                packed_input=packed_input, pack_output=pack_output)
        self.manifest = dict(last)
        self._host_span_set = True
        return result

    def load_model(self,package,rice='auto'):
        """Load a model transactionally and return payload statistics for the successful load."""
        if rice is not True and rice is not False and rice is not None and rice != 'auto':
            raise ValueError("rice must be 'auto', True, False or None")
        pairs = self._model_config(package)
        m = package.manifest
        pipeline = getattr(self.transport,'supports_pipeline_rpc',False)
        image_addr_supported = getattr(self.transport, 'supports_image_addr', False)
        addr, words, stats, encode_ms = self._model_stream(package, rice, not pipeline or image_addr_supported)
        self._commit_image(m, pairs, addr, words)
        if stats is not None:
            self.rice_stats = {**stats, 'modes': list(stats['modes'])}
        return dict(image_bytes=len(package.image), payload_bytes=4 * len(words),
                    rice_used=addr == 0x30000, rice_encode_ms=encode_ms)

    def _commit_image(self, m, pairs, addr, words):
        """Submit a checked configuration and stream. A staged restore has no stream."""
        pipeline = getattr(self.transport, 'supports_pipeline_rpc', False)
        image_addr_supported = getattr(self.transport, 'supports_image_addr', False)
        if pipeline and not image_addr_supported and addr != 0x10000:
            raise RuntimeError('transport cannot select the Rice window')
        self.__dict__.pop('manifest', None)
        self.__dict__.pop('rice_stats', None)
        if pipeline:
            if image_addr_supported:
                self.transport.pipeline_load_model(pairs,words,image_addr=addr)
            else:
                self.transport.pipeline_load_model(pairs,words)
        else:
            self.command(Op.MODEL_BEGIN)
            for reg, value in pairs:
                self.write(reg, value)
            self.write_block(addr, words)
            self.command(Op.MODEL_COMMIT)
        self.manifest=dict(m)
        self._host_span_set = False
    def infer_values(self,values,timeout=10):
        if not hasattr(self,'manifest'):raise RuntimeError('load a model before typed inference')
        m=self.manifest;values=list(values)
        if len(values)!=m['input_elements']:raise ValueError('input element count')
        return decode_tensor(self.infer(encode_tensor(values,m['input_dtype']),timeout),m['output_dtype'],m['output_elements'])
    def infer_sequenced(self, frame, timeout=10):
        """Infer one packed frame via Fast-Stream and on-chip START/WAIT/ACK.

        Requires an already loaded model and MPSSE fast=True. Inspect the sequencer
        and controller after errors before clearing or attempting another frame.
        """
        if not hasattr(self, 'manifest'):
            raise RuntimeError('load a model before sequenced inference')
        if not hasattr(self.transport, 'sequenced_infer'):
            raise ValueError('sequenced inference requires a Fast-Stream transport')
        m = self.manifest
        frame = bytes(frame)
        if len(frame) != m['input_bytes']:
            raise ValueError(f"expected {m['input_bytes']} input bytes")
        if m['input_dtype'] in ('i4', 'u4') and m['input_elements']%2 and frame[-1]&0xf0:
            raise ValueError('nonzero INT4 input padding nibble')
        words = [int.from_bytes(frame[i:i+4], 'little') for i in range(0, len(frame), 4)]
        geometry = tuple(m[k] for k in ('input_base', 'input_bytes', 'output_base', 'output_bytes'))
        if getattr(self, '_host_span_set', False):
            self.write(0x7c, 0)
        result = self.transport.sequenced_infer(words, geometry, timeout)
        self._host_span_set = False
        return result

    def infer(self,frame,timeout=10,*,with_exit=False):
        """Return raw logits or (logits, EXIT_STATUS) from this job."""
        frame=bytes(frame)
        if getattr(self.transport,'supports_pipeline_rpc',False):
            m=getattr(self,'manifest',None)
            if m and len(frame)==m['input_bytes'] and m['input_dtype'] in ('i4','u4') and m['input_elements']%2 and frame[-1]&0xf0:
                raise ValueError('nonzero INT4 input padding nibble')
            words=[int.from_bytes(frame[o:o+4].ljust(4,b'\0'),'little') for o in range(0,len(frame),4)]
            if getattr(self, '_host_span_set', False):
                self.write(0x7c, 0)
                self._host_span_set = False
            if with_exit and isinstance(self.transport, FtdiMpsseTransport) and self.transport.fast:
                result, status = self.transport._fast_infer(words, len(frame), timeout, with_exit=True)
                if m and len(result) != m['output_bytes']:
                    raise ValueError('output length mismatch')
                return result, status
            result,_wait_ms=self.transport.pipeline_infer(words,len(frame),timeout=timeout)
            if m and len(result)!=m['output_bytes']: raise ValueError('output length mismatch')
            if not getattr(self.transport,'acked',False):  # the fast MPSSE path ACKs in its output batch
                self.command(Op.ACK)
            return (result, self.read(0x70)) if with_exit else result
        if getattr(self,'_host_span_set',False):
            self.write(0x7c,0);self._host_span_set=False
        base=self.read(0x18);length=self.read(0x1c)
        if len(frame)!=length:raise ValueError(f'expected {length} input bytes')
        m=getattr(self,'manifest',None)
        if m and m['input_dtype'] in ('i4','u4') and m['input_elements']%2 and frame[-1]&0xf0:
            raise ValueError('nonzero INT4 input padding nibble')
        self.command(Op.INPUT_BEGIN)
        self.write_block(0x20000+base,[int.from_bytes(frame[o:o+4].ljust(4,b'\0'),'little') for o in range(0,len(frame),4)])
        self.command(Op.INPUT_COMMIT);self.command(Op.START)
        deadline=time.monotonic()+timeout
        while True:
            s=self.read(4)
            if s&64:raise RuntimeError(f'NPU fault {self.read(8)}, operator {self.read(0x34)}')
            if s&8:break
            if time.monotonic()>deadline:raise TimeoutError('inference still active; inspect status, do not automatically retry START')
            time.sleep(0.001)
        base=self.read(0x20);length=self.read(0x24)
        result=b''.join(v.to_bytes(4,'little') for v in self.read_block(0x20000+base,(length+3)//4))[:length]
        self.command(Op.ACK)
        return (result, self.read(0x70)) if with_exit else result

    # ---------------------------------------------------------------- resident activations
    def features(self):
        """Feature bits at 0x80 (bit0: resident activations, bit1: Rice model load,
        bit2: sparse delta input 0x38000, bit3: ring input buffer 0x8c);
        0 on hardware without the register. Read once per Npu."""
        if not hasattr(self,'_features'):
            try:self._features=self.read(0x80)
            except Exception:self._features=0
        return self._features
    def set_input_ring(self, offset_bytes: int):
        """Set CSR 0x8c (INPUT_RING) for circular 1D/audio sliding-window input."""
        if not (self.features() & delta_stream.FEATURE_RING_INPUT):
            raise RuntimeError('hardware lacks the ring-input-buffer extension')
        if offset_bytes < 0 or (offset_bytes & 3) != 0:
            raise ValueError('input ring offset must be non-negative and 4-byte aligned')
        self.write(delta_stream.INPUT_RING_CSR, offset_bytes)
    def _run_delta_words(self, delta_words, timeout=10):
        self.command(Op.INPUT_BEGIN)
        self.write_block(delta_stream.DELTA_WINDOW, delta_words)
        self.command(Op.INPUT_COMMIT);self.command(Op.START)
        deadline=time.monotonic()+timeout
        while True:
            s=self.read(4)
            if s&64:raise RuntimeError(f'NPU fault {self.read(8)}, operator {self.read(0x34)}')
            if s&8:break
            if time.monotonic()>deadline:raise TimeoutError('inference still active; inspect status, do not automatically retry START')
            time.sleep(0.001)
        base=self.read(0x20);length=self.read(0x24)
        result=b''.join(v.to_bytes(4,'little') for v in self.read_block(0x20000+base,(length+3)//4))[:length]
        self.command(Op.ACK)
        return result
    def infer_delta(self, frame, prev_frame=None, timeout=10, *, merge_gap=1):
        """Run inference sending only changed 32-bit words via 0x38000 SKIP_AND_WRITE."""
        frame=bytes(frame)
        if prev_frame is not None and (self.features() & delta_stream.FEATURE_DELTA_INPUT):
            words, stats = delta_stream.encode_sparse_delta(bytes(prev_frame), frame, merge_gap=merge_gap)
            self.last_delta_stats = stats
            if words is not None:
                return self._run_delta_words(words, timeout=timeout)
        self.last_delta_stats = dict(raw_bytes=len(frame), wire_bytes=((len(frame)+3)//4)*4,
                                     changed_words=(len(frame)+3)//4, runs=0, savings_ratio=0.0)
        return self.infer(frame, timeout=timeout)
    def infer_ring_step(self, ring, new_column, timeout=10):
        """Push one new column into the on-chip ring buffer and run inference."""
        need = delta_stream.FEATURE_DELTA_INPUT | delta_stream.FEATURE_RING_INPUT
        if (self.features() & need) != need:
            raise RuntimeError('hardware lacks sparse-delta or ring-input extension')
        write_offset, next_ring, col = ring.push_column(bytes(new_column))
        delta_words = delta_stream.ring_column_delta_words(write_offset, col)
        self.set_input_ring(next_ring)
        return self._run_delta_words(delta_words, timeout=timeout)
    def read_activation(self,base,length):
        """Read bytes from activation SRAM while idle or holding an un-ACKed result."""
        if length<=0:return b''
        if base%4:raise ValueError('activation reads must be 4-byte aligned')
        return b''.join(v.to_bytes(4,'little') for v in self.read_block(0x20000+base,(length+3)//4))[:length]
    def run_resident(self,writes=(),reads=(),timeout=10,*,sequenced=False):
        """Run the loaded program on activations left in SRAM by earlier jobs.

        writes: (byte offset inside the validated input span, payload) regions the host
        supplies; every other byte of the span is used as already resident. An empty list
        runs purely on resident data. reads: (activation base, length) regions returned
        after completion. Requires feature bit 0. With sequenced=True, the
        on-chip START/WAIT/ACK segment runs once per loaded program and the
        host reads only requested SRAM ranges after the segment finishes."""
        if not self.features()&1:raise RuntimeError('hardware lacks the resident-activation extension')
        regions=[(off,bytes(data)) for off,data in writes] or [(0,b'')]
        if sequenced:
            if not hasattr(self, 'manifest') or not getattr(self.transport, 'fast', False):
                raise RuntimeError('sequenced residency requires a loaded model and MPSSE fast=True')
            m = self.manifest
            geometry = tuple(m[k] for k in ('input_base','input_bytes','output_base','output_bytes'))
            for off, data in regions:
                if off < 0 or off%4 or len(data) >= 1<<15 or off+len(data) > m['input_bytes']:
                    raise ValueError('invalid resident input region')
            reads = list(reads)
            for base, length in reads:
                if base < 0 or base%4 or length < 0 or base+length > self.transport.read_words_batch([0x50])[0]:
                    raise ValueError('invalid resident read range')
            # Earlier regions are ordinary commits. Only the last one starts a job.
            off, data = regions.pop()
        for offset,payload in regions:
            if offset%4 or len(payload)>=1<<15:raise ValueError('host region offset must be 4-aligned and < 32 KiB long')
            self.write(0x7c,(1<<31)|(len(payload)<<16)|offset);self._host_span_set=True
            self.command(Op.INPUT_BEGIN)
            if payload:
                self.write_block(0x20000+self.read(0x18)+offset,
                                 [int.from_bytes(payload[o:o+4], 'little') for o in range(0,len(payload),4)])
            self.command(Op.INPUT_COMMIT)
        if sequenced:
            self._host_span_set = True
            span = (1<<31) | (len(data)<<16) | off
            words = [int.from_bytes(data[o:o+4], 'little') for o in range(0,len(data),4)]
            first = self.transport.sequenced_infer(words, geometry, timeout, span=span,
                                                   readback=reads[0] if reads else (0,0))
            return [first, *(self.read_activation(b,n) for b,n in reads[1:])] if reads else []
        self.command(Op.START)
        deadline=time.monotonic()+timeout
        while True:
            s=self.read(4)
            if s&64:raise RuntimeError(f'NPU fault {self.read(8)}, operator {self.read(0x34)}')
            if s&8:break
            if time.monotonic()>deadline:raise TimeoutError('inference still active; inspect status, do not automatically retry START')
            time.sleep(0.001)
        out=[self.read_activation(b,n) for b,n in reads]
        self.command(Op.ACK)
        return out

def main():
    from npu_program import Package
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('command',choices=['status','perf','trace','trace-config','reset','infer','infer-many'])
    p.add_argument('--package',type=Path);p.add_argument('--input',type=Path);p.add_argument('--output',type=Path)
    p.add_argument('--inputs',type=Path,nargs='+',help='ordered input files for infer-many')
    p.add_argument('--legacy-rpc',action='store_true',help='use separate RPC calls for the mailbox handshake; bursts remain enabled')
    p.add_argument('--host',default='127.0.0.1');p.add_argument('--port',type=int,default=6666)
    p.add_argument('--pc',type=int,default=0);p.add_argument('--offset',type=int,default=0)
    p.add_argument('--trigger-slot',action='store_true');p.add_argument('--disable',action='store_true')
    p.add_argument('--period-ns',type=int,default=20)
    p.add_argument('--backend', choices=['openocd','mpsse'], default='openocd')
    p.add_argument('--ftdi-url', default='ftdi://ftdi:232h/1')
    p.add_argument('--sys-clk-mhz', type=float, default=50.0)
    p.add_argument('--tck-khz', type=int, default=1000)
    p.add_argument('--fast', action='store_true', help='mpsse: low-round-trip protocol with IR 15h/16h streams')
    p.add_argument('--batch-stream', action='store_true', help='mpsse --fast: larger bounded Fast-Stream transfers')
    args=p.parse_args()
    transport, closer=create_transport(args.backend, host=args.host, port=args.port, ftdi_url=args.ftdi_url,
                                       tck_khz=args.tck_khz, batch_rpc=not args.legacy_rpc,
                                       sys_clk_mhz=args.sys_clk_mhz, fast=args.fast, batch_stream=args.batch_stream)
    try:
        npu=Npu(transport)
        if args.command=='status':print(json.dumps(npu.status(),indent=2))
        elif args.command=='perf':print(json.dumps(npu.performance(),indent=2))
        elif args.command=='trace-config':npu.configure_trace(args.pc,args.offset,args.trigger_slot,not args.disable)
        elif args.command=='trace':
            from npu_trace import export_trace
            if not args.output:p.error('trace requires --output path.vcd')
            capture=npu.trace()
            if args.package:
                import struct
                package=Package.load(args.package)
                if package.manifest['op_count']!=len(capture['operators']):raise ValueError('package/trace operator count mismatch')
                for row in capture['operators']:
                    if row['flags']&8 and row['descriptor']!=struct.unpack_from('<I',package.image,row['pc']*64)[0]:
                        raise ValueError('package/trace descriptor mismatch')
                    if row['pc']<len(package.manifest['groups']):row['logical_ops']=package.manifest['groups'][row['pc']]
            print(json.dumps(export_trace(capture,args.output,args.period_ns),indent=2))
        elif args.command=='reset':npu.command(Op.RESET)
        elif args.command=='infer-many':
            if not args.package or not args.inputs or not args.output:
                p.error('infer-many requires --package, --inputs and a new --output directory')
            package=Package.load(args.package)
            frames=[path.read_bytes() for path in args.inputs]
            if any(len(frame)!=package.manifest['input_bytes'] for frame in frames):
                raise ValueError('input length differs from package')
            args.output.mkdir(parents=True,exist_ok=False)
            report={'passed':False,'model_loads':0,'runs':[]}
            try:
                started=time.perf_counter_ns();npu.load_model(package)
                report['model_load_ms']=(time.perf_counter_ns()-started)/1e6
                report['model_loads']=1
                for index,(path,frame) in enumerate(zip(args.inputs,frames)):
                    started=time.perf_counter_ns();result=npu.infer(frame)
                    elapsed=(time.perf_counter_ns()-started)/1e6
                    target=args.output/f'{index:04d}.bin';target.write_bytes(result)
                    report['runs'].append({'input':str(path),'output':target.name,'host_ms':elapsed})
                report['passed']=True
            finally:
                (args.output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
        else:
            if not args.package or not args.input or not args.output:p.error('infer requires --package --input --output')
            npu.load_model(Package.load(args.package));args.output.write_bytes(npu.infer(args.input.read_bytes()))
    finally:closer()
if __name__=='__main__':main()
