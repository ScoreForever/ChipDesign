"""Map only frozen activation lookup functions to generic 6-LUTs, without HDL."""
import argparse
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile

from benchmark_activation_codecs import ROOT, CALIBRATION, calibrate, collect


def decoder(table):
    # 4-bit tree node, 1-bit input. Output is leaf flag and symbol/next node.
    states = {(0,0): 0}
    transitions = [0]*32
    for symbol, (code, length) in enumerate(table):
        node = 0
        for depth in range(length):
            addr = 2*node + ((code >> depth)&1)
            prefix = (code & ((1 << (depth+1))-1), depth+1)
            if depth+1 == length:
                transitions[addr] = 16 | symbol
            else:
                node = states.setdefault(prefix, len(states))
                transitions[addr] = node
    if len(states) != 15:
        raise ValueError('incomplete tree')
    for symbol, (code, length) in enumerate(table):
        val = 0
        for bit in range(length):
            val = transitions[2*val + ((code >> bit)&1)]
        if val != symbol+16:
            raise ValueError('tree decode mismatch')
    return transitions


def lookup(values, width):
    inputs = (len(values)-1).bit_length()
    if len(values) != 1 << inputs or max(values) >= 1 << width:
        raise ValueError('table geometry')
    pins = ' '.join(f'x{i}' for i in range(inputs))
    lines = ['.model lookup', '.inputs '+pins, '.outputs '+' '.join(f'y{i}' for i in range(width))]
    for bit in range(width):
        lines.append(f'.names {pins} y{bit}')
        lines.extend(f'{i:0{inputs}b} 1' for i,v in enumerate(values) if v & (1 << bit))
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, 'table.blif').write_text('\n'.join(lines+['.end','']))
        proc = subprocess.run(['yosys-abc','-c','read_blif table.blif; strash; dc2; if -K 6; print_stats'],
                              check=True, cwd=tmp, capture_output=True, text=True)
    log = re.sub(r'\x1b\[[0-9;]*m','',proc.stdout)
    return dict(depth=len(values), width=width, bits=width*len(values),
                lut6=int(re.search(r'nd\s*=\s*(\d+)',log)[1]),
                levels=int(re.search(r'lev\s*=\s*(\d+)',log)[1]))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dir', type=Path, default=ROOT/'build/activation_eval')
    p.add_argument('--out', type=Path, required=True)
    a = p.parse_args()
    capture, groups = collect(a.dir)
    result = {}
    for (_,role,channels,signed), samples in groups.items():
        if role not in ('in','out'):
            continue
        cfg = calibrate(samples[:CALIBRATION], channels, signed)
        result[role] = {'channel_rice':lookup(cfg['ks'],2), 'group_selector':lookup(cfg['mapping'],2)}
        for codec, tables in [('huffman',cfg['shared']), ('group_huffman',cfg['groups']), ('channel_huffman',cfg['tables'])]:
            if role == 'in':
                lut = lookup([v for table in tables for v in decoder(table)],5)
            else:
                longest = max(length for table in tables for _,length in table)
                lut = lookup([v | (length << longest) for table in tables for v,length in table],
                             longest + math.ceil(math.log2(longest+1)))
            result[role][codec] = lut
    # Budget a length pass for the output and serialized service at both ends.
    # The input Huffman table takes one cycle per bit. The encoder looks up one
    # codeword per symbol. End padding and headers are included in the bit bound.
    data = json.loads((a.dir/'codecs.json').read_text())
    rates = {}
    boundary = {t['role']:t for t in data['tensors'] if t['role'] in ('in','out')}
    for codec in ('huffman','group_huffman','channel_huffman','channel_rice'):
        rows = []
        for i in range(CALIBRATION,len(capture['frames'])):
            x,y = (boundary[k]['rows'][i] for k in ('in','out'))
            ib,ob = x['codecs'][codec]['wire'], y['codecs'][codec]['wire']
            saved = (x['raw_aligned']+y['raw_aligned']-ib-ob)*0.008
            # One packed input word can stall the nibble decoder. Reserve one
            # SRAM transfer per word per pass and one output length pre-scan.
            cycles = (8*ib if 'huffman' in codec else x['n']) + 2*y['n']
            cycles += (x['raw_aligned']+2*y['raw_aligned'])//4
            base = capture['frames'][i]['timing']['ms']
            rows.append(dict(frame=i,in_bytes=ib,out_bytes=ob,cycles=cycles,
                             estimate_ms=round(base-saved+0.678+cycles/50000,6)))
        rates[codec] = rows
    result['timing']=rates
    a.out.write_text(json.dumps(result,indent=2)+'\n')


if __name__ == '__main__':
    main()
