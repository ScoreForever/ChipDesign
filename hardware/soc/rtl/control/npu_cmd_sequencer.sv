`timescale 1ns/1ps
`ifdef CHIPDESIGN_FPGA_MEM
`define NPU_RESIDENT_CHAIN
`elsif CHIPDESIGN_ASIC_RESIDENT
`define NPU_RESIDENT_CHAIN
`endif
// Runs a host-supplied command segment in the system clock domain.
// The upload window aliases sequential byte addresses to a single 8-word FIFO.
module npu_cmd_sequencer #(
    parameter integer INPUT_TIMEOUT_CYCLES = 50_000_000
) (
    input  wire        clk_i, rst_ni,
`ifdef NPU_RESIDENT_CHAIN
    input  wire        library_sealed_i, library_selected_i,
    input  wire [27:0] library_tag_i,
    input  wire [4:0]  library_slots_i,
    input  wire [3:0]  library_slot_i,
`endif
    input  wire        host_cmd_valid_i,
    output wire        host_cmd_ready_o,
    input  wire [7:0]  host_cmd_op_i,
    input  wire [31:0] host_cmd_addr_i, host_cmd_data_i,
    output wire        host_rsp_valid_o,
    input  wire        host_rsp_ready_i,
    output wire [4:0]  host_rsp_error_o,
    output wire [31:0] host_rsp_data_o,

    output wire        ctrl_cmd_valid_o,
    input  wire        ctrl_cmd_ready_i,
    output wire [7:0]  ctrl_cmd_op_o,
    output wire [31:0] ctrl_cmd_addr_o, ctrl_cmd_data_o,
    input  wire        ctrl_rsp_valid_i,
    output wire        ctrl_rsp_ready_o,
    input  wire [4:0]  ctrl_rsp_error_i,
    input  wire [31:0] ctrl_rsp_data_i,
    input  wire        ctrl_running_i
);
    localparam [31:0] ID_ADDR = 32'h0003f000, STATUS_ADDR = 32'h0003f004,
                      CONTROL_ADDR = 32'h0003f008;
    localparam [31:0] WAIT_WORD = 32'h02000000, END_WORD = 32'hff000000;
    localparam [4:0] BAD_REQUEST = 5'd8, UNAVAILABLE = 5'd4, TIMEOUT = 5'd10;
    localparam integer TIMEOUT_WIDTH = INPUT_TIMEOUT_CYCLES > 1 ? $clog2(INPUT_TIMEOUT_CYCLES) : 1;
    localparam [TIMEOUT_WIDTH-1:0] INPUT_LIMIT = TIMEOUT_WIDTH'(INPUT_TIMEOUT_CYCLES - 1);

    typedef enum logic [2:0] {HEADER, ADDRESS, DATA, ISSUE, REPLY, CHAIN} state_t;
    typedef enum logic [1:0] {COMMAND, BLOCK_WRITE, JOB_STATUS, JOB_ERROR} reply_t;
    state_t state;
    reply_t reply_kind;

    reg [31:0] fifo [0:7];
    reg [2:0] read_pointer, write_pointer;
    reg [3:0] used;
    wire [31:0] word = fifo[read_pointer];
    reg [15:0] words_consumed, block_remaining;
    reg [TIMEOUT_WIDTH-1:0] input_elapsed;
    reg busy, done, fault, job_pending;
    reg [4:0] fault_code;
    reg [7:0] seq_op;
    reg [31:0] seq_addr, seq_data;
    reg local_rsp_valid;
    reg [4:0] local_rsp_error;
    reg [31:0] local_rsp_data;

`ifdef NPU_RESIDENT_CHAIN
    // Compact resident script: each instruction names one sealed model slot.
    // The first slot and its external input are committed by the host before GO.
    localparam [31:0] CHAIN_ID=32'h3f020, CHAIN_OPEN=32'h3f024, CHAIN_SEAL=32'h3f028,
                      CHAIN_GO=32'h3f02c, CHAIN_CYCLES=32'h3f030;
    localparam [2:0] SELECT_SLOT=0, SET_SPAN=1, BEGIN_INPUT=2, COMMIT_INPUT=3,
                     START_JOB=4, POLL_JOB=5, ACK_JOB=6, READ_ERROR=7;
    reg [3:0] script [0:15];
    reg [31:0] script_id;
    reg [4:0] script_length;
    reg uploading, sealed, chain_active;
    reg [2:0] microstep;
    reg [23:0] chain_cycles;
    wire script_window = host_cmd_addr_i[31:6] == 26'h1040; // 0x41000..0x4103f
    wire chain_address = script_window || host_cmd_addr_i == CHAIN_ID ||
                         host_cmd_addr_i == CHAIN_OPEN || host_cmd_addr_i == CHAIN_SEAL ||
                         host_cmd_addr_i == CHAIN_GO || host_cmd_addr_i == CHAIN_CYCLES;
`else
    wire chain_address = 1'b0;
    wire chain_active = 1'b0;
