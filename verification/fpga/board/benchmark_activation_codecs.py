"""Offline lossless link study. No changes to the hardware protocol.

The first four examples per tensor calibrate static tables. Results use only
later examples. Each candidate carries a 4-byte mode/length header, pads to
32 bits and can fall back to the packed original. All codecs are decoded
before fallback so even expanding cases must be exact.
"""
from collections import Counter
import argparse
import hashlib
import heapq
import json
import math
from pathlib import Path
import struct
import sys
import zlib

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/'software/host'))
import rice_codec
from npu_program import encode_tensor

CODECS = ('weight_rice', 'zero_rle', 'bitmap', 'width64', 'typed_rice',
          'delta_rice', 'channel_rice', 'huffman', 'group_huffman', 'channel_huffman', 'zlib')
CALIBRATION = 4


class Bits:
    """Small LSB-first reference writer / reader."""
    def __init__(self, payload=b''):
        self.buf = bytearray(payload)
        self.acc = self.n = self.pos = 0

    def put(self, v, n):
        if not 0 <= v < 1 << n:
            raise ValueError('value does not fit field')
        self.acc |= v << self.n
        self.n += n
        while self.n >= 8:
            self.buf.append(self.acc & 255)
            self.n -= 8
            self.acc >>= 8

    def finish(self):
        return bytes(self.buf) + (bytes([self.acc]) if self.n else b'')

    def get(self, n):
        while self.n < n:
            self.acc |= self.buf[self.pos] << self.n
            self.pos += 1
            self.n += 8
        v = self.acc & ((1 << n) - 1)
        self.n -= n
        self.acc >>= n
        return v


def best_k(values):
    return min(range(4), key=lambda k: sum(v >> k for v in values) + k*len(values))


def huffman(values):
    # Add one count per symbol, including symbols absent from calibration.
    hist = Counter(values)
    pool = [(hist[v]+1, (v,)) for v in range(16)]
    heapq.heapify(pool)
    codes = [0]*16
    lengths = [0]*16
    while len(pool) > 1:
        a, left = heapq.heappop(pool)
        b, right = heapq.heappop(pool)
        for v in left+right:
            codes[v] = (codes[v] << 1) | int(v in right)
            lengths[v] += 1
        heapq.heappush(pool, (a+b, left+right))
    return list(zip(codes, lengths))


def group_tables(values, channels):
    """Merge the channel pair with the smallest extra calibration bits until four remain."""
    def cost(hist):
        return sum(hist[v]*length for v,(_,length) in enumerate(huffman(hist)))

    groups = [([c],Counter(values[c::channels])) for c in range(channels)]
    while len(groups)>4:
        costs = [cost(h) for _,h in groups]
        _,i,j = min((cost(groups[i][1]+groups[j][1])-costs[i]-costs[j],i,j)
                    for i in range(len(groups)) for j in range(i+1,len(groups)))
        ids,hist = groups.pop(j)
        groups[i][0].extend(ids)
        groups[i][1].update(hist)
    mapping = [0]*channels
    for index,(ids,_) in enumerate(groups):
        for c in ids:
            mapping[c] = index
    return mapping, [huffman(h) for _,h in groups]


def codebooks(cfg, codec):
    if codec == 'huffman':
        return cfg['shared']
    if codec == 'group_huffman':
        return [cfg['groups'][g] for g in cfg['mapping']]
    return cfg['tables']


def calibrate(payloads, channels, signed):
    values = rice_codec.nibbles(b''.join(payloads))
    u = [rice_codec.zigzag(v) for v in values] if signed else values
    mapping, groups = group_tables(values, channels)
    return dict(mapping=mapping, groups=groups, ks=[best_k(u[c::channels]) for c in range(channels)],
                shared=[huffman(values)],
                tables=[huffman(values[c::channels]) for c in range(channels)])


def write_rice(w, value, k):
    q = value >> k
    w.put((1 << q)-1, q+1)
    w.put(value & ((1 << k)-1), k)


def read_rice(r, k):
    q = 0
    while r.get(1):
        q += 1
        if q > 15:
            raise ValueError('overlong quotient')
    return (q << k) | r.get(k)


