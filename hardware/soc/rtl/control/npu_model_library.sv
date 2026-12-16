`timescale 1ns/1ps
`ifdef CHIPDESIGN_FPGA_MEM
`define NPU_RESIDENT_CHAIN
`elsif CHIPDESIGN_ASIC_RESIDENT
`define NPU_RESIDENT_CHAIN
`endif
`ifdef NPU_RESIDENT_CHAIN
// One immutable, explicitly installed library. The host interns identical
// parameter tails. Every selection replays a normal controller transaction,
// including configuration checks, scratch provenance and MODEL_COMMIT.
module npu_model_library (
    input wire clk_i, rst_ni,
`ifdef CHIPDESIGN_ASIC_RESIDENT
    output wire dir_enable_o, dir_write_o,
    output wire [6:0] dir_addr_o,
    output wire [31:0] dir_data_o,
    input wire [31:0] dir_data_i,
`endif
    output wire sealed_o, output wire [27:0] tag_o, output wire [4:0] slots_o,
    output reg selected_o, output wire [3:0] slot_o,
    input wire cmd_valid_i, output wire cmd_ready_o,
    input wire [7:0] cmd_op_i, input wire [31:0] cmd_addr_i, cmd_data_i,
    output wire rsp_valid_o, input wire rsp_ready_i,
    output reg [4:0] rsp_error_o, output reg [31:0] rsp_data_o,
    output wire ctrl_valid_o, input wire ctrl_ready_i,
    output reg [7:0] ctrl_op_o, output reg [31:0] ctrl_addr_o, ctrl_data_o,
    input wire ctrl_valid_i, output wire ctrl_ready_o,
    input wire [4:0] ctrl_error_i, input wire [31:0] ctrl_data_i
);
    localparam [31:0] ID=32'h3f010, OPEN=32'h3f014, SEAL=32'h3f018, SELECT=32'h3f01c;
    localparam [4:0] BAD_STATE=5, BAD_ORDER=6, BAD_SIZE=7, BAD_REQUEST=8;
    typedef enum logic [3:0] {IDLE, DECODE, LENGTH, OPS, POINTERS, CHECK,
                              PREPARE, FETCH, ISSUE, WAIT_RSP, RETURN_RSP} state_t;
    state_t state;
    reg loading, sealed;
    reg [27:0] tag;
    reg [13:0] words;
    reg [7:0] entries; // directory words, eight per slot
    reg [3:0] slot;
    assign sealed_o=sealed;
    assign tag_o=tag;
    assign slots_o=entries[7:3];
    assign slot_o=slot;
    reg [3:0] step; // 0 BEGIN, 1..8 config, 9 image, 10 COMMIT, 15 passthrough
    reg [11:0] image_words, header_words, index;
    reg [12:0] src, body;
    reg [2:0] field;
    wire [31:0] addr=ctrl_addr_o, data=ctrl_data_o;
    wire image_window=addr[31:15]==17'h0000a; // 0x50000..0x57fff
    wire dir_window=addr[31:9]==23'h002c0;    // 0x58000..0x581ff
    wire append=state==DECODE && ctrl_op_o==2 && loading && addr[1:0]==0;
    wire image_we=append && image_window && words=={1'b0,addr[14:2]};
    wire dir_we=append && dir_window && entries=={1'b0,addr[8:2]};
`ifdef CHIPDESIGN_ASIC_RESIDENT
    // Fetch each metadata word one cycle before the state that consumes it.
    // The WAIT_RSP for BEGIN and config 1..7 precedes config 1..8. The
    // final two configs use opposite halves of the same directory field.
    wire read_length = state==DECODE && ctrl_op_o==2 && addr==SELECT;
    wire read_config = state==WAIT_RSP && step<8;
    wire [2:0] config_field = step==7 ? 3'd6 : step[2:0];
    assign dir_enable_o = dir_we || read_length || state==LENGTH || state==OPS || read_config;
    assign dir_write_o = dir_we;
    assign dir_data_o = data;
    assign dir_addr_o = dir_we ? entries[6:0] :
                        read_length ? {data[3:0],3'd0} :
                        state==LENGTH ? {slot,3'd1} :
                        state==OPS ? {slot,3'd7} : {slot,config_field};
    wire [31:0] metadata = dir_data_i;

    // Image upload and slot replay are mutually exclusive. FETCH samples
    // src on the SRAM clock, then PREPARE consumes the selected bank's Q.
    wire [12:0] image_addr = image_we ? words[12:0] : src;
    wire [31:0] bank_q [0:3];
    for (genvar bank=0; bank<4; bank=bank+1) begin : g_bank
        wire enable = (image_we || state==FETCH) && image_addr[12:11]==bank;
        RA1SHD_2048x32M8 i_sram (
            .CLK(clk_i), .CEN(!enable), .OEN(1'b0), .WEN({4{!image_we}}),
            .A(image_addr[10:0]), .D(data), .Q(bank_q[bank])
        );
    end
    wire [31:0] word_q = bank_q[src[12:11]];
`else
    (* ram_style="distributed" *) reg [31:0] directory [0:127];
    wire [31:0] metadata=directory[{slot,field}];
    (* ram_style="block" *) reg [31:0] memory [0:8191];
    reg [31:0] word_q;
    // No asynchronous control or reset on BRAM pins. Counts hide stale contents.
    always @(posedge clk_i) begin
        if (image_we) memory[words[12:0]] <= data;
        if (state==FETCH) word_q <= memory[src];
        if (dir_we) directory[entries[6:0]] <= data;
    end
`endif
    assign cmd_ready_o=state==IDLE;
    assign rsp_valid_o=state==RETURN_RSP;
    assign ctrl_valid_o=state==ISSUE;
    assign ctrl_ready_o=state==WAIT_RSP;
    task automatic finish(input [4:0] error, input [31:0] value);
        begin
            rsp_error_o<=error;
            rsp_data_o<=value;
            state<=RETURN_RSP;
        end
    endtask
    always @(posedge clk_i) begin
        if (!rst_ni) begin
            state<=IDLE;
            selected_o<=0;
            loading<=0;
            sealed<=0;
            words<=0;
            entries<=0;
            tag<=0;
            ctrl_op_o<=0;
            ctrl_addr_o<=0;
            ctrl_data_o<=0;
            rsp_error_o<=0;
            rsp_data_o<=0;
        end else case (state)
            IDLE: if (cmd_valid_i) begin
                ctrl_op_o<=cmd_op_i;
                ctrl_addr_o<=cmd_addr_i;
                ctrl_data_o<=cmd_data_i;
                state<=DECODE;
            end
            DECODE: begin
                if (ctrl_op_o==1 && addr==ID) finish(0,32'h4d4c0100);
                else if (ctrl_op_o==2 && addr==OPEN) begin
                    if (data[31:28]!=0 || data==0) finish(BAD_REQUEST,0);
                    else begin
                        tag<=data[27:0];
                        selected_o<=0;
                        loading<=1;
                        sealed<=0;
                        words<=0;
                        entries<=0;
                        finish(0,0);
                    end
                end else if (ctrl_op_o==2 && (image_window || dir_window)) begin
                    if (addr[1:0]!=0) finish(3,0);
                    else if (!loading) finish(BAD_STATE,0);
                    else if (image_we) begin words<=words+1'b1; finish(0,0); end
                    else if (dir_we) begin entries<=entries+1'b1; finish(0,0); end
                    else finish(BAD_ORDER,0);
                end else if (ctrl_op_o==2 && addr==SEAL) begin
                    if (!loading) finish(BAD_STATE,0);
                    else if (words==0 || entries==0 || entries[2:0]!=0 ||
                             data!={11'd0,entries[7:3],2'd0,words}) finish(BAD_SIZE,0);
                    else begin sealed<=1; loading<=0; finish(0,0); end
                end else if (ctrl_op_o==2 && addr==SELECT) begin
                    if (!sealed || data[31:4]!=tag || {1'b0,data[3:0]}>=entries[7:3])
                        finish(BAD_STATE,0);
                    else begin selected_o<=0; slot<=data[3:0]; field<=0; state<=LENGTH; end
                end else begin
                    // A direct model transaction or reset loses library provenance.
                    if (ctrl_op_o==3 || ctrl_op_o==9) selected_o<=0;
                    if (ctrl_op_o==9 && addr==0 && data==0) begin sealed<=0; loading<=0; end
                    step<=15;
                    state<=ISSUE;
                end
            end
            LENGTH: begin
                if (metadata==0 || metadata>8192 || metadata[1:0]!=0) finish(BAD_SIZE,0);
                else begin image_words<=metadata[13:2]; field<=1; state<=OPS; end
            end
            OPS: begin
                if (metadata==0 || metadata>128) finish(BAD_SIZE,0);
                else begin header_words<={metadata[7:0],4'd0}; field<=7; state<=POINTERS; end
            end
            POINTERS: begin
                if (metadata[31:29]!=0 || metadata[15:13]!=0) finish(BAD_SIZE,0);
                else begin src<=metadata[12:0]; body<=metadata[28:16]; state<=CHECK; end
            end
            CHECK: begin
                if (header_words>image_words || {1'b0,src}+{2'd0,header_words}>words ||
                    {1'b0,body}+({2'd0,image_words}-{2'd0,header_words})>words) finish(BAD_SIZE,0);
                else begin index<=0; step<=0; field<=0; state<=PREPARE; end
            end
            FETCH: state<=PREPARE;
            PREPARE: begin
                ctrl_op_o<=2;
                ctrl_addr_o<=0;
                ctrl_data_o<=0;
                case (step)
                    0: ctrl_op_o<=3;
                    1,2,3,4,5,6: begin
                        ctrl_addr_o<=32'h10+{27'd0,field,2'd0};
                        ctrl_data_o<=metadata;
                    end
                    7: begin ctrl_addr_o<=32'h64; ctrl_data_o<={16'd0,metadata[15:0]}; end
                    8: begin ctrl_addr_o<=32'h78; ctrl_data_o<={16'd0,metadata[31:16]}; end
                    9: begin ctrl_addr_o<={18'h4,index,2'd0}; ctrl_data_o<=word_q; end
                    default: ctrl_op_o<=4;
                endcase
                state<=ISSUE;
            end
            ISSUE: if (ctrl_ready_i) state<=WAIT_RSP;
            WAIT_RSP: if (ctrl_valid_i) begin
                if (step==10 && ctrl_error_i==0) selected_o<=1;
                if (ctrl_error_i!=0 || step==15 || step==10)
                    finish(ctrl_error_i,ctrl_data_i);
                else if (step==9 && index+1'b1<image_words) begin
                    index<=index+1'b1;
                    src<=index+1'b1==header_words ? body : src+1'b1;
                    state<=FETCH;
                end else begin
                    if (step>=1 && step<=6) field<=field+1'b1;
                    step<=step+1'b1;
                    if (step==8) state<=FETCH;
                    else state<=PREPARE;
                end
            end
            RETURN_RSP: if (rsp_ready_i) state<=IDLE;
            default: state<=IDLE;
        endcase
    end
endmodule
`endif
`undef NPU_RESIDENT_CHAIN
