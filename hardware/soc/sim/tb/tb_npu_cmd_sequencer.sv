`timescale 1ns/1ps
module tb_npu_cmd_sequencer;
    reg clk = 0;
    always #10 clk = ~clk;
    reg rst_n = 0;
    reg valid = 0, response_ready = 0;
    reg [7:0] op;
    reg [31:0] address, data;
    wire ready, response_valid;
    wire [4:0] error;
    wire [31:0] response;
    wire cmd_valid, reply_ready;
    reg accept_command = 1, reply_valid = 0, running = 0, inject_fault = 0;
    reg [4:0] reply_error = 0;
    reg [31:0] reply_data = 0;
    wire [7:0] cmd_op;
    wire [31:0] cmd_address, cmd_data;
    integer writes = 0, polls = 0, starts = 0;
    localparam [31:0] ID = 32'h3f000, STATUS = 32'h3f004, CONTROL = 32'h3f008,
                      PUSH = 32'h40000, WAIT_WORD = 32'h02000000, END_WORD = 32'hff000000;

    npu_cmd_sequencer #(.INPUT_TIMEOUT_CYCLES(32)) dut (
        .clk_i(clk), .rst_ni(rst_n),
`ifdef CHIPDESIGN_FPGA_MEM
        .library_sealed_i(1'b1), .library_selected_i(1'b1), .library_tag_i(28'd1),
        .library_slots_i(5'd1), .library_slot_i(4'd0),
`endif
        .host_cmd_valid_i(valid), .host_cmd_ready_o(ready), .host_cmd_op_i(op),
        .host_cmd_addr_i(address), .host_cmd_data_i(data),
        .host_rsp_valid_o(response_valid), .host_rsp_ready_i(response_ready),
        .host_rsp_error_o(error), .host_rsp_data_o(response),
        .ctrl_cmd_valid_o(cmd_valid), .ctrl_cmd_ready_i(accept_command && !reply_valid),
        .ctrl_cmd_op_o(cmd_op), .ctrl_cmd_addr_o(cmd_address), .ctrl_cmd_data_o(cmd_data),
        .ctrl_rsp_valid_i(reply_valid), .ctrl_rsp_ready_o(reply_ready),
        .ctrl_rsp_error_i(reply_error), .ctrl_rsp_data_i(reply_data), .ctrl_running_i(running));

    always @(posedge clk) begin
        if (reply_valid && reply_ready) reply_valid <= 0;
        if (cmd_valid && accept_command && !reply_valid) begin
            reply_valid <= 1;
            reply_error <= 0;
            reply_data <= 0;
            case (cmd_op)
                1: case (cmd_address)
                    32'h0: reply_data <= 32'h00050000;
                    32'h4: begin
                        polls <= polls + 1;
                        if (polls % 3 == 2) begin
                            reply_data <= inject_fault ? 32'h40 : 32'h8;
                            running <= 0;
                        end else reply_data <= 32'h1;
                    end
                    32'h8: reply_data <= 32'd22;
                    default: reply_error <= 2;
                endcase
                2: begin
                    if (cmd_address !== 32'h10000 + 4*writes || cmd_data !== 32'h76543210 + writes)
                        $fatal(1, "unexpected block write %h=%h at index %0d", cmd_address, cmd_data, writes);
                    writes <= writes + 1;
                end
                7: begin
                    starts <= starts + 1;
                    running <= 1;
                end
                default: reply_error <= 1;
            endcase
        end
    end

    task automatic exchange(
        input [7:0] req_op, input [31:0] req_addr, req_data,
        input [4:0] expected_error, output [31:0] got
    );
        begin
            @(negedge clk);
            valid = 1;
            op = req_op;
            address = req_addr;
            data = req_data;
            @(posedge clk);
            while (!ready) @(posedge clk);
            @(negedge clk);
            valid = 0;
            while (!response_valid) @(negedge clk);
            got = response;
            if (error !== expected_error)
                $fatal(1, "op %0d @%h expected error %0d, got %0d", req_op, req_addr, expected_error, error);
            repeat (2) @(negedge clk);
            if (!response_valid || response !== got || error !== expected_error)
                $fatal(1, "response lost while host stalled");
            response_ready = 1;
            @(negedge clk);
            response_ready = 0;
        end
    endtask

    reg [31:0] result;
    task automatic put(input [31:0] value);
        exchange(2, PUSH, value, 0, result);
    endtask

    task automatic start_wait(input bit failing);
        begin
            inject_fault = failing;
            put(32'h01000007);
            put(0);
            put(0);
            put(WAIT_WORD);
            put(END_WORD);
            exchange(2, CONTROL, 1, 0, result);
        end
    endtask

    task automatic terminal(input bit failed, input [4:0] code, input [15:0] count);
        reg [31:0] status;
        begin
            exchange(1, STATUS, 0, 0, status);
            while (status[4]) exchange(1, STATUS, 0, 0, status);
            if (status !== {count, 3'd0, code, 1'b0, failed, !failed, 1'b0, 4'd8})
                $fatal(1, "unexpected terminal status %h", status);
            exchange(2, PUSH, END_WORD, 4, result);
            exchange(2, CONTROL, 2, 0, result);
        end
    endtask

    initial begin
        repeat (3) @(negedge clk);
        rst_n = 1;
        exchange(1, 0, 0, 0, result);
        if (result !== 32'h00050000) $fatal(1, "legacy bypass");
        exchange(1, ID, 0, 0, result);
        if (result !== 32'h53455101) $fatal(1, "sequencer identity");
        exchange(2, CONTROL, 1, 4, result);
        repeat (8) put(END_WORD);
        exchange(2, PUSH, END_WORD, 4, result);
        exchange(2, CONTROL, 2, 0, result);

        put(32'h03000002);
        put(32'h10000);
        put(32'h76543210);
        put(32'h76543211);
        put(END_WORD);
        exchange(2, CONTROL, 1, 0, result);
        terminal(0, 0, 5);
        if (writes != 2) $fatal(1, "block write count");

        start_wait(0);
        terminal(0, 0, 5);
        start_wait(1);
        terminal(1, 22, 4);
        if (starts != 2 || polls != 6) $fatal(1, "completion polling count");

        put(WAIT_WORD);
        exchange(2, CONTROL, 1, 0, result);
        terminal(1, 8, 1);
        put(32'h01000002);
        exchange(2, CONTROL, 1, 0, result);
        terminal(1, 10, 1);
        exchange(1, 0, 0, 0, result);
        if (result !== 32'h00050000) $fatal(1, "legacy bypass after recovery");
        put(32'h01000007);
        put(0);
        put(0);
        put(32'h01000008);
        exchange(2, CONTROL, 1, 0, result);
        terminal(1, 8, 4);
        if (starts != 3 || polls != 6) $fatal(1, "START without WAIT did not stop at ACK");
`ifdef CHIPDESIGN_FPGA_MEM
        // Hold the first START at the controller while the host attempts to
        // overwrite the script, insert FIFO commands, restart or clear it.
        running = 0;
        exchange(2, 32'h3f024, 123, 0, result);
        exchange(2, 32'h41000, 0, 0, result);
        exchange(2, 32'h3f028, 16, 0, result);
        put(END_WORD);
        exchange(2, 32'h3f02c, 123, 4, result);
        exchange(2, CONTROL, 2, 0, result);
        fork
            exchange(2, 32'h3f02c, 123, 0, result);
            begin
                wait (valid && ready && address == 32'h3f02c);
                @(posedge clk);
                @(negedge clk);
                accept_command = 0;
            end
        join
        exchange(2, 32'h3f024, 456, 4, result);
        exchange(2, PUSH, END_WORD, 4, result);
        exchange(2, 32'h3f02c, 123, 4, result);
        exchange(2, CONTROL, 2, 4, result);
        exchange(1, STATUS, 0, 0, result);
        if (result !== 32'h18 || !cmd_valid || cmd_op != 7) $fatal(1, "chain lost stalled START");
        accept_command = 1;
        terminal(1, 22, 0);
        if (starts != 4 || polls != 9) $fatal(1, "chain error polling count");
`endif
        $display("PASS npu_cmd_sequencer unit");
        $finish;
    end

    initial begin
        #100000;
        $fatal(1, "sequencer test timed out");
    end
endmodule
