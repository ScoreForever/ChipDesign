`timescale 1ns/1ps
// Pin-level co-simulation of the host JTAG protocol against my_soc_top.
// A Python host (software/host/mpsse_sim.py RtlFtdi) writes one character per TCK to
// +IN (a FIFO): '0'..'3' = {tms,tdi}; 'F' = USB round trip: idle +GAP_NS (system clock
// keeps running, as during a real USB turnaround) and return the sampled TDO of every
// TCK since the last 'F' as one line on +OUT; 'Q' = finish.
module tb_npu_pin_cosim;
 real sys_half=8.75, tck_ns=100.0, gap_ns=650000.0;
 reg clk=0, rst_n=0; always #(sys_half) clk=~clk;
 reg tck=1, tms=1, tdi=0; wire tdo, irq;
 my_soc_top dut(.clk_i(clk),.rst_ni(rst_n),.tck_i(tck),.tms_i(tms),.td_i(tdi),.td_o(tdo),.irq_o(irq));
 integer in_fd, out_fd, c, n=0, ticks=0, flushes=0;
 string in_path, out_path;
 reg [0:0] buf_bits [0:4194303];
 integer k;
 initial begin
  if(!$value$plusargs("IN=%s",in_path) || !$value$plusargs("OUT=%s",out_path)) $fatal(1,"IN/OUT required");
  if($value$plusargs("TCK_NS=%f",tck_ns)); if($value$plusargs("GAP_NS=%f",gap_ns));
  if($value$plusargs("SYS_HALF_NS=%f",sys_half));
  rst_n=1; #20 rst_n=0; #200 rst_n=1; #200;
  in_fd=$fopen(in_path,"r"); out_fd=$fopen(out_path,"w");
  if(!in_fd || !out_fd) $fatal(1,"cannot open FIFOs");
  forever begin
   c=$fgetc(in_fd);
   if(c<0) $fatal(1,"host closed the pipe");
   if(c>="0" && c<="3") begin
    tms=(c-"0")>>1; tdi=(c-"0")&1;
    #(tck_ns*3/16); tck=0; #(tck_ns*9/16); buf_bits[n]=tdo; tck=1; #(tck_ns*4/16);
    n=n+1; ticks=ticks+1;
   end else if(c=="F") begin
    #(gap_ns);
    for(k=0;k<n;k=k+1) $fwrite(out_fd,"%0d",buf_bits[k]);
    $fwrite(out_fd,"\n"); $fflush(out_fd); n=0; flushes=flushes+1;
   end else if(c=="Q") begin
    $display("COSIM done ticks=%0d round_trips=%0d time_ns=%0t",ticks,flushes,$time);
    $finish;
   end
  end
 end
endmodule
