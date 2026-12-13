`timescale 1ns/1ps
// Runs a host-supplied command segment in the system clock domain.
// The upload window aliases sequential byte addresses to a single 8-word FIFO.
module npu_cmd_sequencer #(
    parameter integer INPUT_TIMEOUT_CYCLES = 50_000_000
) (
    input  wire        clk_i, rst_ni,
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

    typedef enum logic [2:0] {HEADER, ADDRESS, DATA, ISSUE, REPLY} state_t;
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

    wire push_address = host_cmd_addr_i[31:12] == 20'h00040 &&
                        host_cmd_addr_i[1:0] == 2'b00;
    wire local_address = push_address || host_cmd_addr_i == ID_ADDR ||
                         host_cmd_addr_i == STATUS_ADDR || host_cmd_addr_i == CONTROL_ADDR;
    // The legacy controller only accepts a new request after its previous reply.
    // Keep that ordering for local requests too whenever the host owns the port.
    wire local_request = local_address || busy;
    wire host_fire = host_cmd_valid_i && host_cmd_ready_o;
    wire push = host_fire && push_address && host_cmd_op_i == 8'd2 &&
                used != 4'd8 && !done && !fault;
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
                ISSUE: if (ctrl_cmd_ready_i)
                    state <= REPLY;
                REPLY: if (ctrl_rsp_valid_i) begin
                    if (ctrl_rsp_error_i != 0) finish(ctrl_rsp_error_i);
                    else case (reply_kind)
                        COMMAND: begin
                            if (seq_op == 8'd7) job_pending <= 1'b1;
                            state <= HEADER;
                        end
                        BLOCK_WRITE: begin
                            block_remaining <= block_remaining - 16'd1;
                            seq_addr <= seq_addr + 32'd4;
                            state <= block_remaining == 16'd1 ? HEADER : DATA;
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
