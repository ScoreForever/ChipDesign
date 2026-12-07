"""Cycle-stepped ABI 5 timing model, with an explicit Iteration 0 baseline."""
import hashlib
import struct

VERSION = 'iteration-0-service-bound'


def simulate_baseline(package, *, memory='fpga_mem', tile=16):
    """Estimate issue/post service cycles from a valid ABI 5 Package.

No arbitration, preparation, pipeline latency or cache state is modeled yet.
Supports fixed-control-flow INT4 descriptors only. The memory argument records
the intended target; Iteration 0 does not yet distinguish its timing.
"""
    m = package.manifest
    if memory not in ('fpga_mem', 'ra1shd', 'behavioral') or tile != 16:
        raise ValueError('unsupported target')
    if m['abi'] != 0x50000 or m['rows'] != 8 or m['cols'] != 8:
        raise ValueError('unsupported ABI or array')
    if len(package.image) != m['model_bytes'] or not 1 <= m['op_count'] <= 128:
        raise ValueError('invalid package length/count')
    if m['op_count']*64 > len(package.image):
        raise ValueError('truncated descriptor table')
    operators = []
    for pc in range(m['op_count']):
        d = struct.unpack_from('<16I', package.image, pc*64)
        op = d[0] & 255
        if op not in range(1, 8) or (d[0] >> 20) & 3:
            raise ValueError('unsupported opcode or weight format')
        if d[15] != 0x49340f88:
            raise ValueError('invalid descriptor format')
        ih, iw = d[3] & 65535, d[3] >> 16
        ic, oc = d[4] & 65535, d[4] >> 16
        oh, ow = d[10] & 65535, d[10] >> 16
        if min(ih, iw, ic, oc, oh, ow) < 1:
            raise ValueError('invalid geometry')
        kh, kw = d[5] & 255, (d[5] >> 8) & 255
        positions = oh*ow
        mac = op in (1, 2)
        depthwise = bool(d[0] & (1 << 13))
        pooled = mac and bool(d[0] & (1 << 10))
        if pooled:
            positions *= 2 if d[0] & (1 << 14) else 4
        if mac:
            if op == 2:
                groups = (ih*iw*ic+7)//8
            elif depthwise:
                groups = kh*kw
            elif ic == 1 and kh > 1 and kw <= 8:
                groups = kh
            else:
                groups = (kh*kw*ic+7)//8
            issues = positions*groups*((oc+7)//8)
        else:
            issues = 0
        # Hardware drains one i32 lane or two packed lanes per post_fire.
        # The last pair never crosses a position/channel tile boundary.
        post_fires = oh*ow*(oc if d[0] & (1 << 12) else (oc+1)//2)
        cycles = max(issues, post_fires)
        operators.append(dict(pc=pc, descriptor=d[0], cycles=cycles,
                              mac_issues=issues, post_lanes=post_fires))
    counters = [None]*24
    counters[0] = sum(o['cycles'] for o in operators)
    counters[12] = sum(o['mac_issues'] for o in operators)
    counters[20] = sum(o['post_lanes'] for o in operators)
    return dict(schema=1, version=VERSION, fidelity='uncalibrated-service-estimate',
                memory=memory, tile=tile,
                image_hash=hashlib.sha256(package.image).hexdigest(),
                cycles=counters[0], performance=counters, operators=operators,
                omissions=['setup', 'gather', 'memory-arbitration', 'weight-prefetch',
                           'pipeline-latency', 'slots', 'backpressure', 'cold-warm-state'])


def simulate(package, *, memory='fpga_mem', tile=16, trace=False, max_cycles=10000000):
    """Run from a resident-image, empty-cache state. Host prehistory is not modeled."""
    if tile!=16:raise ValueError('only TILE=16 is currently modeled')
    from .core import simulate_normalized
    return simulate_normalized(package,memory=memory,trace=trace,max_cycles=max_cycles)
