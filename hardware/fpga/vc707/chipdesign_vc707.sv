`timescale 1ns/1ps

module chipdesign_vc707 (
    input wire pcie_refclk_p, pcie_refclk_n, pcie_reset_n,
    input wire sys_clock_clk_p, sys_clock_clk_n,
    input wire [7:0] pcie_mgt_rxp, pcie_mgt_rxn,
    output wire [7:0] pcie_mgt_txp, pcie_mgt_txn
);
    wire pcie_refclk, npu_clk, npu_reset_n;
    wire [31:0] awaddr, wdata, araddr, rdata;
    wire [3:0] wstrb;
    wire [1:0] bresp, rresp;
    wire awvalid, wvalid, bready, arvalid, rready;
    wire awready, wready, bvalid, arready, rvalid;

    wire dma_clk, dma_en, copy_en, copy_we;
    wire [15:0] dma_addr, dma_we;
    wire [127:0] dma_din, dma_dout;
    wire [13:0] copy_word;
    wire [31:0] copy_to_ram, copy_from_ram;

    xdma_staging_ram staging (
        .dma_clk(dma_clk), .dma_en(dma_en), .dma_addr(dma_addr),
        .dma_we(dma_we), .dma_din(dma_din), .dma_dout(dma_dout),
        .copy_clk(npu_clk), .copy_en(copy_en), .copy_we(copy_we),
        .copy_word(copy_word), .copy_din(copy_to_ram), .copy_dout(copy_from_ram)
    );

    IBUFDS_GTE2 refclk_ibuf (
        .I(pcie_refclk_p), .IB(pcie_refclk_n), .CEB(1'b0), .O(pcie_refclk), .ODIV2()
    );

    pcie_shell shell (
        .pcie_refclk(pcie_refclk), .pcie_reset_n(pcie_reset_n),
        .pcie_mgt_rxp(pcie_mgt_rxp), .pcie_mgt_rxn(pcie_mgt_rxn),
        .pcie_mgt_txp(pcie_mgt_txp), .pcie_mgt_txn(pcie_mgt_txn),
        .sys_clock_clk_p(sys_clock_clk_p), .sys_clock_clk_n(sys_clock_clk_n),
        .npu_clk(npu_clk), .npu_reset_n(npu_reset_n),
        .dma_bram_addr(dma_addr), .dma_bram_clk(dma_clk), .dma_bram_en(dma_en),
        .dma_bram_we(dma_we), .dma_bram_din(dma_din), .dma_bram_dout(dma_dout), .dma_bram_rst(),
        .mailbox_awaddr(awaddr), .mailbox_awprot(),
        .mailbox_awvalid(awvalid), .mailbox_awready(awready),
        .mailbox_wdata(wdata), .mailbox_wstrb(wstrb),
        .mailbox_wvalid(wvalid), .mailbox_wready(wready),
        .mailbox_bresp(bresp), .mailbox_bvalid(bvalid), .mailbox_bready(bready),
        .mailbox_araddr(araddr), .mailbox_arprot(),
        .mailbox_arvalid(arvalid), .mailbox_arready(arready),
        .mailbox_rdata(rdata), .mailbox_rresp(rresp),
        .mailbox_rvalid(rvalid), .mailbox_rready(rready)
    );

    npu_pcie_mailbox #(.ENABLE_DMA(1)) command_mailbox (
        .clk(npu_clk), .rst_n(npu_reset_n),
        .s_axi_awaddr(awaddr), .s_axi_awvalid(awvalid), .s_axi_awready(awready),
        .s_axi_wdata(wdata), .s_axi_wstrb(wstrb), .s_axi_wvalid(wvalid), .s_axi_wready(wready),
        .s_axi_bresp(bresp), .s_axi_bvalid(bvalid), .s_axi_bready(bready),
        .s_axi_araddr(araddr), .s_axi_arvalid(arvalid), .s_axi_arready(arready),
        .s_axi_rdata(rdata), .s_axi_rresp(rresp), .s_axi_rvalid(rvalid), .s_axi_rready(rready),
        .copy_en(copy_en), .copy_we(copy_we), .copy_word(copy_word),
        .copy_din(copy_from_ram), .copy_dout(copy_to_ram)
    );
endmodule
