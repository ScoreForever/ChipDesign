`timescale 1ns/1ps
// Passive timing oracle. Data semantics are checked by existing store benches.
module tb_rtl2sim_memory;
 reg clk=0; always #5 clk=~clk;
 reg rst=1,rv=0,rsp_ready=1,wv=0,flush=0,sv=0;
 reg [15:0] ra=0,wa=0,sa=0; reg [7:0] wm=0;
 wire rr,wr,rsp,side_ready,side_rsp,idle;
 wire [31:0] data,side_data;
 npu_activation_store #(.BYTES(16384),.SIDE_PORT(1)) dut(
  .clk(clk),.rst(rst),.read_valid(rv),.read_ready(rr),.read_addr(ra),
  .rsp_valid(rsp),.rsp_ready(rsp_ready),.rsp_data(data),
  .write_valid(wv),.write_ready(wr),.write_addr(wa),.write_data(32'b0),.write_mask(wm),
  .flush(flush),.idle(idle),.side_valid(sv),.side_ready(side_ready),.side_addr(sa),
  .side_rsp_valid(side_rsp),.side_rsp_data(side_data));
 string path;integer fd,n,t=0;
 initial begin
  if(!$value$plusargs("STIM=%s",path))$fatal(1,"missing stimulus");
  fd=$fopen(path,"r");if(!fd)$fatal(1,"open stimulus");
  // Establish deterministic reset before the first recorded edge.
  repeat(2)@(negedge clk);
  while(!$feof(fd))begin
   n=$fscanf(fd,"%d %d %d %d %d %d %d %d %d %d\n",rst,rv,ra,rsp_ready,wv,wa,wm,flush,sv,sa);
   if(n!=10)$fatal(1,"invalid stimulus row");
   @(posedge clk);
   $display("EVENT %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",
    t,dut.state,dut.count,dut.head,dut.tail,rr,wr,side_ready,rsp,side_rsp,idle,
    dut.sram_en,dut.sram_we,dut.sram_addr,dut.side_fire,dut.side_wait,dut.hit0,dut.hit1);
   t=t+1;@(negedge clk);
  end
  $display("PASS memory timing %0d",t);$finish;
 end
endmodule