`endif

    wire push_address = host_cmd_addr_i[31:12] == 20'h00040 &&
                        host_cmd_addr_i[1:0] == 2'b00;
    wire local_address = chain_address || push_address || host_cmd_addr_i == ID_ADDR ||
                         host_cmd_addr_i == STATUS_ADDR || host_cmd_addr_i == CONTROL_ADDR;
    // The legacy controller only accepts a new request after its previous reply.
    // Keep that ordering for local requests too whenever the host owns the port.
    wire local_request = local_address || busy;
    wire host_fire = host_cmd_valid_i && host_cmd_ready_o;
    wire push = host_fire && push_address && host_cmd_op_i == 8'd2 &&
                used != 4'd8 && !done && !fault && !chain_active;
    wire consuming = busy && (state == HEADER || state == ADDRESS || state == DATA);
    wire pop = consuming && used != 0;

    assign host_cmd_ready_o = !local_rsp_valid && (busy || ctrl_cmd_ready_i);
    assign host_rsp_valid_o = local_rsp_valid || (!busy && ctrl_rsp_valid_i);
    assign host_rsp_error_o = local_rsp_valid ? local_rsp_error : ctrl_rsp_error_i;
    assign host_rsp_data_o = local_rsp_valid ? local_rsp_data : ctrl_rsp_data_i;
    assign ctrl_cmd_valid_o = busy ? state == ISSUE :
                              host_cmd_valid_i && !local_request && !local_rsp_valid;
    assign ctrl_cmd_op_o = busy ? seq_op : host_cmd_op_i;
    assign ctrl_cmd_addr_o = busy ? seq_addr : host_cmd_addr_i;
    assign ctrl_cmd_data_o = busy ? seq_data : host_cmd_data_i;
    assign ctrl_rsp_ready_o = busy ? state == REPLY : host_rsp_ready_i && !local_rsp_valid;

    task automatic finish(input [4:0] code);
        begin
`ifdef NPU_RESIDENT_CHAIN
            chain_active <= 0;
`endif
            busy <= 1'b0;
            done <= code == 0;
            fault <= code != 0;
            fault_code <= code;
            used <= 0;
            read_pointer <= 0;
            write_pointer <= 0;
        end
    endtask

    always @(posedge clk_i) begin
        if (!rst_ni) begin
`ifdef NPU_RESIDENT_CHAIN
            script_id <= 0;
            script_length <= 0;
            uploading <= 0;
            sealed <= 0;
            chain_active <= 0;
            chain_cycles <= 0;
            microstep <= START_JOB;
`endif
            state <= HEADER;
            reply_kind <= COMMAND;
            read_pointer <= 0;
            write_pointer <= 0;
            used <= 0;
            words_consumed <= 0;
            block_remaining <= 0;
            input_elapsed <= 0;
            busy <= 0;
            done <= 0;
            fault <= 0;
            job_pending <= 0;
            fault_code <= 0;
            seq_op <= 0;
            seq_addr <= 0;
            seq_data <= 0;
            local_rsp_valid <= 0;
            local_rsp_error <= 0;
            local_rsp_data <= 0;
        end else begin
`ifdef NPU_RESIDENT_CHAIN
            if (!library_sealed_i) begin
                sealed <= 0;
                uploading <= 0;
            end
            if (chain_active && !(&chain_cycles)) chain_cycles <= chain_cycles + 1'b1;
