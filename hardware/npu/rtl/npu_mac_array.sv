`timescale 1ns/1ps
// Shared weight-stationary array for descriptor-driven Conv and FC.
//
// Each PE holds two weight registers. Every activation row carries a one-bit
// bank select that travels with the operand, so a new weight group can be
// loaded into the idle bank while the previous group is still in flight and
// the switch takes effect exactly when the first operand of the new group
// reaches each PE. Partial sums enter as zero; accumulation across K groups
// is done by the caller on the output side, so issues never wait on results.
//
// An issue at edge t is retired with out_valid LATENCY edges later, with all
// columns aligned to that issue.
//
// R1 wavefront enables: the issue accepted at edge E0 is captured by PE (r,c)
// exactly at edge E0+r+c, by row-skew stage d at E0+d and by column-c deskew
// stage d at E0+ROWS+c+d. Every operand, partial-sum, skew and deskew register
// therefore loads only on the edge its own issue passes (enable wave[j] for a
// load at E0+j: in_valid for j=0, valid_pipe[j-1] otherwise) and holds
// otherwise. A held register only carries data of a slot no consumer reads
// (no issue), so results and timing are bit-identical to an always-clocked
// array; synthesis maps the enables to clock gating (ASIC) or clock enables
// (FPGA). Weight registers keep their own load enable.
module npu_mac_array #(
    parameter ARRAY_ROWS = 8,
    parameter ARRAY_COLS = 8,
    parameter ACC_WIDTH = 11,
    parameter TAG_WIDTH = 1
) (
    input  wire                             clk,
    input  wire                             rst,
    // Weight load: one row per cycle into the selected bank.
    input  wire                             weight_we,
    input  wire                             weight_bank,
    input  wire [$clog2(ARRAY_ROWS)-1:0]    weight_row,
    input  wire [ARRAY_COLS*4-1:0]          weight_data,
    // Issue: one ARRAY_ROWS-element activation vector per cycle.
    input  wire                             in_valid,
    input  wire                             in_bank,
    input  wire [ARRAY_ROWS*4-1:0]          in_act,
    // Activation codes are signed INT4, or unsigned 0..15 (u4) when set.
    input  wire                             in_unsigned,
    input  wire [TAG_WIDTH-1:0]             in_tag,
    output wire                             out_valid,
    output wire                             out_bank,
    output wire [TAG_WIDTH-1:0]             out_tag,
    output wire [ARRAY_COLS*ACC_WIDTH-1:0]  out_psum
);
    localparam LATENCY = ARRAY_ROWS + ARRAY_COLS - 1;

    reg [LATENCY-1:0] valid_pipe;
    reg [LATENCY-1:0] bank_pipe;
    reg [TAG_WIDTH-1:0] tag_pipe [0:LATENCY-1];
    // Any issue in flight (pipeline control registers).
    wire active = in_valid || (|valid_pipe);
    // wave[j]: an issue is captured at this edge by registers j edges after issue.
    wire [LATENCY-1:0] wave = {valid_pipe[LATENCY-2:0], in_valid};
    integer t;
    always @(posedge clk) begin
        if (rst) begin
            valid_pipe <= {LATENCY{1'b0}};
            bank_pipe <= {LATENCY{1'b0}};
            for (t = 0; t < LATENCY; t = t + 1)
                tag_pipe[t] <= {TAG_WIDTH{1'b0}};
        end else if (active) begin
            valid_pipe <= {valid_pipe[LATENCY-2:0], in_valid};
            bank_pipe <= {bank_pipe[LATENCY-2:0], in_bank};
            tag_pipe[0] <= in_tag;
            for (t = 1; t < LATENCY; t = t + 1)
                tag_pipe[t] <= tag_pipe[t-1];
        end
    end
    assign out_valid = valid_pipe[LATENCY-1];
    assign out_bank = bank_pipe[LATENCY-1];
    assign out_tag = tag_pipe[LATENCY-1];

    // Row r is delayed r clocks so that its operand meets the partial sum
    // travelling down from row r-1. The bank select is skewed identically.
    // Operands travel as 5-bit signed values: u4 zero-extends, i4 sign-extends.
    wire [4:0] row_act [0:ARRAY_ROWS-1];
    wire row_sel [0:ARRAY_ROWS-1];
    genvar r, c;
    generate
        for (r = 0; r < ARRAY_ROWS; r = r + 1) begin : skew
            if (r == 0) begin : direct
                assign row_act[r] = {!in_unsigned && in_act[3], in_act[3:0]};
                assign row_sel[r] = in_bank;
            end else begin : delayed
                reg [4:0] act_delay [0:r-1];
                reg sel_delay [0:r-1];
                integer d;
                always @(posedge clk) begin
                    if (rst) begin
                        for (d = 0; d < r; d = d + 1) begin
                            act_delay[d] <= 5'd0;
                            sel_delay[d] <= 1'b0;
                        end
                    end else begin
                        if (wave[0]) begin
                            act_delay[0] <= {!in_unsigned && in_act[r*4+3], in_act[r*4 +: 4]};
                            sel_delay[0] <= in_bank;
                        end
                        for (d = 1; d < r; d = d + 1) if (wave[d]) begin
                            act_delay[d] <= act_delay[d-1];
                            sel_delay[d] <= sel_delay[d-1];
                        end
                    end
                end
                assign row_act[r] = act_delay[r-1];
                assign row_sel[r] = sel_delay[r-1];
            end
        end
    endgenerate

    wire [4:0] act_link [0:ARRAY_ROWS-1][0:ARRAY_COLS];
    wire sel_link [0:ARRAY_ROWS-1][0:ARRAY_COLS];
    wire [ACC_WIDTH-1:0] psum_link [0:ARRAY_ROWS][0:ARRAY_COLS-1];
    generate
        for (r = 0; r < ARRAY_ROWS; r = r + 1) begin : rows
            assign act_link[r][0] = row_act[r];
            assign sel_link[r][0] = row_sel[r];
            for (c = 0; c < ARRAY_COLS; c = c + 1) begin : cols
                reg signed [3:0] weight_bank0, weight_bank1;
                reg [4:0] act_q;
                reg sel_q;
                reg [ACC_WIDTH-1:0] psum_q;
                wire signed [3:0] weight_sel = sel_link[r][c] ? weight_bank1 : weight_bank0;
                // |u4 x i4| <= 120 and four rows <= 480 fit the 10-bit local sum.
                wire signed [8:0] product = $signed(act_link[r][c]) * weight_sel;
// This only selects a Vivado primitive. The ASIC-profile FPGA build
// uses the same arithmetic and sequential logic with or without it.
`ifdef NPU_MAP_MAC_TO_DSP
                (* use_dsp = "yes" *)
