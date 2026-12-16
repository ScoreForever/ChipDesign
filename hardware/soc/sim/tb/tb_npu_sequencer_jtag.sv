`timescale 1ns/1ps
// Public-pin regression for both RTL and an SDF-annotated my_soc_top.
module tb_npu_sequencer_jtag;
    localparam [31:0] STATUS_ADDR = 32'h0003f004;
    localparam [31:0] PUSH_ADDR = 32'h00040000;

    reg clk = 0, rst_n = 0;
    always #10 clk = ~clk;
    reg tck = 1, tms = 1, tdi = 0;
    wire tdo, irq;
    my_soc_top dut(.clk_i(clk), .rst_ni(rst_n), .tck_i(tck), .tms_i(tms),
                   .td_i(tdi), .td_o(tdo), .irq_o(irq));

    real tck_ns = 1000;
    integer ticks = 0, commands = 0, stream_words = 0;
    reg dummy;
    reg [4:0] selected_ir = 0;

    task automatic tick(input reg mode, input reg tdi_bit, output reg tdo_bit);
        begin
            tms = mode; tdi = tdi_bit;
            #(tck_ns * 3 / 16); tck = 0;
            #(tck_ns * 9 / 16); tdo_bit = tdo; tck = 1;
            #(tck_ns * 4 / 16); ticks = ticks + 1;
        end
    endtask

    task automatic select_ir(input [4:0] selection);
        integer bit_index;
        begin
            if (selected_ir != selection) begin
                tick(1,0,dummy); tick(1,0,dummy); tick(0,0,dummy); tick(0,0,dummy);
                for (bit_index = 0; bit_index < 5; bit_index = bit_index + 1)
                    tick(bit_index == 4, selection[bit_index], dummy);
                tick(1,0,dummy); tick(0,0,dummy);
                selected_ir = selection;
            end
        end
    endtask

    task automatic scan72(input [71:0] tx, output reg [71:0] rx);
        integer bit_index;
        reg tapped;
        begin
            tick(1,0,dummy); tick(0,0,dummy); tick(0,0,dummy);
            for (bit_index = 0; bit_index < 72; bit_index = bit_index + 1) begin
                tick(bit_index == 71, tx[bit_index], tapped);
                rx[bit_index] = tapped;
            end
            tick(1,0,dummy); tick(0,0,dummy);
        end
    endtask

    task automatic poll(output reg [71:0] reply);
        integer attempts;
        begin
            select_ir(5'h12);
            scan72(0, reply);
            attempts = 1;
            while ((reply[71:70] !== 2'b10) && attempts < 80) begin
                scan72(0, reply);
                attempts = attempts + 1;
            end
            if (reply[71:70] !== 2'b10 || reply[69] !== 1'b0)
                $fatal(1, "JTAG reply timeout or burst fault: %h", reply);
        end
    endtask

    task automatic exchange(input [7:0] op, input [31:0] addr, input [31:0] data,
                            input [4:0] error_code, output reg [31:0] value);
        reg [71:0] reply;
        begin
            select_ir(5'h12);
            scan72({op, addr, data}, reply);
            poll(reply);
            if (reply[68:64] !== error_code || reply[63:32] !== addr)
                $fatal(1, "command %0d op=%h addr=%h rep=%h expected error=%0d",
                       commands, op, addr, reply, error_code);
            value = reply[31:0];
            commands = commands + 1;
        end
    endtask

    task automatic check(input [31:0] value, input [31:0] mask, input [31:0] expected);
        begin
            if ((value & mask) !== (expected & mask))
                $fatal(1, "command %0d actual=%h expected=%h mask=%h", commands, value, expected, mask);
        end
    endtask

    task automatic wait_terminal(output reg [31:0] value);
        integer attempts;
        begin
            exchange(1, STATUS_ADDR, 0, 0, value);
            attempts = 1;
            while ((value[6:5] === 2'b00) && attempts < 80) begin
                exchange(1, STATUS_ADDR, 0, 0, value);
                attempts = attempts + 1;
            end
            if (value[4] !== 1'b0 || (value[6:5] !== 2'b01 && value[6:5] !== 2'b10))
                $fatal(1, "sequencer failed to reach a terminal state: %h", value);
        end
    endtask

    // The first regular write seeds the incrementing address for IR=15h.
    // Only the command FIFO needs a credit check before each group.
    task automatic stream_group(input integer file_handle, input [31:0] base, input integer count);
        integer index, bit_index, attempts, rc;
        reg [31:0] value, word;
        reg [71:0] reply;
        begin
            if (count < 1 || count > 2048) $fatal(1, "bad group size %0d", count);
            if (base == PUSH_ADDR) begin
                if (count > 8) $fatal(1, "bad FIFO group size %0d", count);
                exchange(1, STATUS_ADDR, 0, 0, value);
                attempts = 1;
                while (value[3:0] < count && value[6:5] === 2'b00 && attempts < 80) begin
                    exchange(1, STATUS_ADDR, 0, 0, value);
                    attempts = attempts + 1;
                end
                if (value[6:5] !== 2'b00 || (^value[3:0]) === 1'bx || value[3:0] < count)
                    $fatal(1, "no credit for %0d words, status=%h", count, value);
            end
            rc = $fscanf(file_handle, "%h\n", word);
            if (rc != 1) $fatal(1, "missing first word of stream group");
            exchange(2, base, word, 0, value);
            if (count > 1) begin
                select_ir(5'h15);
                tick(1,0,dummy); tick(0,0,dummy); tick(0,0,dummy);
                for (index = 1; index < count; index = index + 1) begin
                    rc = $fscanf(file_handle, "%h\n", word);
                    if (rc != 1) $fatal(1, "missing stream word %0d", index);
                    for (bit_index = 0; bit_index < 32; bit_index = bit_index + 1)
                        tick(index == count-1 && bit_index == 31, word[bit_index], dummy);
                end
                tick(1,0,dummy); tick(0,0,dummy);
                poll(reply);
                if (reply[68:64] !== 0 || reply[63:32] !== base + (count-1)*4)
                    $fatal(1, "stream tail failed: %h", reply);
                stream_words = stream_words + count - 1;
            end
        end
    endtask

    task automatic reset_pins;
        begin
            #1; rst_n = 1; #1; rst_n = 0;
            repeat (5) @(negedge clk);
            rst_n = 1;
            repeat (5) @(negedge clk);
            selected_ir = 0;
            repeat (6) tick(1,0,dummy);
            tick(0,0,dummy);
        end
    endtask

    initial begin : stimulus
        string path;
        integer fd, rc;
        reg [7:0] op;
        reg [31:0] addr, data, expected, mask, value;
        reg [4:0] error_code;
        if (!$value$plusargs("TRACE=%s", path)) $fatal(1, "TRACE required");
        if ($value$plusargs("TCK_NS=%f", tck_ns)) $display("TCK period %0.1f ns", tck_ns);
        fd = $fopen(path, "r");
        if (!fd) $fatal(1, "cannot open trace %s", path);
        reset_pins();
        while (!$feof(fd)) begin
            rc = $fscanf(fd, "%h %h %h %h %h %h\n", op, addr, data, error_code, mask, expected);
            if (rc != 6) $fatal(1, "malformed trace after command %0d", commands);
            case (op)
                8'hf0: begin
                    wait_terminal(value);
                    check(value, mask, expected);
                end
                8'hf1: repeat(data) @(negedge clk);
                8'hf2: $display("SEQ phase=%0d commands=%0d fast_words=%0d ticks=%0d",
                                data, commands, stream_words, ticks);
                8'hf3: stream_group(fd, PUSH_ADDR, data);
                8'hf4: reset_pins();
                8'hf5: stream_group(fd, addr, data);
                default: begin
                    exchange(op, addr, data, error_code, value);
                    check(value, mask, expected);
                end
            endcase
        end
        $fclose(fd);
        $display("PASS sequencer JTAG commands=%0d fast_words=%0d ticks=%0d sim_ns=%0d",
                 commands, stream_words, ticks, $time);
        $finish;
    end
    initial begin
        #2000000000;
        $fatal(1, "global timeout");
    end
endmodule