`endif
            if (push) begin
                fifo[write_pointer] <= host_cmd_data_i;
                write_pointer <= write_pointer + 3'd1;
            end
            if (pop) begin
                read_pointer <= read_pointer + 3'd1;
                if (words_consumed != 16'hffff)
                    words_consumed <= words_consumed + 16'd1;
            end
            case ({push, pop})
                2'b10: used <= used + 4'd1;
                2'b01: used <= used - 4'd1;
                default: ;
            endcase

            if (local_rsp_valid && host_rsp_ready_i)
                local_rsp_valid <= 1'b0;
            if (host_fire && local_request) begin
                local_rsp_valid <= 1'b1;
                local_rsp_error <= 0;
                local_rsp_data <= 0;
                if (host_cmd_op_i == 8'd1 && host_cmd_addr_i == ID_ADDR)
                    local_rsp_data <= 32'h53455101;
                else if (host_cmd_op_i == 8'd1 && host_cmd_addr_i == STATUS_ADDR)
                    local_rsp_data <= {words_consumed, 3'd0, fault_code, 1'b0,
                                       fault, done, busy, (4'd8 - used)};
`ifdef NPU_RESIDENT_CHAIN
                else if (host_cmd_op_i == 1 && host_cmd_addr_i == CHAIN_ID)
                    local_rsp_data <= 32'h43480110;
                else if (host_cmd_op_i == 1 && host_cmd_addr_i == CHAIN_CYCLES)
                    local_rsp_data <= {8'd0,chain_cycles};
                else if (host_cmd_op_i == 2 && chain_address) begin
                    if (busy || ctrl_running_i || done || fault || used != 0 || !library_sealed_i)
                        local_rsp_error <= UNAVAILABLE;
                    else if (host_cmd_addr_i == CHAIN_OPEN && host_cmd_data_i != 0) begin
                        script_id <= host_cmd_data_i;
                        script_length <= 0;
                        uploading <= 1;
                        sealed <= 0;
                    end else if (script_window && uploading && host_cmd_addr_i[1:0] == 0 &&
                                 script_length == {1'b0,host_cmd_addr_i[5:2]} &&
                                 host_cmd_data_i < {27'd0,library_slots_i}) begin
                        script[script_length[3:0]] <= host_cmd_data_i[3:0];
                        script_length <= script_length + 1'b1;
                    end else if (host_cmd_addr_i == CHAIN_SEAL && uploading && script_length != 0 &&
                                 host_cmd_data_i == {library_tag_i,script_length[3:0]-4'd1}) begin
                        sealed <= 1;
                        uploading <= 0;
                    end else if (host_cmd_addr_i == CHAIN_GO && sealed && host_cmd_data_i == script_id &&
                                 library_selected_i && library_slot_i == script[0]) begin
                        busy <= 1;
                        chain_active <= 1;
                        chain_cycles <= 0;
                        words_consumed <= 0;
                        microstep <= START_JOB;
                        state <= CHAIN;
                    end else local_rsp_error <= BAD_REQUEST;
                end
`endif
                else if (host_cmd_op_i == 8'd2 && push_address) begin
                    if (!push) local_rsp_error <= UNAVAILABLE;
                end else if (host_cmd_op_i == 8'd2 && host_cmd_addr_i == CONTROL_ADDR) begin
                    if (busy) local_rsp_error <= UNAVAILABLE;
                    else if (host_cmd_data_i == 32'd2) begin
                        done <= 0;
                        fault <= 0;
                        fault_code <= 0;
                        words_consumed <= 0;
                        used <= 0;
                        read_pointer <= 0;
                        write_pointer <= 0;
                    end else if (host_cmd_data_i != 32'd1) local_rsp_error <= BAD_REQUEST;
                    else if (ctrl_running_i || done || fault || used == 0)
                        local_rsp_error <= UNAVAILABLE;
                    else begin
                        busy <= 1'b1;
                        state <= HEADER;
                        block_remaining <= 0;
                        job_pending <= 0;
                    end
                end else local_rsp_error <= busy ? UNAVAILABLE : BAD_REQUEST;
            end

            // Measure only starvation of the script input. The downstream
            // controller already times out commands and executing jobs.
            if (consuming && used == 0 && !push) begin
                if (input_elapsed == INPUT_LIMIT)
                    finish(TIMEOUT);
                else input_elapsed <= input_elapsed + 1'b1;
            end else input_elapsed <= 0;

            if (busy) case (state)
                HEADER: if (pop) begin
                    if (job_pending) begin
                        // ACK can clear DONE. Enforce the barrier before any
                        // later command is allowed to alter the job status.
                        if (word != WAIT_WORD) finish(BAD_REQUEST);
                        else begin
                            seq_op <= 8'd1;
                            seq_addr <= 32'h4;
                            seq_data <= 0;
                            reply_kind <= JOB_STATUS;
                            state <= ISSUE;
                        end
                    end else if (word[31:8] == 24'h010000 && word[7:0] >= 8'd2 && word[7:0] <= 8'd8) begin
                        seq_op <= word[7:0];
                        reply_kind <= COMMAND;
                        state <= ADDRESS;
                    end else if (word[31:16] == 16'h0300 && word[15:0] != 0) begin
                        seq_op <= 8'd2;
                        block_remaining <= word[15:0];
                        reply_kind <= BLOCK_WRITE;
                        state <= ADDRESS;
                    end else if (word == END_WORD && used == 4'd1 && !push)
                        finish(5'd0);
                    else finish(BAD_REQUEST);
                end
                ADDRESS: if (pop) begin
                    seq_addr <= word;
                    state <= DATA;
                end
                DATA: if (pop) begin
                    seq_data <= word;
                    state <= ISSUE;
                end
`ifdef NPU_RESIDENT_CHAIN
                CHAIN: begin
                    seq_addr <= 0;
                    seq_data <= 0;
                    state <= ISSUE;
                    case (microstep)
                        SELECT_SLOT: begin
                            seq_op <= 2;
                            seq_addr <= 32'h3f01c;
                            seq_data <= {library_tag_i,script[words_consumed[3:0]]};
                        end
                        SET_SPAN: begin
                            seq_op <= 2;
                            seq_addr <= 32'h7c;
                            seq_data <= 32'h80000000; // no external writes after slot zero
                        end
                        BEGIN_INPUT: seq_op <= 5;
                        COMMIT_INPUT: seq_op <= 6;
                        START_JOB: seq_op <= 7;
                        POLL_JOB: begin seq_op <= 1; seq_addr <= 4; end
                        ACK_JOB: seq_op <= 8;
                        READ_ERROR: begin seq_op <= 1; seq_addr <= 8; end
                    endcase
                end
`endif
                ISSUE: if (ctrl_cmd_ready_i)
                    state <= REPLY;
                REPLY: if (ctrl_rsp_valid_i) begin
                    if (ctrl_rsp_error_i != 0) finish(ctrl_rsp_error_i);
`ifdef NPU_RESIDENT_CHAIN
                    else if (chain_active) begin
                        state <= CHAIN;
                        case (microstep)
                            POLL_JOB: begin
                                if (ctrl_rsp_data_i[6]) microstep <= READ_ERROR;
                                else if (ctrl_rsp_data_i[3]) microstep <= ACK_JOB;
                                else state <= ISSUE;
                            end
                            ACK_JOB: begin
                                // Count acknowledged jobs only. On failure this identifies
                                // the first unfinished instruction, without resubmitting GO.
                                words_consumed <= words_consumed + 1'b1;
                                if (words_consumed[4:0]+5'd1 == script_length) finish(0);
                                else microstep <= SELECT_SLOT;
                            end
                            READ_ERROR: finish(ctrl_rsp_data_i[4:0] == 0 ?
                                               BAD_REQUEST : ctrl_rsp_data_i[4:0]);
                            default: microstep <= microstep + 1'b1;
                        endcase
                    end
`endif
                    else case (reply_kind)
                        COMMAND: begin
                            if (seq_op == 8'd7) job_pending <= 1'b1;
                            state <= HEADER;
                        end
                        BLOCK_WRITE: begin
                            block_remaining <= block_remaining - 16'd1;
                            seq_addr <= seq_addr + 32'd4;
                            if (block_remaining == 16'd1) state <= HEADER;
                            else state <= DATA;
                        end
                        JOB_STATUS: begin
                            if (ctrl_rsp_data_i[6]) begin
                                seq_addr <= 32'h8;
                                reply_kind <= JOB_ERROR;
                                state <= ISSUE;
                            end else if (ctrl_rsp_data_i[3]) begin
                                job_pending <= 1'b0;
                                state <= HEADER;
                            end else state <= ISSUE;
                        end
                        JOB_ERROR: finish(ctrl_rsp_data_i[4:0] == 0 ?
                                          BAD_REQUEST : ctrl_rsp_data_i[4:0]);
                    endcase
                end
                default: finish(BAD_REQUEST);
            endcase
        end
    end
endmodule
`undef NPU_RESIDENT_CHAIN
