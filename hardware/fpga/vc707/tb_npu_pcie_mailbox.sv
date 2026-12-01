`timescale 1ns/1ps

// Replay command traces emitted by run_program_regression.py over AXI4-Lite.
module tb_npu_pcie_mailbox #(parameter ENABLE_DMA = 0);
    reg clk = 0;
    always #10 clk = ~clk;
    reg rst_n = 0;
    reg [31:0] awaddr, wdata, araddr;
    reg [3:0] wstrb = 4'hf;
    reg awvalid = 0, wvalid = 0, bready = 0, arvalid = 0, rready = 0;
    wire awready, wready, bvalid, arready, rvalid;
    wire [1:0] bresp, rresp;
    wire [31:0] rdata;
    reg dma_clk = 0;
    always #4 dma_clk = ~dma_clk;
    reg dma_en = 0;
    reg [15:0] dma_addr, dma_we = 0;
    reg [127:0] dma_din;
    wire [127:0] dma_dout;
    wire copy_en, copy_we;
    wire [13:0] copy_word;
    wire [31:0] copy_din, copy_dout;
    generate if (ENABLE_DMA) begin
        xdma_staging_ram staging (
            .dma_clk(dma_clk), .dma_en(dma_en), .dma_addr(dma_addr),
            .dma_we(dma_we), .dma_din(dma_din), .dma_dout(dma_dout),
            .copy_clk(clk), .copy_en(copy_en), .copy_we(copy_we),
            .copy_word(copy_word), .copy_din(copy_dout), .copy_dout(copy_din)
        );
    end else begin
        assign copy_din = 32'b0;
    end endgenerate

    npu_pcie_mailbox #(.ENABLE_DMA(ENABLE_DMA)) dut (
        .clk(clk), .rst_n(rst_n),
        .s_axi_awaddr(awaddr), .s_axi_awvalid(awvalid), .s_axi_awready(awready),
        .s_axi_wdata(wdata), .s_axi_wstrb(wstrb), .s_axi_wvalid(wvalid), .s_axi_wready(wready),
        .s_axi_bresp(bresp), .s_axi_bvalid(bvalid), .s_axi_bready(bready),
        .s_axi_araddr(araddr), .s_axi_arvalid(arvalid), .s_axi_arready(arready),
        .s_axi_rdata(rdata), .s_axi_rresp(rresp), .s_axi_rvalid(rvalid), .s_axi_rready(rready),
        .copy_en(copy_en), .copy_we(copy_we), .copy_word(copy_word),
        .copy_din(copy_din), .copy_dout(copy_dout)
    );

    task automatic set_address(input [31:0] offset);
        awaddr = offset;
        awvalid = 1;
        do @(posedge clk); while (!awready);
        @(negedge clk); awvalid = 0;
    endtask

    task automatic set_data(input [31:0] value);
        wdata = value;
        wvalid = 1;
        do @(posedge clk); while (!wready);
        @(negedge clk); wvalid = 0;
    endtask

    integer writes = 0;
    task automatic write_register(input [31:0] offset, value, input [1:0] expected_response = 0);
        if (writes % 2 == 0) begin
            set_address(offset);
            repeat (2) @(negedge clk);
            set_data(value);
        end else begin
            set_data(value);
            repeat (2) @(negedge clk);
            set_address(offset);
        end
        while (!bvalid) @(negedge clk);
        repeat (2) begin
            @(negedge clk);
            if (!bvalid || bresp !== expected_response) $fatal(1, "B channel changed under stall at %h", offset);
        end
        bready = 1;
        @(negedge clk); bready = 0;
        writes = writes + 1;
    endtask

    task automatic read_register(input [31:0] offset, output [31:0] value);
        araddr = offset;
        arvalid = 1;
        do @(posedge clk); while (!arready);
        @(negedge clk); arvalid = 0;
        while (!rvalid) @(negedge clk);
        value = rdata;
        repeat (2) begin
            @(negedge clk);
            if (!rvalid || rresp !== 0 || rdata !== value) $fatal(1, "R channel changed under stall at %h", offset);
        end
        rready = 1;
        @(negedge clk); rready = 0;
    endtask

    integer commands = 0, polls, parsed, file_handle;
    reg [7:0] op;
    reg [31:0] address, operand, mask, expected, value, status;
    reg [4:0] expected_error;
    reg previous_phase;
    string trace_path;
    initial begin
        if (!$value$plusargs("TRACE=%s", trace_path)) $fatal(1, "TRACE path required");
        file_handle = $fopen(trace_path, "r");
        if (!file_handle) $fatal(1, "Can't read trace");
        repeat (5) @(negedge clk);
        rst_n = 1;
        repeat (5) @(negedge clk);
        read_register('h00, value);
        if (value !== 32'h43445031) $fatal(1, "Unexpected PCIe mailbox signature");
        read_register('h18, value);
        if (value !== (ENABLE_DMA ? 32'h444d4131 : 32'b0)) $fatal(1, "Unexpected DMA capability");
        write_register('h00, 0, 2'b10);
        wstrb = 4'h1;
        write_register('h04, 0, 2'b10);
        wstrb = 4'hf;
        while (!$feof(file_handle)) begin
            parsed = $fscanf(file_handle, "%h %h %h %h %h %h\n", op, address, operand, expected_error, mask, expected);
            if (parsed != 6) $fatal(1, "Malformed trace");
            case (op)
                'hf0: begin
                    polls = 0;
                    while (!dut.npu.irq_o) begin
                        @(negedge clk);
                        polls = polls + 1;
                        if (polls > 2000000) $fatal(1, "Inference timed out");
                    end
                end
                'hf1: repeat (operand) @(negedge clk);
                'hf2: ;
                'hf3, 'hf4: begin
                    if (!ENABLE_DMA) $fatal(1, "DMA trace requires ENABLE_DMA");
                    @(negedge dma_clk);
                    dma_addr = address[15:0];
                    dma_en = 1;
                    dma_we = op == 'hf3 ? (16'hf << (4 * address[3:2])) : 16'b0;
                    dma_din = {4{operand}};
                    @(negedge dma_clk);
                    dma_en = 0;
                    if (op == 'hf4 && (dma_dout[32 * address[3:2] +: 32] & mask) !== (expected & mask))
                        $fatal(1, "DMA read mismatch at staging offset %h", address);
                    @(negedge clk);
                end
                default: begin
                    if (op == 'h80) op = 2;
                    if (op == 'h81) op = 1;
                    if (op == 'he0) op = 'h80;
                    if (op == 'he1) op = 'h81;
                    read_register('h10, status);
                    previous_phase = status[2];
                    write_register('h04, address);
                    write_register('h08, operand);
                    write_register('h0c, {24'b0, op});
                    polls = 0;
                    do begin
                        read_register('h10, status);
                        polls = polls + 1;
                        if (polls > 2000000) $fatal(1, "Mailbox timed out");
                    end while (status[1:0] !== 2'b10 || status[2] === previous_phase);
                    read_register('h14, value);
                    if (status[12:8] !== expected_error || (value & mask) !== (expected & mask))
                        $fatal(1, "Command %0d op=%h addr=%h error=%d expected=%d value=%h expected=%h",
                            commands, op, address, status[12:8], expected_error, value, expected);
                    commands = commands + 1;
                end
            endcase
        end
        $fclose(file_handle);
        if (commands == 0) $fatal(1, "No commands verified");
        $display("PASS AXI4-Lite mailbox, %0d NPU commands", commands);
        $finish;
    end
    initial begin
        #200000000;
        $fatal(1, "AXI4-Lite test watchdog expired");
    end
endmodule
