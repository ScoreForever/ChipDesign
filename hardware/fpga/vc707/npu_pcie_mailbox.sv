`timescale 1ns/1ps

// Single in-flight ABI command or staged block behind the XDMA user BAR.
module npu_pcie_mailbox #(parameter ENABLE_DMA = 0) (
    input wire clk, rst_n,
    input wire [31:0] s_axi_awaddr, s_axi_wdata, s_axi_araddr,
    input wire [3:0] s_axi_wstrb,
    input wire s_axi_awvalid, s_axi_wvalid, s_axi_bready,
    input wire s_axi_arvalid, s_axi_rready,
    output wire s_axi_awready, s_axi_wready, s_axi_arready,
    output reg s_axi_bvalid, s_axi_rvalid,
    output reg [1:0] s_axi_bresp, s_axi_rresp,
    output reg [31:0] s_axi_rdata,
    output wire copy_en, copy_we,
    output reg [13:0] copy_word,
    input wire [31:0] copy_din,
    output wire [31:0] copy_dout
);
    localparam [31:0] MAGIC = 32'h43445031; // CDP1
    localparam [31:0] REG_ID = 'h00, REG_ADDR = 'h04, REG_DATA = 'h08,
                      REG_OP = 'h0c, REG_STATUS = 'h10, REG_RESULT = 'h14,
                      REG_CAPS = 'h18;
    localparam [31:0] DMA_V1 = 32'h444d4131; // DMA1
    localparam [7:0] BULK_WRITE = 8'h80, BULK_READ = 8'h81;

    reg address_valid, data_valid;
    reg [31:0] write_address, write_data;
    reg [3:0] write_strobe;
    reg [31:0] command_address, command_data, result;
    reg [7:0] command_op;
    reg [4:0] result_error;
    reg command_valid, awaiting_response, result_valid, completion_phase;
    wire command_ready, response_valid;
    wire [4:0] response_error;
    wire [31:0] response_data;
    reg bulk_active, bulk_fetch, bulk_load;
    reg [12:0] bulk_remaining;
    wire busy = command_valid || awaiting_response || bulk_active;
    wire [31:0] bulk_end = command_address + (command_data << 2);
    wire bulk_activation = command_address >= 'h20000 && command_address < 'h24000
                           && bulk_end <= 'h24000;
    // Plain model image, or the Rice-coded image stream (feature bit 1).
    wire bulk_model = (command_address >= 'h10000 && command_address < 'h12000
                       && bulk_end <= 'h12000)
                   || (command_address >= 'h30000 && command_address < 'h34000
                       && bulk_end <= 'h34000);

    assign copy_we = bulk_active && command_op == 1 && awaiting_response
                     && response_valid && response_error == 0;
    assign copy_en = bulk_fetch || copy_we;
    assign copy_dout = response_data;

    assign s_axi_awready = !address_valid && !s_axi_bvalid;
    assign s_axi_wready = !data_valid && !s_axi_bvalid;
    assign s_axi_arready = !s_axi_rvalid;

    always @(posedge clk) begin
        if (!rst_n) begin
            address_valid <= 0;
            data_valid <= 0;
            write_address <= 0;
            write_data <= 0;
            write_strobe <= 0;
            s_axi_bvalid <= 0;
            s_axi_bresp <= 0;
            s_axi_rvalid <= 0;
            s_axi_rresp <= 0;
            s_axi_rdata <= 0;
            command_address <= 0;
            command_data <= 0;
            command_op <= 0;
            command_valid <= 0;
            awaiting_response <= 0;
            result_valid <= 0;
            completion_phase <= 0;
            result_error <= 0;
            result <= 0;
            bulk_active <= 0;
            bulk_fetch <= 0;
            bulk_load <= 0;
            bulk_remaining <= 0;
            copy_word <= 0;
        end else begin
            if (s_axi_awvalid && s_axi_awready) begin
                write_address <= s_axi_awaddr;
                address_valid <= 1;
            end
            if (s_axi_wvalid && s_axi_wready) begin
                write_data <= s_axi_wdata;
                write_strobe <= s_axi_wstrb;
                data_valid <= 1;
            end
            if (s_axi_bvalid && s_axi_bready) s_axi_bvalid <= 0;
            if (address_valid && data_valid && !s_axi_bvalid) begin
                address_valid <= 0;
                data_valid <= 0;
                s_axi_bvalid <= 1;
                s_axi_bresp <= 0;
                if (busy || write_strobe != 4'hf) begin
                    s_axi_bresp <= 2'b10;
                end else begin
                    case (write_address)
                        REG_ADDR: command_address <= write_data;
                        REG_DATA: command_data <= write_data;
                        REG_OP: begin
                            result_valid <= 0;
                            if (ENABLE_DMA && (write_data[7:0] == BULK_WRITE || write_data[7:0] == BULK_READ)) begin
                                if (command_address[1:0] != 0 || command_data == 0 || command_data > 4096
                                    || !(bulk_activation || (write_data[7:0] == BULK_WRITE && bulk_model))) begin
                                    result_valid <= 1;
                                    completion_phase <= !completion_phase;
                                    result_error <= 8;
                                    result <= 0;
                                end else begin
                                    bulk_active <= 1;
                                    bulk_remaining <= command_data[12:0];
                                    copy_word <= 0;
                                    command_op <= write_data[7:0] == BULK_WRITE ? 8'd2 : 8'd1;
                                    bulk_fetch <= write_data[7:0] == BULK_WRITE;
                                    command_valid <= write_data[7:0] == BULK_READ;
                                    command_data <= 0;
                                end
                            end else begin
                                command_op <= write_data[7:0];
                                command_valid <= 1;
                            end
                        end
                        default: s_axi_bresp <= 2'b10;
                    endcase
                end
            end

            if (bulk_fetch) begin
                bulk_fetch <= 0;
                bulk_load <= 1;
            end
            if (bulk_load) begin
                bulk_load <= 0;
                command_data <= copy_din;
                command_valid <= 1;
            end
            if (command_valid && command_ready) begin
                command_valid <= 0;
                awaiting_response <= 1;
            end
            if (awaiting_response && response_valid) begin
                awaiting_response <= 0;
                if (bulk_active && bulk_remaining > 1 && response_error == 0) begin
                    bulk_remaining <= bulk_remaining - 1'b1;
                    copy_word <= copy_word + 1'b1;
                    command_address <= command_address + 4;
                    bulk_fetch <= command_op == 2;
                    command_valid <= command_op == 1;
                end else begin
                    bulk_active <= 0;
                    result_valid <= 1;
                    completion_phase <= !completion_phase;
                    result_error <= response_error;
                    result <= response_data;
                end
            end

            if (s_axi_rvalid && s_axi_rready) s_axi_rvalid <= 0;
            if (s_axi_arvalid && s_axi_arready) begin
                s_axi_rvalid <= 1;
                s_axi_rresp <= 0;
                case (s_axi_araddr)
                    REG_ID: s_axi_rdata <= MAGIC;
                    REG_STATUS: s_axi_rdata <= {19'b0, result_error, 5'b0, completion_phase, result_valid, busy};
                    REG_RESULT: s_axi_rdata <= result;
                    REG_CAPS: s_axi_rdata <= ENABLE_DMA ? DMA_V1 : 32'b0;
                    default: begin
                        s_axi_rdata <= 0;
                        s_axi_rresp <= 2'b10;
                    end
                endcase
            end
        end
    end

    npu_control_subsystem npu (
        .clk_i(clk), .rst_ni(rst_n),
        .cmd_valid_i(command_valid), .cmd_ready_o(command_ready),
        .cmd_op_i(command_op), .cmd_addr_i(command_address), .cmd_data_i(command_data),
        .rsp_valid_o(response_valid), .rsp_ready_i(awaiting_response),
        .rsp_error_o(response_error), .rsp_data_o(response_data), .irq_o()
    );
endmodule
