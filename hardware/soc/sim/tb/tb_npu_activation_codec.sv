`timescale 1ns/1ps
// Four-state test of the fixed profile, with backpressure on both interfaces.
// The raw activation is four repetitions of 10 00 01 00 02 00 00 00 (hex).
module tb_npu_activation_codec #(
    parameter bit ENABLE_PACK = 1'b1
);
    reg clk = 0, rst_n = 0;
    always #10 clk = ~clk;
    reg valid = 0, take = 0;
    reg [7:0] op;
    reg [31:0] addr, data;
    wire ready, reply_valid, issue, ack;
    wire [4:0] error;
    wire [31:0] value, req_addr, req_data;
    wire [7:0] req_op;
    reg pending = 0;
    reg [31:0] read_data;
    integer tick = 0, writes = 0, reads = 0;
    wire accept = !pending && tick%7==3;
    wire response = pending && tick%5==2;
    npu_activation_codec #(.ENABLE_PACK(ENABLE_PACK)) dut (
        .clk_i(clk), .rst_ni(rst_n),
        .cmd_valid_i(valid), .cmd_ready_o(ready), .cmd_op_i(op),
        .cmd_addr_i(addr), .cmd_data_i(data), .rsp_valid_o(reply_valid),
        .rsp_ready_i(take), .rsp_error_o(error), .rsp_data_o(value),
        .ctrl_valid_o(issue), .ctrl_ready_i(accept), .ctrl_op_o(req_op),
        .ctrl_addr_o(req_addr), .ctrl_data_o(req_data), .ctrl_valid_i(response),
        .ctrl_ready_o(ack), .ctrl_error_i(5'd0), .ctrl_data_i(read_data));

    always @(posedge clk) begin
        tick <= tick+1;
        if (issue && accept) begin
            pending <= 1;
            read_data <= 0;
            case (req_op)
                2: begin
                    if (req_addr !== 32'h20080+4*writes ||
                        req_data !== (writes%2==0 ? 32'h00010010 : 32'h00000002))
                        $fatal(1, "bad decoded word %0d at %h: %h", writes, req_addr, req_data);
                    writes <= writes+1;
                end
                1: begin
                    if (req_addr !== 32'h20080+4*reads) $fatal(1, "wrong SRAM read address");
                    read_data <= reads%2==0 ? 32'h00010010 : 32'h00000002;
                    reads <= reads+1;
                end
                5,6: ;
                default: $fatal(1, "unexpected forwarded request");
            endcase
        end
        if (response && ack) pending <= 0;
    end

    task automatic send(input [7:0] kind, input [31:0] a, x, expected);
        begin
            @(negedge clk);
            valid = 1; op = kind; addr = a; data = x;
            @(posedge clk);
            while (!ready) @(posedge clk);
            @(negedge clk);
            valid = 0; addr = 'x; data = 'x; op = 'x;
            while (!reply_valid) @(negedge clk);
            // Locally generated replies must remain stable while stalled.
            if (kind==1 || kind==2) repeat (4) begin
                if (!reply_valid || error !== 0 || value !== expected)
                    $fatal(1, "reply @%h expected %h got %h, err %0d", a, expected, value, error);
                @(negedge clk);
            end
            take = 1;
            @(negedge clk);
            take = 0;
        end
    endtask

    initial begin
        repeat (3) @(negedge clk);
        rst_n = 1;
        send(1,'h3f034,0,ENABLE_PACK ? 'h41430101 : 'h41430100);
        send(5,0,0,0);
        send(2,'h3f038,'h00200080,0);
        send(2,'h60000,'h1828f474,0);
        send(2,'h60004,'h47441492,0);
        send(2,'h60008,'h4921828f,0);
        send(2,'h6000c,'h28f47441,0);
        send(2,'h60010,'h44149218,0);
        send(2,'h60014,'h21828f47,0);
        send(2,'h60018,'h00004149,0);
        send(6,0,0,0);
        if (ENABLE_PACK) begin
            send(2,'h3f03c,'h00200080,16);
            send(1,'h64000,0,'h97beee05);
            send(1,'h64004,0,'hbdf53d11);
            send(1,'h64008,0,'h32f7ddc0);
            send(1,'h6400c,0,'h03bea7a2);
            if (writes!=8 || reads!=8) $fatal(1, "incorrect word count");
        end else begin
            send(2,'h3f03c,'h00200080,0);
            if (writes!=8 || reads!=0) $fatal(1, "incorrect unpack-only word count");
        end
        $display("PASS npu_activation_codec ENABLE_PACK=%0d", ENABLE_PACK);
        $finish;
    end

    initial begin
        #100000;
        $fatal(1, "codec timeout");
    end
endmodule
