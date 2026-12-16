`timescale 1ns/1ps
module npu_control_subsystem #(
 parameter ACT_BYTES=16384,MODEL_BYTES=8192,COLS=8,MAX_OPS=128,MAX_K=1024,DEFAULT_TIMEOUT=10000000
)(
 input wire clk_i,rst_ni,cmd_valid_i,output wire cmd_ready_o,
 input wire [7:0] cmd_op_i,input wire [31:0] cmd_addr_i,cmd_data_i,
 output wire rsp_valid_o,input wire rsp_ready_i,output wire [4:0] rsp_error_o,
 output wire [31:0] rsp_data_o,output wire irq_o
);
 wire core_reset,validate,run,ready,busy,vdone,vok,done,running,act_owner;
 // Only synchronously changing registers may drive inferred RAM controls.
 reg rst;
 always @(posedge clk_i) rst<=!rst_ni || core_reset;
 wire [4:0] error; wire [7:0] error_op,op_count;wire input_i32;wire [15:0] scratch_base;
 wire [15:0] model_bytes,model_footprint,input_base,input_bytes,output_base,output_bytes,input_ring;
 wire [31:0] cycles,issues,model_reads,act_reads,act_writes,exit_status,exit_margin;
 wire [24*32-1:0] perf_counters;
 wire trace_clear,trace_active,trace_read,trace_valid;
 wire [127:0] trace_sample;wire [3:0] trace_events;
 wire [31:0] trace_descriptor,trace_control,trace_offset,trace_data;
 wire [4:0] trace_error;wire [15:0] trace_addr;
 npu_trace_capture #(.MAX_OPS(MAX_OPS)) i_trace(.clk(clk_i),.clear(trace_clear),.active(trace_active),
  .sample(trace_sample),.events(trace_events),.descriptor(trace_descriptor),
  .control(trace_control),.offset(trace_offset),.read_request(trace_read),.read_addr(trace_addr),
  .read_valid(trace_valid),.read_data(trace_data),.read_error(trace_error));
 wire mw,mready,mv,mr,mrv; wire [15:0] mwa,ma; wire [31:0] mwd,md;
 wire host_aw,host_ar,host_arr,host_rsp_ready,host_flush;
 wire [15:0] host_wa,host_ra; wire [31:0] host_wd; wire [3:0] host_wm;
 wire av,arv,arr,aw; wire [15:0] aa,wa; wire [31:0] wd,act_data; wire [7:0] wm;
 wire act_write_ready,act_idle,core_flush;
 wire ctrl_cmd_valid,ctrl_cmd_ready,ctrl_rsp_valid,ctrl_rsp_ready;
 wire [7:0] ctrl_cmd_op;
 wire [4:0] ctrl_rsp_error;
 wire [31:0] ctrl_cmd_addr,ctrl_cmd_data,ctrl_rsp_data;
 `ifdef CHIPDESIGN_FPGA_MEM
 wire library_sealed,library_selected;
 wire [27:0] library_tag;
 wire [4:0] library_slots;
 wire [3:0] library_slot;
 `endif
 npu_cmd_sequencer i_sequencer (
 `ifdef CHIPDESIGN_FPGA_MEM
  .library_sealed_i(library_sealed),.library_tag_i(library_tag),.library_slots_i(library_slots),
  .library_selected_i(library_selected),.library_slot_i(library_slot),
 `endif
  .clk_i(clk_i),.rst_ni(rst_ni),
  .host_cmd_valid_i(cmd_valid_i),.host_cmd_ready_o(cmd_ready_o),
  .host_cmd_op_i(cmd_op_i),.host_cmd_addr_i(cmd_addr_i),.host_cmd_data_i(cmd_data_i),
  .host_rsp_valid_o(rsp_valid_o),.host_rsp_ready_i(rsp_ready_i),
  .host_rsp_error_o(rsp_error_o),.host_rsp_data_o(rsp_data_o),
  .ctrl_cmd_valid_o(ctrl_cmd_valid),.ctrl_cmd_ready_i(ctrl_cmd_ready),
  .ctrl_cmd_op_o(ctrl_cmd_op),.ctrl_cmd_addr_o(ctrl_cmd_addr),.ctrl_cmd_data_o(ctrl_cmd_data),
  .ctrl_rsp_valid_i(ctrl_rsp_valid),.ctrl_rsp_ready_o(ctrl_rsp_ready),
  .ctrl_rsp_error_i(ctrl_rsp_error),.ctrl_rsp_data_i(ctrl_rsp_data),.ctrl_running_i(running));
 `ifdef CHIPDESIGN_FPGA_MEM
 wire lib_valid,lib_ready,lib_rsp_valid,lib_rsp_ready;
 wire [7:0] lib_op;
 wire [31:0] lib_addr,lib_data,lib_rsp_data;
 wire [4:0] lib_error;
 wire codec_valid,codec_ready,codec_rsp_valid,codec_rsp_ready;
 wire [7:0] codec_op;
 wire [31:0] codec_addr,codec_data,codec_rsp_data;
 wire [4:0] codec_error;
 npu_activation_codec #(.ENABLE_PACK(1'b1)) i_codec(
  .clk_i(clk_i),.rst_ni(rst_ni),
  .cmd_valid_i(ctrl_cmd_valid),.cmd_ready_o(ctrl_cmd_ready),.cmd_op_i(ctrl_cmd_op),
  .cmd_addr_i(ctrl_cmd_addr),.cmd_data_i(ctrl_cmd_data),
  .rsp_valid_o(ctrl_rsp_valid),.rsp_ready_i(ctrl_rsp_ready),.rsp_error_o(ctrl_rsp_error),.rsp_data_o(ctrl_rsp_data),
  .ctrl_valid_o(codec_valid),.ctrl_ready_i(codec_ready),.ctrl_op_o(codec_op),.ctrl_addr_o(codec_addr),.ctrl_data_o(codec_data),
  .ctrl_valid_i(codec_rsp_valid),.ctrl_ready_o(codec_rsp_ready),.ctrl_error_i(codec_error),.ctrl_data_i(codec_rsp_data));
 npu_model_library i_library(
  .sealed_o(library_sealed),.tag_o(library_tag),.slots_o(library_slots),
  .selected_o(library_selected),.slot_o(library_slot),
  .clk_i(clk_i),.rst_ni(rst_ni),
  .cmd_valid_i(codec_valid),.cmd_ready_o(codec_ready),.cmd_op_i(codec_op),
  .cmd_addr_i(codec_addr),.cmd_data_i(codec_data),
  .rsp_valid_o(codec_rsp_valid),.rsp_ready_i(codec_rsp_ready),.rsp_error_o(codec_error),.rsp_data_o(codec_rsp_data),
  .ctrl_valid_o(lib_valid),.ctrl_ready_i(lib_ready),.ctrl_op_o(lib_op),.ctrl_addr_o(lib_addr),.ctrl_data_o(lib_data),
  .ctrl_valid_i(lib_rsp_valid),.ctrl_ready_o(lib_rsp_ready),.ctrl_error_i(lib_error),.ctrl_data_i(lib_rsp_data));
 `elsif NPU_ENABLE_ACT_DECODE
 wire codec_valid,codec_ready,codec_rsp_valid,codec_rsp_ready;
 wire [7:0] codec_op;
 wire [31:0] codec_addr,codec_data,codec_rsp_data;
 wire [4:0] codec_error;
 npu_activation_codec #(.ENABLE_PACK(1'b0)) i_codec(
  .clk_i(clk_i),.rst_ni(rst_ni),
  .cmd_valid_i(ctrl_cmd_valid),.cmd_ready_o(ctrl_cmd_ready),.cmd_op_i(ctrl_cmd_op),
  .cmd_addr_i(ctrl_cmd_addr),.cmd_data_i(ctrl_cmd_data),
  .rsp_valid_o(ctrl_rsp_valid),.rsp_ready_i(ctrl_rsp_ready),.rsp_error_o(ctrl_rsp_error),.rsp_data_o(ctrl_rsp_data),
  .ctrl_valid_o(codec_valid),.ctrl_ready_i(codec_ready),.ctrl_op_o(codec_op),.ctrl_addr_o(codec_addr),.ctrl_data_o(codec_data),
  .ctrl_valid_i(codec_rsp_valid),.ctrl_ready_o(codec_rsp_ready),.ctrl_error_i(codec_error),.ctrl_data_i(codec_rsp_data));
 `endif
 npu_command_controller #(.ACT_BYTES(ACT_BYTES),.MODEL_BYTES(MODEL_BYTES),.COLS(COLS),
  .MAX_OPS(MAX_OPS),.MAX_K(MAX_K),.DEFAULT_TIMEOUT(DEFAULT_TIMEOUT)) i_controller (
  .clk_i(clk_i),.rst_ni(rst_ni),
 `ifdef CHIPDESIGN_FPGA_MEM
  .cmd_valid_i(lib_valid),.cmd_ready_o(lib_ready),.cmd_op_i(lib_op),.cmd_addr_i(lib_addr),.cmd_data_i(lib_data),
  .rsp_valid_o(lib_rsp_valid),.rsp_ready_i(lib_rsp_ready),.rsp_error_o(lib_error),.rsp_data_o(lib_rsp_data),
 `elsif NPU_ENABLE_ACT_DECODE
  .cmd_valid_i(codec_valid),.cmd_ready_o(codec_ready),.cmd_op_i(codec_op),.cmd_addr_i(codec_addr),.cmd_data_i(codec_data),
  .rsp_valid_o(codec_rsp_valid),.rsp_ready_i(codec_rsp_ready),.rsp_error_o(codec_error),.rsp_data_o(codec_rsp_data),
 `else
  .cmd_valid_i(ctrl_cmd_valid),.cmd_ready_o(ctrl_cmd_ready),
  .cmd_op_i(ctrl_cmd_op),.cmd_addr_i(ctrl_cmd_addr),.cmd_data_i(ctrl_cmd_data),
  .rsp_valid_o(ctrl_rsp_valid),.rsp_ready_i(ctrl_rsp_ready),.rsp_error_o(ctrl_rsp_error),.rsp_data_o(ctrl_rsp_data),
 `endif
  .irq_o(irq_o),.running_o(running),.act_owner_o(act_owner),.core_reset_o(core_reset),.validate_o(validate),.run_o(run),
  .core_ready_i(ready),.core_busy_i(busy),.validation_done_i(vdone),.validation_ok_i(vok),.done_i(done),
  .core_error_i(error),.core_error_op_i(error_op),.cycles_i(cycles),.issues_i(issues),
  .model_reads_i(model_reads),.act_reads_i(act_reads),.act_writes_i(act_writes),
  .exit_status_i(exit_status),.exit_margin_i(exit_margin),
  .perf_counters_i(perf_counters),
  .trace_control_o(trace_control),.trace_offset_o(trace_offset),
  .trace_read_o(trace_read),.trace_addr_o(trace_addr),.trace_valid_i(trace_valid),.trace_data_i(trace_data),.trace_error_i(trace_error),
  .model_footprint_o(model_footprint),.model_bytes_o(model_bytes),.input_base_o(input_base),.input_bytes_o(input_bytes),
  .output_base_o(output_base),.output_bytes_o(output_bytes),.op_count_o(op_count),.input_i32_o(input_i32),.scratch_base_o(scratch_base),.input_ring_o(input_ring),
  .model_we_o(mw),.model_addr_o(mwa),.model_data_o(mwd),.model_ready_i(mready),
  .act_we_o(host_aw),.act_addr_o(host_wa),.act_data_o(host_wd),.act_mask_o(host_wm),
  .act_write_ready_i(act_write_ready && !act_owner),.act_idle_i(act_idle),.act_flush_o(host_flush),
  .read_valid_o(host_ar),.read_ready_i(host_arr),.read_addr_o(host_ra),
  .read_rsp_valid_i(arv && !act_owner),.read_rsp_ready_o(host_rsp_ready),.read_data_i(act_data));
 assign host_arr=arr && !act_owner;
 wire [15:0] ring_lo=input_base<<1,ring_len=input_bytes<<1,ring_hi=ring_lo+ring_len,ring_off=input_ring<<1;
 wire ring_hit=running && ring_off!=16'd0 && aa>=ring_lo && aa<ring_hi;
 wire [16:0] ring_sum={1'b0,aa}+{1'b0,ring_off};
 wire [15:0] aa_ring=ring_hit ? ((ring_sum>={1'b0,ring_hi}) ? (ring_sum[15:0]-ring_len) : ring_sum[15:0]) : aa;
 npu_shared_store #(.BYTES(ACT_BYTES)) i_activation (
  .clk(clk_i),.rst(rst),
  .model_bytes(model_footprint),.model_write(mw),.model_write_ready(mready),.model_write_addr(mwa),.model_write_data(mwd),
  .model_read(mv),.model_read_ready(mr),.model_read_addr(ma),.model_rsp_valid(mrv),.model_rsp_data(md),.read_valid(act_owner ? av : host_ar),.read_ready(arr),.read_addr(act_owner ? aa_ring : (host_ra<<1)),
  .rsp_valid(arv),.rsp_ready(act_owner ? 1'b1 : host_rsp_ready),.rsp_data(act_data),
  .write_valid(act_owner ? aw : host_aw),.write_addr(act_owner ? wa : (host_wa<<1)),
  .write_data(act_owner ? wd : host_wd),.write_mask(act_owner ? wm : {{2{host_wm[3]}},{2{host_wm[2]}},{2{host_wm[1]}},{2{host_wm[0]}}}),
  .write_ready(act_write_ready),.flush(act_owner ? core_flush : host_flush),.idle(act_idle));
 npu_program_core #(.ACT_BYTES(ACT_BYTES),.MODEL_BYTES(MODEL_BYTES),.COLS(COLS),.MAX_OPS(MAX_OPS),.MAX_K(MAX_K),.SHARED_MODEL(1)) i_npu (
  .clk(clk_i),.rst(rst),.validate(validate),.run(run),.ready(ready),.busy(busy),
  .model_footprint(model_footprint),.model_bytes(model_bytes),.input_base(input_base),.input_bytes(input_bytes),
  .output_base(output_base),.output_bytes(output_bytes),.op_count(op_count),.input_i32(input_i32),.scratch_base(scratch_base),
  .validation_done(vdone),.validation_ok(vok),.done(done),.error(error),.error_op(error_op),
  .cycles(cycles),.issues(issues),.model_reads(model_reads),.act_reads(act_reads),.act_writes(act_writes),
  .exit_status(exit_status),.exit_margin(exit_margin),
  .perf_counters(perf_counters),
  .trace_clear(trace_clear),.trace_active(trace_active),.trace_sample(trace_sample),
  .trace_events(trace_events),.trace_descriptor(trace_descriptor),
  .m_valid(mv),.m_ready(mr),.m_addr(ma),.m_rsp_valid(mrv),.m_rsp_ready(),.m_data(md),
  .a_valid(av),.a_ready(arr && act_owner),.a_addr(aa),.a_rsp_valid(arv && act_owner),.a_rsp_ready(),.a_data(act_data),
  .w_valid(aw),.w_ready(act_write_ready && act_owner),.w_addr(wa),.w_data(wd),.w_mask(wm),
  .memory_flush(core_flush),.memory_idle(act_idle));
endmodule
