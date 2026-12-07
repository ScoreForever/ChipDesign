`timescale 1ns/1ps

// One 64 KiB staging window at 0xc0000000. The host waits for each DMA or
// mailbox bulk operation to complete before the other port accesses its data.
module xdma_staging_ram (
    input wire dma_clk, dma_en,
    input wire [15:0] dma_addr,
    input wire [15:0] dma_we,
    input wire [127:0] dma_din,
    output wire [127:0] dma_dout,
    input wire copy_clk, copy_en, copy_we,
    input wire [13:0] copy_word,
    input wire [31:0] copy_din,
    output wire [31:0] copy_dout
);
    wire [127:0] copy_line;
    reg [1:0] read_lane;
    always @(posedge copy_clk)
        if (copy_en) read_lane <= copy_word[1:0];

    assign copy_dout = copy_line[32 * read_lane +: 32];

    for (genvar byte_lane = 0; byte_lane < 16; byte_lane = byte_lane + 1) begin: lane
        (* ram_style = "block" *) reg [7:0] memory [0:4095];
        reg [7:0] dma_data, copy_data;
        localparam [1:0] WORD_LANE = byte_lane / 4;
        always @(posedge dma_clk) begin
            if (dma_en) begin
                if (dma_we[byte_lane])
                    memory[dma_addr[15:4]] <= dma_din[8 * byte_lane +: 8];
                dma_data <= memory[dma_addr[15:4]];
            end
        end
        always @(posedge copy_clk) begin
            if (copy_en) begin
                if (copy_we && copy_word[1:0] == WORD_LANE)
                    memory[copy_word[13:2]] <= copy_din[8 * (byte_lane % 4) +: 8];
                copy_data <= memory[copy_word[13:2]];
            end
        end
        assign dma_dout[8 * byte_lane +: 8] = dma_data;
        assign copy_line[8 * byte_lane +: 8] = copy_data;
    end
endmodule
