#!/usr/bin/env python3
"""Compare the FPGA two-bank decoder with the portable shift register cycle by cycle."""
from pathlib import Path
import random
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'software/host'))
from rice_codec import _BitWriter, decode_stream


def vectors():
    rng = random.Random(6106)
    for trial in range(256):
        writer = _BitWriter()
        left = 256
        while left:
            count = min(left, rng.randrange(1, 49))
            mode = trial % 5 if trial < 50 else rng.randrange(5)
            writer.put((count - 1) << 4 | mode, 20)
            for _ in range(count):
                value = rng.randrange(16)
                if mode == 0:
                    writer.put(value, 4)
                else:
                    k = mode - 1
                    quotient = value >> k
                    writer.put((1 << quotient) - 1, quotient + 1)
                    writer.put(value, k)
            left -= count
        words = writer.words()
        yield words, decode_stream(words, 128)
        if trial % 4 == 0 and writer.n % 32:
            words[-1] |= 1 << 31
            yield words, None
    # Invalid header, excessive segment count, overlong unary quotient.
    for word in [5, 256 << 4, 0xfff00ff1]:
        yield [word, 0xffffffff], None


TB = r"""
module tb;
 reg clk=0, rst=1, valid=0, ready=0;
 reg [31:0] data;
 wire [36:0] a,b;
 reference_decoder ref_d(clk,rst,16'd128,valid,a[36],data,a[35],ready,a[34:3],a[2],a[1],a[0]);
 npu_rice_decoder dut(clk,rst,16'd128,valid,b[36],data,b[35],ready,b[34:3],b[2],b[1],b[0]);
 reg [31:0] src[0:255], expected[0:31];
 integer fd, n, bad, i, sent, received, cycles=0, trials=0, seed=6106, boundary=0;
 reg [31:0] cursors=0;
 task tick;
  begin
   #1; clk=1; #1; clk=0;
   if(a!==b || dut.count!==ref_d.count || (dut.banks>>dut.cursor)!==ref_d.bits)
    $fatal(1,"mismatch trial %d cycle %d",trials,cycles);
   cursors[dut.cursor]=1;
   cycles=cycles+1;
  end
 endtask
 initial begin
  fd=$fopen("vectors.txt","r");
  while($fscanf(fd,"%d %d",n,bad)==2) begin
   for(i=0;i<n;i=i+1) if($fscanf(fd,"%h",src[i])!=1) $fatal;
   if(!bad) for(i=0;i<32;i=i+1) if($fscanf(fd,"%h",expected[i])!=1) $fatal;
   rst=1; valid=0; ready=0; tick; rst=0;
   sent=0; received=0;
   for(i=0;i<2000 && !b[0] && !(b[2] && !b[1]);i=i+1) begin
    ready=($random(seed)&3)!=0;
    if(!valid && sent<n && ($random(seed)&3)!=0) begin valid=1; data=src[sent]; end
    #1;
    if(b[35] && ready) begin
     if(!bad && b[34:3]!==expected[received]) $fatal(1,"wrong image");
     received=received+1;
    end
    if(valid && b[36]) begin
     if(dut.advance[5]) boundary=boundary+1;
     sent=sent+1;
     tick; valid=0;
    end else tick;
   end
   valid=0; tick;
   if(b[0]!==bad[0] || (!bad && (!b[2] || received!=32 || sent!=n))) $fatal(1,"bad completion");
   trials=trials+1;
  end
  if(trials<256 || cursors!='1 || !boundary) $fatal(1,"missing coverage");
  $display("PASS trials=%0d cycles=%0d simultaneous_refills=%0d",trials,cycles,boundary);
 end
endmodule
"""


def main():
    source = (ROOT / 'hardware/soc/rtl/control/npu_command_controller.sv').read_text()
    start = source.index('module npu_rice_decoder(')
    decoder = source[start:source.index('endmodule', start) + len('endmodule')]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        (path / 'both.sv').write_text('`define NPU_RICE_SHIFT_REF\n'
                                      + decoder.replace('npu_rice_decoder', 'reference_decoder')
                                      + '\n`undef NPU_RICE_SHIFT_REF\n' + decoder + '\n' + TB)
        with (path / 'vectors.txt').open('w') as out:
            for words, expected in vectors():
                print(len(words), int(expected is None), file=out)
                if expected:
                    words = words + [int.from_bytes(expected[i:i+4], 'little') for i in range(0, 128, 4)]
                print(*(f'{w:08x}' for w in words), file=out)
        subprocess.run(['iverilog', '-g2012', '-s', 'tb', '-o', 'sim', 'both.sv'], cwd=tmp, check=True)
        subprocess.run(['vvp', 'sim'], cwd=tmp, check=True)


if __name__ == '__main__':
    main()