`elsif CHIPDESIGN_FPGA_MEM
                (* use_dsp = "yes" *)
`else
                (* use_dsp = "no" *)
`endif
                wire signed [ACC_WIDTH-1:0] mac =
                    $signed(psum_link[r][c]) + product;
                always @(posedge clk) begin
                    if (rst) begin
                        weight_bank0 <= 4'sd0;
                        weight_bank1 <= 4'sd0;
                        act_q <= 5'd0;
                        sel_q <= 1'b0;
                        psum_q <= {ACC_WIDTH{1'b0}};
                    end else begin
                        if (weight_we && weight_row == r && !weight_bank)
                            weight_bank0 <= weight_data[c*4 +: 4];
                        if (weight_we && weight_row == r && weight_bank)
                            weight_bank1 <= weight_data[c*4 +: 4];
                        if (wave[r+c]) begin
                            act_q <= act_link[r][c];
                            sel_q <= sel_link[r][c];
                            psum_q <= mac;
                        end
                    end
                end
                assign act_link[r][c+1] = act_q;
                assign sel_link[r][c+1] = sel_q;
                assign psum_link[r+1][c] = psum_q;
            end
        end
        for (c = 0; c < ARRAY_COLS; c = c + 1) begin : top_psum
            assign psum_link[0][c] = {ACC_WIDTH{1'b0}};
        end
        // Column c leaves the bottom c clocks after column 0. Delay early
        // columns so every output lane refers to the same issue.
        for (c = 0; c < ARRAY_COLS; c = c + 1) begin : deskew
            if (c == ARRAY_COLS-1) begin : direct
                assign out_psum[c*ACC_WIDTH +: ACC_WIDTH] = psum_link[ARRAY_ROWS][c];
            end else begin : delayed
                localparam DEPTH = ARRAY_COLS-1-c;
                reg [ACC_WIDTH-1:0] delay [0:DEPTH-1];
                integer d;
                always @(posedge clk) begin
                    if (rst) begin
                        for (d = 0; d < DEPTH; d = d + 1)
                            delay[d] <= {ACC_WIDTH{1'b0}};
                    end else begin
                        if (wave[ARRAY_ROWS+c]) delay[0] <= psum_link[ARRAY_ROWS][c];
                        for (d = 1; d < DEPTH; d = d + 1)
                            if (wave[ARRAY_ROWS+c+d]) delay[d] <= delay[d-1];
                    end
                end
                assign out_psum[c*ACC_WIDTH +: ACC_WIDTH] = delay[DEPTH-1];
            end
        end
    endgenerate
endmodule
