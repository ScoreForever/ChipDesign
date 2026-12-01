`timescale 1ns/1ps
// Core timing oracle with an explicitly normalized resident-memory initial state.
// Controller validation/upload timings are intentionally outside this fixture.
module tb_rtl2sim_core;
 reg clk=0;always #5 clk=~clk;
 reg reset_n=0,go=0;
 wire core_rst=!reset_n;
 wire cr,rv,irq;wire [4:0] err;wire [31:0] rd;
 reg [31:0] cfg[0:6];
`ifdef NPU_USE_RA1SHD_ACTIVATION
 reg [31:0] resident[0:4095];
`endif
 npu_control_subsystem dut(.clk_i(clk),.rst_ni(reset_n),.cmd_valid_i(1'b0),.cmd_ready_o(cr),
  .cmd_op_i(8'b0),.cmd_addr_i(32'b0),.cmd_data_i(32'b0),.rsp_valid_o(rv),.rsp_ready_i(1'b1),
  .rsp_error_o(err),.rsp_data_o(rd),.irq_o(irq));
 string mem_path,cfg_path;integer i;
 initial begin
  if(!$value$plusargs("MEM=%s",mem_path)||!$value$plusargs("CFG=%s",cfg_path))$fatal(1,"missing input");
  $readmemh(cfg_path,cfg);
  force dut.model_bytes=cfg[0][15:0];force dut.op_count=cfg[1][7:0];
  force dut.input_base=cfg[2][15:0];force dut.input_bytes=cfg[3][15:0];
  force dut.output_base=cfg[4][15:0];force dut.output_bytes=cfg[5][15:0];
  force dut.input_i32=cfg[6][0];force dut.scratch_base=16'b0;
  force dut.run=go;force dut.validate=1'b0;force dut.act_owner=1'b1;
  force dut.rst=core_rst;
  repeat(5)@(negedge clk);
`ifdef NPU_USE_RA1SHD_ACTIVATION
  $readmemh(mem_path,resident);
  for(i=0;i<2048;i=i+1)begin
   dut.i_activation.i_store.g_bank[0].i_sram.mem[i]=resident[i];
   dut.i_activation.i_store.g_bank[1].i_sram.mem[i]=resident[i+2048];
  end
`else
  $readmemh(mem_path,dut.i_activation.i_store.mem);
`endif
  reset_n=1;repeat(5)@(negedge clk);go=1;@(negedge clk);go=0;
  wait(dut.done);repeat(3)@(negedge clk);
  if(dut.error!=0)$fatal(1,"core error %0d at PC %0d",dut.error,dut.error_op);
  for(i=0;i<24;i=i+1)$display("PERF %0d %0d",i,dut.perf_counters[i*32+:32]);
`ifdef NPU_RTL2SIM_SLOT_DEBUG
  $display("FEATURE slot_reuse %0d",dut.i_npu.rtl2sim_slot_reuse);
`endif
`ifdef NPU_RTL2SIM_CACHE_DEBUG
  $display("FEATURE cache_hits %0d",dut.i_activation.i_store.rtl2sim_cache_hits);
  $display("FEATURE cache_misses %0d",dut.i_activation.i_store.rtl2sim_cache_misses);
`endif
`ifdef NPU_RTL2SIM_BASE_DEBUG
  $display("FEATURE base_updates %0d",dut.i_activation.rtl2sim_base_updates);
`endif
  $display("PASS core %0d",dut.cycles);$finish;
 end
 initial begin repeat(10000000)@(posedge clk);$fatal(1,"timeout");end
 always @(posedge clk)if(!dut.rst && dut.i_npu.state!=0 && !dut.i_npu.checking)
  $display("EVENT %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",
   dut.cycles,dut.i_npu.pc,dut.i_npu.state,dut.mv,dut.mv?dut.ma:16'b0,dut.mr,dut.mrv,
   dut.av,dut.av?dut.aa:16'b0,dut.av&&dut.arr,dut.arv,
   dut.aw,dut.aw?dut.wa:16'b0,dut.aw?dut.wm:8'b0,dut.aw&&dut.act_write_ready,
   dut.i_npu.issue_fire,dut.i_npu.post_fire,dut.i_npu.slot_busy,dut.i_npu.slot_ready,
   dut.i_npu.gather_state,dut.i_npu.lstate,dut.i_npu.kernel_prepare,dut.act_idle);
endmodule
