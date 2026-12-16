`timescale 1ns/1ps
// Run from the repository root with a simulator in SystemVerilog mode.
// Sources: hardware/soc/rtl/control/npu_model_library.sv and this file.
// Define CHIPDESIGN_FPGA_MEM for the FPGA reference, or use
// CHIPDESIGN_ASIC_RESIDENT and add the RA1SHD_2048x32M8 functional model.
// For zero-delay ASIC RTL use the simulator's functional timing-check mode.
// Exercise every directory entry and every word in the resident library.
// The controller-side monitor is a protocol sink. Full model validation
// and activation transfers are covered by the system-level pin tests.
module tb_resident_library_banks;
    localparam [27:0] TAG = 28'h153207a;
    reg clk=0, reset_n=0, request=0;
    reg [31:0] address, value;
    wire ready, response, sealed, selected;
    wire [4:0] slots, status;
    wire [3:0] slot;
    wire [27:0] tag;
    wire valid, accept_reply;
    wire [7:0] op;
    wire [31:0] ctrl_address, ctrl_value;
    integer cycles=0;
    integer pending=0;
    wire accept = cycles%7!=3;
    wire reply = pending==1;
    always #10 clk = !clk;

`ifdef CHIPDESIGN_ASIC_RESIDENT
    wire dir_enable, dir_write;
    wire [6:0] dir_addr;
    wire [31:0] dir_data, dir_q;
    RA1SHD_2048x32M8 directory (
        .CLK(clk),.CEN(!dir_enable),.OEN(1'b0),.WEN({4{!dir_write}}),
        .A({4'b1000,dir_addr}),.D(dir_data),.Q(dir_q));
`endif
    npu_model_library dut (
`ifdef CHIPDESIGN_ASIC_RESIDENT
        .dir_enable_o(dir_enable),.dir_write_o(dir_write),
        .dir_addr_o(dir_addr),.dir_data_o(dir_data),.dir_data_i(dir_q),
`endif
        .clk_i(clk),.rst_ni(reset_n),.sealed_o(sealed),.selected_o(selected),
        .slots_o(slots),.tag_o(tag),.slot_o(slot),
        .cmd_valid_i(request),.cmd_ready_o(ready),.cmd_op_i(8'd2),
        .cmd_addr_i(address),.cmd_data_i(value),
        .rsp_valid_o(response),.rsp_ready_i(1'b1),.rsp_error_o(status),.rsp_data_o(),
        .ctrl_valid_o(valid),.ctrl_ready_i(accept),.ctrl_op_o(op),
        .ctrl_addr_o(ctrl_address),.ctrl_data_o(ctrl_value),
        .ctrl_valid_i(reply),.ctrl_ready_o(accept_reply),.ctrl_error_i(5'd0),.ctrl_data_i(32'd0));

    function automatic [31:0] payload(input integer offset);
        payload = 32'h95e17233 ^ (offset * 32'h34623ad1);
    endfunction
    function automatic integer header(input integer id);
        header = id<4 ? id*2048 : (id%3+1)*2048-8;
    endfunction
    function automatic integer body(input integer id);
        body = id<4 ? id*2048+16 : ((id+1)%3+1)*2048-4;
    endfunction
    function automatic integer length(input integer id);
        length = id<4 ? 2048 : 40+id;
    endfunction
    function automatic [31:0] field(input integer id, input integer index);
        case (index)
            0: field=4*length(id);
            1: field=1;
            7: field=header(id) | body(id)<<16;
            default: field=32'h1a2b3c4d ^ (id<<20) ^ (index<<16) ^ id ^ index;
        endcase
    endfunction
    task automatic host_write(input [31:0] a, input [31:0] d, input [4:0] expected);
        begin
            @(negedge clk);
            while (!ready) @(negedge clk);
            address=a;
            value=d;
            request=1;
            @(negedge clk);
            request=0;
            while (!response) @(negedge clk);
            if (status!==expected) $fatal(1,"Host write %h returned %0d, expected %0d", a,status,expected);
        end
    endtask

    integer id, i, n, x, offset;
    reg [7:0] golden_op;
    reg [31:0] golden_a, golden_d;
    integer verified=0;
    always @(posedge clk) begin
        cycles <= cycles+1;
        if (cycles>300000) $fatal(1,"Timeout");
        if (valid && accept) begin
            if (pending!=0) $fatal(1,"Multiple outstanding requests");
            pending <= 1 + cycles%3;
            golden_op = 2;
            golden_a = 0;
            golden_d = 0;
            if (n==0) golden_op=3;
            else if (n<=6) begin
                golden_a = 'h10+4*(n-1);
                golden_d = field(id,n-1);
            end else if (n==7) begin
                golden_a = 'h64;
                golden_d = field(id,6) & 32'hffff;
            end else if (n==8) begin
                golden_a = 'h78;
                golden_d = field(id,6)>>16;
            end else if (n==9+length(id)) golden_op=4;
            else begin
                x=n-9;
                offset=x<16 ? header(id)+x : body(id)+x-16;
                golden_a = 'h10000+4*x;
                golden_d = payload(offset);
                verified=verified+1;
            end
            if ({op,ctrl_address,ctrl_value}!=={golden_op,golden_a,golden_d})
                $fatal(1,"Slot %0d cmd %0d received %h/%h/%h expected %h/%h/%h",
                       id,n,op,ctrl_address,ctrl_value,golden_op,golden_a,golden_d);
            n=n+1;
        end else if (pending>1 || (reply && accept_reply)) pending<=pending-1;
    end

    initial begin
        repeat (4) @(negedge clk);
        reset_n=1;
        host_write('h3f014,{4'd0,TAG},0);
        for (i=0;i<8192;i=i+1) host_write('h50000+4*i,payload(i),0);
        host_write('h50000,0,6);
        for (i=0;i<128;i=i+1) host_write('h58000+4*i,field(i/8,i%8),0);
        host_write('h58000,0,6);
        host_write('h3f018,(16<<16)|8192,0);
        if (!sealed || slots!==16 || tag!==TAG) $fatal(1,"Bad seal");
        host_write('h3f01c,0,5);
        for (id=0;id<16;id=id+1) begin
            n=0;
            host_write('h3f01c,{TAG,id[3:0]},0);
            if (n!==length(id)+10 || !selected || slot!==id[3:0]) $fatal(1,"Bad slot %0d",id);
        end
        // Includes deterministic controller backpressure. The FPGA reference
        // establishes the same cycle count for every transfer in this test.
        if (cycles!=71810) $fatal(1,"Unexpected command latency: %0d cycles", cycles);
        if (verified!=8786) $fatal(1,"Unexpected number of replay words: %0d", verified);
        $display("PASS 16 slots, 8192 image words, 128 directory words, %0d checked replay data words, %0d cycles",verified,cycles);
        $finish;
    end
endmodule