def encode(codec, raw, signed, cfg):
    if codec == 'zlib':
        return zlib.compress(raw, 6)
    if codec == 'weight_rice':
        words, _ = rice_codec.encode_image(raw + bytes(-len(raw)%4), 0)
        return struct.pack(f'<{len(words)}I', *words)
    x = rice_codec.nibbles(raw)
    channels = len(cfg['ks'])
    w = Bits()
    if codec == 'zero_rle':
        i = 0
        while i < len(x):
            w.put(x[i], 4)
            run = 1
            if not x[i]:
                while run < 16 and i+run < len(x) and not x[i+run]:
                    run += 1
                w.put(run-1, 4)
            i += run
    elif codec == 'bitmap':
        for i in range(0, len(x), 32):
            block = x[i:i+32]
            w.put(sum((v != 0) << j for j,v in enumerate(block)), len(block))
            for v in block:
                if v:
                    w.put(v, 4)
    elif codec == 'width64':
        for i in range(0, len(x), 64):
            block = x[i:i+64]
            base = min(block)
            width = (max(block)-base).bit_length()
            w.put(base, 4)
            w.put(width, 3)
            for v in block:
                w.put(v-base, width)
    elif codec in ('typed_rice','delta_rice','channel_rice'):
        if codec == 'delta_rice':
            u = [rice_codec.zigzag(v-(x[i-channels] if i >= channels else 0)) for i,v in enumerate(x)]
        else:
            u = [rice_codec.zigzag(v) for v in x] if signed else x
        ks = cfg['ks']
        if codec != 'channel_rice':
            ks = [best_k(u)]
            w.put(ks[0], 2)
        for i,v in enumerate(u):
            write_rice(w, v, ks[i % len(ks)])
    elif codec in ('huffman','group_huffman','channel_huffman'):
        tables = codebooks(cfg, codec)
        for i,v in enumerate(x):
            w.put(*tables[i % len(tables)][v])
    else:
        raise ValueError(codec)
    return w.finish()


