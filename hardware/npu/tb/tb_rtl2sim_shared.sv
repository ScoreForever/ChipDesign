`timescale 1ns/1ps
module tb_rtl2sim_shared;
 reg clk=0;always #5 clk=~clk;
 reg rst=1,mr=0,mw=0,rv=0,rsp_ready=1,wv=0,flush=0;
 reg [15:0] mb=1024,mra=0,mwa=0,ra=0,wa=0;reg [7:0] wm=0;
 wire mrr,mrsp,mwr,rr,rsp,wr,idle;wire [31:0] md,rd;
 npu_shared_store dut(.clk(clk),.rst(rst),.model_bytes(mb),
  .model_write(mw),.model_write_ready(mwr),.model_write_addr(mwa),.model_write_data(32'b0),
  .model_read(mr),.model_read_ready(mrr),.model_read_addr(mra),.model_rsp_valid(mrsp),.model_rsp_data(md),
  .read_valid(rv),.read_ready(rr),.read_addr(ra),.rsp_valid(rsp),.rsp_ready(rsp_ready),.rsp_data(rd),
  .write_valid(wv),.write_ready(wr),.write_addr(wa),.write_data(32'b0),.write_mask(wm),.flush(flush),.idle(idle));
 string path;integer fd,n,t=0;
 initial begin
  if(!$value$plusargs("STIM=%s",path))$fatal(1,"missing stimulus");
  fd=$fopen(path,"r");if(!fd)$fatal(1,"open stimulus");
  repeat(2)@(negedge clk);
  while(!$feof(fd))begin
   n=$fscanf(fd,"%d %d %d %d %d %d %d %d %d %d %d %d %d\n",rst,mb,mr,mra,mw,mwa,rv,ra,rsp_ready,wv,wa,wm,flush);
   if(n!=13)$fatal(1,"invalid stimulus row");
   @(posedge clk);
   $display("EVENT %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",
    t,mrr,mrsp,mwr,rr,rsp,wr,idle,dut.model_dirty,dut.base_ready,
    dut.i_store.state,dut.i_store.count,dut.i_store.sram_en,dut.i_store.sram_we,dut.i_store.sram_addr,dut.i_store.side_fire);
   t=t+1;@(negedge clk);
  end
  $display("PASS shared timing %0d",t);$finish;
 end
endmodule
