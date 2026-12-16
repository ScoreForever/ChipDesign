`timescale 1ns/1ps
// ABI 5.0 INT4 transactional program endpoint. Opcodes 1..10:
// READ WRITE MODEL_BEGIN MODEL_COMMIT INPUT_BEGIN INPUT_COMMIT START ACK RESET CLEAR.
// Resident-activation extension (feature bit 0 at 0x80):
//  0x78 SCRATCH_BASE: byte offset of the MODEL_COMMIT provenance scratch
//       [base, base+4*(op_count+1)); set with the other model CSRs, 0 = legacy.
//  0x7c HOST_SPAN {enable[31], bytes[30:16], offset[15:0]}: the INPUT transaction
//       writes only [input_base+offset, +bytes) of the validated input span; the
//       rest of the span keeps data left by earlier jobs (SRAM is never cleared).
//       bytes=0 makes INPUT_BEGIN/INPUT_COMMIT a pure "inputs already resident"
//       marker. Writable whenever idle and not loading input; 0 = legacy.
// Rice-coded model load (feature bit 1): after MODEL_BEGIN and configuration the
// host may write the coded image stream to 0x30000+4*i (i = 0,1,...) instead of
// the plain image to 0x10000; the two windows cannot be mixed in one load.
// npu_rice_decoder expands it into the model store; MODEL_COMMIT is unchanged.
//  0x84 RICE_STATUS {error[31], finished[30], active[29], 13'd0, stream_bytes[15:0]}
//  0x88 STAGE: after the model CSRs, before image data. Write the validated
//  top image size to place a second image immediately below it, or set bit 31
//  to revalidate the top image in place. A plain load retains its legacy layout.
// Sparse delta-frame input (feature bit 2): during INPUT_BEGIN..INPUT_COMMIT the
// host may write {skip_words[15:0], run_words[15:0]} headers followed by run_words
// changed data words sequentially to 0x38000+4*i; unchanged words remain in SRAM.
// Ring input buffer (feature bit 3):
//  0x8c INPUT_RING: 4-byte aligned byte offset (< input_bytes) added modulo
//       input_bytes to NPU reads inside [input_base, input_base+input_bytes).
module npu_command_controller #(
 parameter ACT_BYTES=16384,MODEL_BYTES=8192,COLS=8,MAX_OPS=128,MAX_K=1024,DEFAULT_TIMEOUT=10000000
)(
 input wire clk_i,rst_ni,input wire cmd_valid_i,output wire cmd_ready_o,
 input wire [7:0] cmd_op_i,input wire [31:0] cmd_addr_i,cmd_data_i,
 output reg rsp_valid_o,input wire rsp_ready_i,output reg [4:0] rsp_error_o,output reg [31:0] rsp_data_o,
 output wire irq_o,running_o,act_owner_o,output reg core_reset_o,output wire validate_o,run_o,
 input wire core_ready_i,core_busy_i,validation_done_i,validation_ok_i,done_i,
 input wire [4:0] core_error_i,input wire [7:0] core_error_op_i,
 input wire [31:0] cycles_i,issues_i,model_reads_i,act_reads_i,act_writes_i,
 input wire [31:0] exit_status_i,exit_margin_i,
 input wire [24*32-1:0] perf_counters_i,
 output reg [31:0] trace_control_o,trace_offset_o,
 output wire trace_read_o,output wire [15:0] trace_addr_o,
 input wire trace_valid_i,input wire [31:0] trace_data_i,input wire [4:0] trace_error_i,
 output reg [15:0] model_bytes_o,input_base_o,input_bytes_o,output_base_o,output_bytes_o,
 output wire [15:0] model_footprint_o,
 output reg [7:0] op_count_o,
 output reg input_i32_o,
 output reg [15:0] scratch_base_o,
 output reg [15:0] input_ring_o,
 output wire model_we_o,output wire [15:0] model_addr_o,output wire [31:0] model_data_o,input wire model_ready_i,
 output wire act_we_o,output wire [15:0] act_addr_o,output wire [31:0] act_data_o,output wire [3:0] act_mask_o,
 input wire act_write_ready_i,act_idle_i,output wire act_flush_o,
 output wire read_valid_o,input wire read_ready_i,output wire [15:0] read_addr_o,
 input wire read_rsp_valid_i,output wire read_rsp_ready_o,input wire [31:0] read_data_i
);
 localparam IDLE=0,EXEC=1,VWAIT=2,RWAIT=3,TWAIT=4,IFLUSH=5;
 reg [2:0] state; reg [7:0] op; reg [31:0] addr,data;
 reg model_valid,input_valid,model_loading,input_loading,job_active,done,faulted;
 reg [4:0] error_code; reg [7:0] error_op;
 reg [31:0] timeout_limit,elapsed,command_elapsed,job_id,completed_id;
 reg [15:0] model_count,input_count; reg [6:0] config_written;
 reg [31:0] host_span;
 reg delta_active; reg [15:0] delta_stream_bytes,delta_cursor; reg [12:0] delta_run;
 reg codec_active,codec_clear; reg [15:0] codec_bytes;
 wire codec_in_ready,codec_out_valid,codec_finished,codec_busy,codec_error; wire [31:0] codec_out_data;
 // Configuration is frozen once any image data (plain or coded) has arrived.
 // Only a successfully validated image can be reused. Never cache a second
 // configuration: restore goes through the regular descriptor validator.
 reg [11:0] top_words;
 reg under_top;
 wire [15:0] top_bytes={2'b0,top_words,2'b0};
 assign model_footprint_o=model_bytes_o+(under_top ? top_bytes : 16'd0);
 wire cfg_frozen=model_count!=0 || codec_active || under_top;
 wire rice_window=addr>=32'h30000 && addr<32'h30000+2*MODEL_BYTES;
 wire delta_window=addr>=32'h38000 && addr<32'h38000+ACT_BYTES;
 wire [17:0] delta_limit={2'b0,(input_bytes_o+16'd3)&16'hfffc};
 wire [17:0] delta_next_cursor={2'b0,delta_cursor}+{data[31:16],2'b00};
 wire [17:0] delta_run_end=delta_next_cursor+{data[15:0],2'b00};
 wire delta_hdr_ok=data[15:13]==3'd0 && delta_run_end<=delta_limit;
 wire host_en=host_span[31];
 wire [15:0] host_off=host_en ? host_span[15:0] : 16'd0;
 wire [15:0] host_len=host_en ? {1'b0,host_span[30:16]} : input_bytes_o;
 wire host_span_ok=!host_en || (host_off[1:0]==0 && {1'b0,host_off}+{1'b0,host_len}<={1'b0,input_bytes_o});
 wire owned=job_active || core_busy_i || core_reset_o;
 wire locked=owned || done || faulted;
 wire config_fields_ok= model_footprint_o<=ACT_BYTES && (input_base_o+input_bytes_o<=ACT_BYTES-model_footprint_o) &&
  (output_base_o+output_bytes_o<=ACT_BYTES-model_footprint_o) && &config_written && model_bytes_o>=op_count_o*64 && model_bytes_o<=MODEL_BYTES &&
  model_bytes_o[1:0]==0 && op_count_o>0 && op_count_o<=MAX_OPS && input_bytes_o>0 && output_bytes_o>0 &&
  input_base_o[1:0]==0 && output_base_o[1:0]==0 &&
  {1'b0,input_base_o}+{1'b0,input_bytes_o}<=ACT_BYTES && {1'b0,output_base_o}+{1'b0,output_bytes_o}<=ACT_BYTES &&
  scratch_base_o[1:0]==0 && {1'b0,scratch_base_o}+{7'd0,op_count_o,2'd0}+17'd4<=17'(ACT_BYTES)-{1'b0,model_footprint_o};
 // Configuration changes in EXEC. The next command reaches EXEC only after
 // its reply and IDLE handshake, so this check is current before any access.
 // Register it to keep bounds arithmetic out of the SRAM queue controls.
 reg config_ok;
 always @(posedge clk_i)begin
  if(!rst_ni)config_ok<=0;
  else config_ok<=config_fields_ok;
 end
 wire model_write=state==EXEC && op==2 && !locked && model_loading && config_ok &&
  addr==32'h10000+model_count && model_count<model_bytes_o && !codec_active;
 wire rice_write=state==EXEC && op==2 && !locked && model_loading && config_ok &&
  addr==32'h30000+codec_bytes && (codec_active || model_count==0) && !codec_error && !codec_finished;
 // Decoded words go to the store only for the load that produced them.
 wire codec_write=codec_out_valid && codec_active && model_loading && !locked && !codec_clear;
 wire input_write=state==EXEC && op==2 && !locked && input_loading && !delta_active &&
  addr==32'h20000+input_base_o+host_off+input_count && input_count<host_len;
 wire delta_seq_ok=state==EXEC && op==2 && !locked && input_loading && input_count==0 &&
  addr==32'h38000+delta_stream_bytes;
 wire delta_data_write=delta_seq_ok && delta_active && delta_run!=0;
 wire inspect=addr>=32'h20000 && addr<32'h20000+ACT_BYTES;
 wire commit_ok=state==EXEC && op==4 && addr==0 && data==0 && !locked &&
  model_loading && config_ok && model_count==model_bytes_o && core_ready_i &&
  !(codec_active && (codec_busy || codec_error)); // must match the op 4 reply order
 wire start_ok=state==EXEC && op==7 && addr==0 && data==0 && !locked && model_valid && input_valid && core_ready_i;
 assign cmd_ready_o=state==IDLE && !rsp_valid_o && !core_reset_o;
 assign irq_o=done || faulted; assign validate_o=commit_ok; assign run_o=start_ok;
 assign running_o=job_active;
 // The core owns the activation port while running and while validation keeps
 // provenance records there; the host cannot issue commands in VWAIT.
 assign act_owner_o=job_active || state==VWAIT;
 assign model_we_o=model_write || codec_write; assign model_addr_o=model_count;
 assign model_data_o=codec_active ? codec_out_data : data;
 npu_rice_decoder i_rice(.clk(clk_i),.rst(!rst_ni || codec_clear),.model_bytes(model_bytes_o),
  .in_valid(rice_write),.in_ready(codec_in_ready),.in_data(data),
  .out_valid(codec_out_valid),.out_ready(codec_write && model_ready_i),.out_data(codec_out_data),
  .finished(codec_finished),.busy(codec_busy),.error(codec_error));
 assign act_we_o=input_write || delta_data_write;
 assign act_addr_o=delta_data_write ? (input_base_o+delta_cursor) : (input_base_o+host_off+input_count);
 assign act_data_o=data;
 assign act_flush_o=state==IFLUSH;
 assign act_mask_o=delta_data_write ?
  {delta_cursor+3<input_bytes_o,delta_cursor+2<input_bytes_o,delta_cursor+1<input_bytes_o,1'b1} :
  {input_count+3<host_len,input_count+2<host_len,input_count+1<host_len,1'b1};
 assign read_valid_o=state==EXEC && op==1 && inspect && !owned && addr[1:0]==0;
 assign read_addr_o=addr[15:0]; assign read_rsp_ready_o=state==RWAIT;
 wire trace_selected=(addr>='h180 && addr<'h1b4) || (addr>='h200 && addr<'h1200) ||
  (addr>='h2000 && addr<'h6000);
 assign trace_read_o=state==EXEC && op==1 && trace_selected && !owned && addr[1:0]==0;
 assign trace_addr_o=addr[15:0];
 task automatic reply(input [4:0] code,input [31:0] value);
 begin rsp_valid_o<=1; rsp_error_o<=code; rsp_data_o<=value; state<=IDLE;
 if(code!=0) error_code<=code; end endtask
 task automatic invalidate;
 begin model_valid<=0; input_valid<=0; model_loading<=0; input_loading<=0;
 model_count<=0; input_count<=0; config_written<=0; scratch_base_o<=0; host_span<=0;
 input_ring_o<=0; delta_active<=0; delta_stream_bytes<=0; delta_cursor<=0; delta_run<=0;
 codec_active<=0; codec_bytes<=0; codec_clear<=1; under_top<=0; top_words<=0; end endtask
 // Synchronous payload/control reset prevents asynchronous paths into BRAM pins.
 always @(posedge clk_i) begin
  if(!rst_ni) begin
   state<=IDLE; op<=0; addr<=0; data<=0; rsp_valid_o<=0; rsp_error_o<=0; rsp_data_o<=0;
   core_reset_o<=1; job_active<=0; done<=0; faulted<=0; invalidate;
   model_bytes_o<=0; op_count_o<=0; input_base_o<=0; input_bytes_o<=0; output_base_o<=0; output_bytes_o<=0;input_i32_o<=0;
   error_code<=0; error_op<=0; timeout_limit<=DEFAULT_TIMEOUT; elapsed<=0; command_elapsed<=0; job_id<=0; completed_id<=0;
   trace_control_o<=1;trace_offset_o<=0;
  end else begin
   core_reset_o<=0; codec_clear<=0; if(rsp_valid_o && rsp_ready_i) rsp_valid_o<=0;
   if(codec_write && model_ready_i) model_count<=model_count+4;
   if(job_active) begin
    elapsed<=elapsed+1'b1;
    if(done_i) begin job_active<=0; completed_id<=job_id;
     if(core_error_i!=0) begin faulted<=1; error_code<=16+core_error_i; error_op<=core_error_op_i; end else done<=1;
    end else if(elapsed>=timeout_limit-1) begin job_active<=0; faulted<=1; core_reset_o<=1; error_code<=10; invalidate; end
   end
   if(state!=IDLE) command_elapsed<=command_elapsed+1'b1;
   case(state)
    IDLE:if(cmd_valid_i && cmd_ready_o) begin op<=cmd_op_i; addr<=cmd_addr_i; data<=cmd_data_i; state<=EXEC; command_elapsed<=0; end
    EXEC:begin
     if((op==1 || op==2) && addr[1:0]!=0) reply(3,0);
     else if(op!=1 && op!=2 && (addr!=0 || data!=0)) reply(8,0);
     else case(op)
      1:if(inspect) begin if(owned) reply(4,0); else if(read_ready_i) state<=RWAIT; end
      else if(addr>='h100 && addr<'h160) begin
       // Refuse live reads: a finished job remains stable across the bank.
       if(owned) reply(4,0);
       else reply(0,perf_counters_i[addr[6:2]*32+:32]);
      end else if(trace_selected)begin
       if(owned)reply(4,0);else state<=TWAIT;
      end else case(addr)
       'h00:reply(0,32'h00050000);
       'h04:reply(0,{25'd0,faulted,input_loading,model_loading,done,input_valid,model_valid,owned});
       'h08:reply(0,error_code); 'h0c:reply(0,'hff); // opcodes 1..8 (ABI 6.0 Early-Exit)
       'h10:reply(0,model_bytes_o); 'h14:reply(0,op_count_o); 'h18:reply(0,input_base_o);
       'h1c:reply(0,input_bytes_o); 'h20:reply(0,output_base_o); 'h24:reply(0,output_bytes_o);
       'h28:reply(0,timeout_limit); 'h2c:reply(0,job_id); 'h30:reply(0,completed_id); 'h34:reply(0,error_op);
       'h38:reply(0,cycles_i); 'h3c:reply(0,issues_i); 'h40:reply(0,act_writes_i);
       'h44:reply(0,model_reads_i); 'h48:reply(0,act_reads_i); 'h4c:reply(0,elapsed);
       'h50:reply(0,ACT_BYTES); 'h54:reply(0,MODEL_BYTES); 'h58:reply(0,(8<<16)|COLS);
       'h5c:reply(0,MAX_K); 'h60:reply(0,MAX_OPS);'h64:reply(0,input_i32_o);
       'h6c:reply(0,32'h0f200404); // Q15, raw INT32, activation/weight INT4.
       'h68:reply(0,32'h00010018); // Performance extension v1, 24 counters.
       'h70:reply(0,exit_status_i); // ABI 6.0: {exit_taken, 7'd0, exit_id, exit_pc, top1_idx}
       'h74:reply(0,exit_margin_i); // ABI 6.0: signed 32-bit (max1 - max2) margin
       'h78:reply(0,scratch_base_o); 'h7c:reply(0,host_span);
       'h80:reply(0,32'h0000000f); // feature bits: 0=resident, 1=Rice, 2=sparse delta input, 3=ring input buffer
       'h88:reply(0,32'h53540101); // ST v1.1
       'h84:reply(0,{codec_error,codec_finished,codec_active,13'd0,codec_bytes});
       'h8c:reply(0,input_ring_o);
       default:reply(2,0);
      endcase
      2:if(locked) reply(owned ? 4 : done ? 9 : 5,0);
      else if(addr=='h188)begin
       if((data & 32'hfffff00c)!=0 || data[11:4]>=MAX_OPS)reply(8,0);else begin trace_control_o<=data;reply(0,0);end
      end else if(addr=='h18c)begin trace_offset_o<=data;reply(0,0);end
      else if(addr=='h28) begin if(data==0) reply(8,0); else begin timeout_limit<=data; reply(0,0); end end
      else if(addr=='h88)begin
       if(!model_loading || cfg_frozen || top_words==0)reply(5,0);
       else if(!config_ok || data[30:0]!={15'd0,top_bytes} ||
               (data[31] ? model_bytes_o!=top_bytes : model_bytes_o>ACT_BYTES-top_bytes))reply(8,0);
       else begin
        if(data[31])model_count<=model_bytes_o; // no data writes, still require MODEL_COMMIT
        else under_top<=1;
        reply(0,0);
       end
      end
      else if(addr=='h78)begin
       if(!model_loading || cfg_frozen)reply(5,0);
       else if(data>65535 || data[1:0]!=0)reply(8,0);
       else begin scratch_base_o<=data[15:0];reply(0,0);end
      end else if(addr=='h7c)begin
       if(input_loading)reply(5,0);
       else if(!data[31] && data!=0)reply(8,0);
       else begin host_span<=data;reply(0,0);end
      end else if(addr=='h8c)begin
       if(input_loading)reply(5,0);
       else if(data>65535 || data[1:0]!=0 || (model_valid && data[15:0]>=input_bytes_o))reply(8,0);
       else begin input_ring_o<=data[15:0];reply(0,0);end
      end else if(addr=='h64)begin
       if(!model_loading || cfg_frozen)reply(5,0);
       else if(data>1)reply(8,0);
       else begin input_i32_o<=data[0];config_written[6]<=1;reply(0,0);end
      end else if(addr>='h10 && addr<='h24) begin
       if(!model_loading || cfg_frozen) reply(5,0);
       else if(data>65535 || (addr=='h14 && (data==0 || data>MAX_OPS))) reply(8,0);
       else begin
        case(addr)
         'h10:model_bytes_o<=data[15:0]; 'h14:op_count_o<=data[7:0]; 'h18:input_base_o<=data[15:0];
         'h1c:input_bytes_o<=data[15:0]; 'h20:output_base_o<=data[15:0]; 'h24:output_bytes_o<=data[15:0];
        endcase
        config_written[(addr-'h10)>>2]<=1; reply(0,0);
       end
      end else if(addr>='h10000 && addr<'h10000+MODEL_BYTES) begin
       if(!model_loading) reply(5,0); else if(!model_write) reply(6,0);
       else if(model_ready_i) begin model_count<=model_count+4; reply(0,0); end
      end else if(rice_window) begin
       if(!model_loading) reply(5,0); else if(!rice_write) reply(6,0);
       else if(codec_in_ready) begin codec_active<=1; codec_bytes<=codec_bytes+4; reply(0,0); end
      end else if(delta_window) begin
       if(!input_loading) reply(5,0);
       else if(!delta_seq_ok) reply(6,0);
       else if(delta_run==0) begin
        if(!delta_hdr_ok) reply(7,0);
        else begin
         delta_active<=1; delta_cursor<=delta_next_cursor[15:0]; delta_run<=data[12:0];
         delta_stream_bytes<=delta_stream_bytes+16'd4; reply(0,0);
        end
       end else if(act_write_ready_i) begin
        delta_cursor<=delta_cursor+16'd4; delta_run<=delta_run-13'd1;
        delta_stream_bytes<=delta_stream_bytes+16'd4; reply(0,0);
       end
      end else if(inspect) begin
       if(!input_loading) reply(5,0); else if(!input_write) reply(6,0);
       else if(act_write_ready_i) begin input_count<=input_count+4; reply(0,0); end
      end else reply(2,0);
      3:if(locked) reply(owned ? 4 : done ? 9 : 5,0); else begin
       invalidate;
       // A second BEGIN after a partial/failed load must discard the old pin.
       if(model_valid)top_words<=under_top ? top_words : model_bytes_o[13:2];
       model_loading<=1; reply(0,0);
      end
      4:if(locked) reply(owned ? 4 : 9,0); else if(!model_loading) reply(5,0);
       // A coded load may still be expanding buffered bits: wait for them.
       else if(codec_active && codec_busy) ;
       // A complete image from a malformed stream (e.g. nonzero tail) is refused.
       else if(codec_active && codec_error) reply(7,0);
       else if(!config_ok || model_count!=model_bytes_o) reply(7,0);
       else if(!core_ready_i) reply(4,0); else state<=VWAIT;
      5:if(locked) reply(owned ? 4 : 9,0); else if(!model_valid) reply(5,0);
       else if(!host_span_ok || input_ring_o>=input_bytes_o) reply(8,0);
       else begin input_valid<=0; input_loading<=1; input_count<=0;
        delta_active<=0; delta_stream_bytes<=0; delta_cursor<=0; delta_run<=0; reply(0,0); end
      6:if(locked || !input_loading) reply(5,0);
       else if(delta_active ? (delta_run!=0) : (input_count!=(($signed({1'b0,host_len})+3)/4)*4)) reply(7,0);
       else state<=IFLUSH;
      7:if(owned) reply(4,0); else if(done) reply(9,0); else if(!start_ok) reply(5,0);
       else begin input_valid<=0; job_active<=1; elapsed<=0; job_id<=job_id+1; reply(0,job_id+1); end
      8:if(owned) reply(4,0); else begin done<=0; reply(0,0); end
      9:begin core_reset_o<=1; job_active<=0; done<=0; faulted<=0; invalidate;
       trace_control_o<=1;trace_offset_o<=0;
       error_code<=0; error_op<=0; elapsed<=0; timeout_limit<=DEFAULT_TIMEOUT; reply(0,0); end
      10:begin error_code<=0; error_op<=0; reply(0,0); end
      default:reply(1,0);
     endcase
    end
    VWAIT:if(validation_done_i) begin
     if(validation_ok_i) begin model_valid<=1; model_loading<=0; reply(0,0); end
     else begin error_op<=core_error_op_i; reply(16+core_error_i,0); end
    end
    RWAIT:if(read_rsp_valid_i) reply(0,read_data_i);
    TWAIT:if(trace_valid_i)reply(trace_error_i,trace_data_i);
    IFLUSH:if(act_idle_i)begin input_valid<=1;input_loading<=0;reply(0,0);end
   endcase
   if(state!=IDLE && command_elapsed>=timeout_limit-1 && op!=9) begin
    core_reset_o<=1; job_active<=0; faulted<=1; invalidate; reply(10,0);
   end
  end
 end
endmodule

// Rice-coded model image decoder (feature bit 1, host window 0x30000).
// Stream format: see software/host/rice_codec.py. One output nibble per cycle;
// eight nibbles form one model-store word. A code is decoded only once all of
// its bits are buffered, so the stream needs no padding beyond its last word.
module npu_rice_decoder(
 input wire clk,rst,
 input wire [15:0] model_bytes,
 input wire in_valid,output wire in_ready,input wire [31:0] in_data,
 output reg out_valid,input wire out_ready,output reg [31:0] out_data,
 output wire finished,busy,output reg error
);
 reg [6:0] count;
`ifndef NPU_RICE_SHIFT_REF
 // Two aligned words instead of two dependent 64-bit variable shifts.
 // count<=32 guarantees that the upper bank is free for the next word.
 // A header or symbol needs at most 20 bits, and the tail check needs 31.
 reg [31:0] current_word, following_word;
 reg [4:0] cursor;
 wire [63:0] banks={following_word,current_word};
 wire [31:0] bits=banks[{1'b0,cursor}+:32];
`else
 reg [63:0] bits;
`endif
 reg in_seg; reg [3:0] mode; reg [16:0] seg_left,produced;
 reg [31:0] word; reg [2:0] nib_idx;
 wire [16:0] total={model_bytes,1'b0};
 assign finished=produced==total && !in_seg;
 assign in_ready=!rst && !error && !finished && count<=32;
 wire in_fire=in_valid && in_ready;
 // First zero in the low 16 bits (bits past count are zero, so a quotient
 // whose terminator has not arrived yet shows up as t==count).
 reg [4:0] t; integer i;
 always @* begin t=16; for(i=15;i>=0;i=i-1) if(!bits[i]) t=i[4:0]; end
 wire [1:0] k=mode[1:0]-2'd1;
 wire [4:0] qmax=5'd15>>k;
 wire [4:0] rice_len=t+5'd1+{3'd0,k};
 wire [3:0] rem=bits[({1'b0,t}+6'd1)+:4] & ((4'd1<<k)-4'd1);
 wire [3:0] u=(t[3:0]<<k)|rem;
 wire [3:0] rice_val=u[0] ? ~{1'b0,u[3:1]} : {1'b0,u[3:1]};
 wire can_emit=!out_valid || out_ready;
 wire hdr_ok=!in_seg && !finished && count>=20;
 wire [3:0] hdr_mode=bits[3:0];
 wire [16:0] hdr_count={1'b0,bits[19:4]}+17'd1;
 wire hdr_bad=hdr_mode>4 || produced+hdr_count>total;
 wire rice_bad=in_seg && mode!=0 && t>qmax && count>{2'd0,qmax};
 wire sym_ok=in_seg && can_emit && (mode==0 ? count>=4 : (t<=qmax && count>={2'd0,rice_len}));
 wire [3:0] sym_val=mode==0 ? bits[3:0] : rice_val;
 wire [4:0] consumed=error ? 5'd0 : hdr_ok ? (hdr_bad ? 5'd0 : 5'd20) :
  rice_bad ? 5'd0 : sym_ok ? (mode==0 ? 5'd4 : rice_len) : 5'd0;
 wire [6:0] kept=count-{2'd0,consumed};
`ifndef NPU_RICE_SHIFT_REF
 wire [5:0] advance={1'b0,cursor}+{1'b0,consumed};
`endif
 // Work in hand: buffered bits still decode, or a word awaits the store.
 assign busy=!error && (out_valid || hdr_ok || rice_bad || (in_seg && (mode==0 ? count>=4 : (t<=qmax ? count>={2'd0,rice_len} : count>{2'd0,qmax}))));
 always @(posedge clk) begin
  if(rst) begin
`ifndef NPU_RICE_SHIFT_REF
   current_word<=0; following_word<=0; cursor<=0;
`else
   bits<=0;
`endif
   count<=0; in_seg<=0; mode<=0; seg_left<=0; produced<=0;
   word<=0; nib_idx<=0; out_valid<=0; out_data<=0; error<=0;
  end else begin
   if(out_valid && out_ready) out_valid<=0;
`ifndef NPU_RICE_SHIFT_REF
   cursor<=advance[4:0];
   // If consumption hits a word boundary on the same edge as a refill,
   // the incoming word immediately becomes the current word. Otherwise
   // the next bank either advances or waits. Invalid bits stay zero.
   if(advance[5] || count==0) begin
    current_word<=in_fire ? in_data : following_word;
    following_word<=0;
   end else if(in_fire) following_word<=in_data;
`else
   bits<=(bits>>consumed) | (in_fire ? ({32'd0,in_data}<<kept) : 64'd0);
`endif
   count<=kept+(in_fire ? 7'd32 : 7'd0);
   if(!error) begin
    if(hdr_ok) begin
     if(hdr_bad) error<=1;
     else begin in_seg<=1; mode<=hdr_mode; seg_left<=hdr_count; end
    end else if(rice_bad) error<=1;
    else if(sym_ok) begin
     word[nib_idx*4+:4]<=sym_val; nib_idx<=nib_idx+3'd1;
     if(nib_idx==7) begin out_valid<=1; out_data<={sym_val,word[27:0]}; end
     produced<=produced+17'd1; seg_left<=seg_left-17'd1;
     if(seg_left==1) in_seg<=0;
    end
    // After the last nibble only zero padding of the final word may remain.
    else if(finished && (count>=32 || bits!=0)) error<=1;
   end
  end
 end
endmodule