def decode(codec, payload, size, signed, cfg):
    if codec == 'zlib':
        return zlib.decompress(payload)
    if codec == 'weight_rice':
        words = struct.unpack(f'<{len(payload)//4}I', payload)
        return rice_codec.decode_stream(words, (size+3)//4*4)[:size]
    r = Bits(payload)
    x = []
    n = 2*size
    if codec == 'zero_rle':
        while len(x) < n:
            v = r.get(4)
            x.extend([v]*(1 if v else r.get(4)+1))
    elif codec == 'bitmap':
        while len(x) < n:
            length = min(32,n-len(x))
            mask = r.get(length)
            x.extend(r.get(4) if (mask >> i)&1 else 0 for i in range(length))
    elif codec == 'width64':
        while len(x) < n:
            base, width = r.get(4), r.get(3)
            x.extend(base+r.get(width) for _ in range(min(64,n-len(x))))
    elif codec in ('typed_rice','delta_rice','channel_rice'):
        channels = len(cfg['ks'])
        ks = cfg['ks'] if codec == 'channel_rice' else [r.get(2)]
        for i in range(n):
            u = read_rice(r, ks[i % len(ks)])
            v = ((u >> 1) ^ -(u & 1)) if signed or codec == 'delta_rice' else u
            if codec == 'delta_rice' and i >= channels:
                v += x[i-channels]
            x.append(v & 15)
    elif codec in ('huffman','group_huffman','channel_huffman'):
        tables = codebooks(cfg, codec)
        lookup = [{tuple(code):v for v,code in enumerate(t)} for t in tables]
        for i in range(n):
            table = lookup[i % len(lookup)]
            code = 0
            for b in range(15):
                code |= r.get(1) << b
                if (code,b+1) in table:
                    x.append(table[code,b+1])
                    break
            else:
                raise ValueError('invalid prefix')
    else:
        raise ValueError(codec)
    if len(x) != n:
        raise ValueError('length mismatch')
    return bytes(a | (b << 4) for a,b in zip(x[::2],x[1::2]))


def trial(raw, signed, cfg):
    results = {}
    for codec in CODECS:
        compressed = encode(codec, raw, signed, cfg)
        if decode(codec, compressed, len(raw), signed, cfg) != raw:
            raise AssertionError(f'{codec} failed round trip')
        # Fixed word header: mode byte (0 = raw) and 24-bit payload byte length.
        fallback = (len(compressed)+3)//4 >= (len(raw)+3)//4
        payload = raw if fallback else compressed
        mode = 0 if fallback else CODECS.index(codec)+1
        packet = struct.pack('<I', (len(payload)<<8) | mode) + payload + bytes(-len(payload)%4)
        header, = struct.unpack_from('<I', packet)
        stream = packet[4:4+(header>>8)]
        readback = decode(CODECS[(header&255)-1], stream, len(raw), signed, cfg) if header&255 else stream
        if raw != readback:
            raise AssertionError(f'{codec} packet mismatch')
        results[codec] = dict(encoded=len(compressed), wire=len(packet), fallback=fallback)
    return results


def evaluate(name, role, channels, signed, samples):
    cfg = calibrate(samples[:CALIBRATION], channels, signed)
    rows = []
    for i,raw in enumerate(samples):
        values = rice_codec.nibbles(raw)
        hist = Counter(values)
        entropy = -sum(n/len(values)*math.log2(n/len(values)) for n in hist.values())
        rows.append(dict(frame=i, sha256=hashlib.sha256(raw).hexdigest(),
                         raw_aligned=(len(raw)+3)//4*4, zeros=hist[0], n=len(values), entropy=entropy,
                         codecs=trial(raw, signed, cfg)))
    lengths = [length for table in cfg['tables'] for _,length in table]
    return dict(name=name, role=role, channels=channels, signed=signed, ks=cfg['ks'],
                max_code_bits=max(lengths), group_ids=cfg['mapping'], rows=rows)


def collect(folder):
    capture = json.loads((folder/'capture.json').read_text())
    groups = {}
    for frame in capture['frames']:
        for s in frame['samples']:
            raw = (folder/s['path']).read_bytes()
            if hashlib.sha256(raw).hexdigest() != s['sha256'] or len(raw)*2 != math.prod(s['shape']):
                raise ValueError(s['path'])
            key = (s['name'], s['role'], s['shape'][-1], s['dtype']=='i4')
            groups.setdefault(key, []).append(raw)
    if len(groups)!=8 or any(len(v)!=10 for v in groups.values()):
        raise ValueError('expected eight tensors per S2 frame, ten frames')
    # Separate reference workload: published quantized input samples, excluding INT32 logits.
    for path in sorted((ROOT/'software/zoo/pretrained').glob('*/golden.json')):
        g = json.loads(path.read_text())
        key = (path.parent.name, 'zoo', g['input_shape'][-1], g['input_dtype']=='i4')
        groups[key] = [encode_tensor(f['input'], g['input_dtype']) for f in g['frames']]
    return capture, groups


def summarize(tensors):
    rows = [r for t in tensors for r in t['rows'][CALIBRATION:]]
    raw = sum(r['raw_aligned'] for r in rows)
    costs = {}
    for name in CODECS:
        wire = sum(r['codecs'][name]['wire'] for r in rows)
        costs[name] = dict(wire_bytes=wire, saving_pct=round(100*(1-wire/raw),3),
                           ratio=round(raw/wire,4), fallbacks=sum(r['codecs'][name]['fallback'] for r in rows))
    return dict(count=len(rows), raw_bytes=raw, zeros_pct=round(100*sum(r['zeros'] for r in rows)/sum(r['n'] for r in rows),3),
                costs=costs)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dir', type=Path, default=ROOT/'build/activation_eval')
    p.add_argument('--out', type=Path, required=True)
    a = p.parse_args()
    capture, groups = collect(a.dir)
    tensors = [evaluate(*key, samples) for key,samples in groups.items()]
    summary = {k:summarize([t for t in tensors if t['role']==k]) for k in ('in','out','resident','zoo')}
    link = [t for t in tensors if t['role'] in ('in','out')]
    summary['link'] = summarize(link)
    timings = {}
    for codec in CODECS:
        values = []
        for i in range(CALIBRATION,len(capture['frames'])):
            base = capture['frames'][i]['timing']['ms']
            delta = sum(t['rows'][i]['raw_aligned']-t['rows'][i]['codecs'][codec]['wire'] for t in link)
            # Conditional serial service model. No credit for fewer chunk handshakes.
            saved = delta * 8 / (capture['timing']['tck_hz']/1000)
            symbols = sum(t['rows'][i]['n'] for t in link)
            values.append(dict(frame=i, baseline_ms=base, link_only_ms=base-saved,
                               serialized_1cycle_ms=base-saved+0.678+symbols/50000))
        timings[codec] = values
    result = dict(calibration_count=CALIBRATION, capture=capture, summary=summary, estimates=timings, tensors=tensors)
    a.out.parent.mkdir(parents=True,exist_ok=True)
    a.out.write_text(json.dumps(result,indent=2)+'\n')
    for k in CODECS:
        print(k, *(summary[g]['costs'][k]['saving_pct'] for g in ('in','out','link','resident','zoo')))


if __name__ == '__main__':
    main()
