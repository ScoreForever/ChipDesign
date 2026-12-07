# Vivado 2018.2 batch entry point. Run from the build directory, with the repo as tclargs.
set root [file normalize [lindex $argv 0]]
set here [file join $root hardware fpga vc707]
create_project -force chipdesign_vc707 [file join [pwd] project] -part xc7vx485tffg1761-2
set_property board_part xilinx.com:vc707:part0:1.3 [current_project]
set_property target_language Verilog [current_project]
set fp [open [file join $root hardware soc sim filelists chipdesign_nocpu.f] r]
foreach line [split [read $fp] \n] {
    set line [string trim $line]
    if {$line ne "" && ![string match "#*" $line]} {add_files -norecurse [file join $root $line]}
}
close $fp
add_files -norecurse [list [file join $here npu_pcie_mailbox.sv] [file join $here chipdesign_vc707.sv] [file join $here xdma_staging_ram.sv]]
add_files -fileset constrs_1 -norecurse [file join $here chipdesign_vc707.xdc]
set_property verilog_define {CHIPDESIGN_FPGA_MEM NPU_ENABLE_WAVE_TRACE=0} [current_fileset]
set_property top chipdesign_vc707 [current_fileset]

create_bd_design pcie_shell
create_bd_cell -type ip -vlnv xilinx.com:ip:xdma:4.1 xdma
set_property -dict [list CONFIG.SYS_RST_N_BOARD_INTERFACE Custom CONFIG.axi_data_width 128_bit \
    CONFIG.axisten_freq 250 CONFIG.pf0_device_id 7028 CONFIG.pl_link_cap_max_link_speed 5.0_GT/s \
    CONFIG.pl_link_cap_max_link_width X8 CONFIG.plltype QPLL1 CONFIG.ref_clk_freq 100_MHz \
    CONFIG.xdma_rnum_chnl 2 CONFIG.xdma_wnum_chnl 2 CONFIG.axilite_master_en true \
    CONFIG.axilite_master_scale Kilobytes CONFIG.axilite_master_size 64] [get_bd_cells xdma]

create_bd_cell -type ip -vlnv xilinx.com:ip:axi_clock_converter:2.1 mailbox_cdc
set_property -dict [list CONFIG.PROTOCOL AXI4LITE CONFIG.ADDR_WIDTH 32 CONFIG.DATA_WIDTH 32] [get_bd_cells mailbox_cdc]
create_bd_cell -type ip -vlnv xilinx.com:ip:clk_wiz:6.0 sys_clk
set_property -dict [list CONFIG.PRIM_SOURCE Differential_clock_capable_pin CONFIG.CLKIN1_JITTER_PS 50.0 \
    CONFIG.CLK_IN1_BOARD_INTERFACE sys_diff_clock CONFIG.PRIM_IN_FREQ 200.0 \
    CONFIG.CLKOUT1_REQUESTED_OUT_FREQ 50.0 CONFIG.USE_RESET false] [get_bd_cells sys_clk]
create_bd_cell -type ip -vlnv xilinx.com:ip:proc_sys_reset:5.0 npu_reset
set_property CONFIG.C_AUX_RESET_HIGH 0 [get_bd_cells npu_reset]
create_bd_cell -type ip -vlnv xilinx.com:ip:xlconstant:1.1 zero
set_property CONFIG.CONST_VAL 0 [get_bd_cells zero]
create_bd_cell -type ip -vlnv xilinx.com:ip:xlconstant:1.1 reset_inactive
set_property CONFIG.CONST_VAL 1 [get_bd_cells reset_inactive]

# Expose the native BRAM port to the dual-clock DMA staging RAM.
create_bd_cell -type ip -vlnv xilinx.com:ip:axi_bram_ctrl:4.0 scratch_axi
set_property -dict [list CONFIG.DATA_WIDTH 128 CONFIG.SINGLE_PORT_BRAM 1 CONFIG.ECC_TYPE 0] [get_bd_cells scratch_axi]
set dma_bram [create_bd_intf_port -mode Master -vlnv xilinx.com:interface:bram_rtl:1.0 dma_bram]

create_bd_intf_port -mode Master -vlnv xilinx.com:interface:pcie_7x_mgt_rtl:1.0 pcie_mgt
create_bd_intf_port -mode Slave -vlnv xilinx.com:interface:diff_clock_rtl:1.0 sys_clock
set_property CONFIG.FREQ_HZ 200000000 [get_bd_intf_ports sys_clock]
create_bd_intf_port -mode Master -vlnv xilinx.com:interface:aximm_rtl:1.0 mailbox
set_property -dict [list CONFIG.PROTOCOL AXI4LITE CONFIG.DATA_WIDTH 32 CONFIG.ADDR_WIDTH 32] [get_bd_intf_ports mailbox]
create_bd_port -dir I -type clk pcie_refclk
set_property CONFIG.FREQ_HZ 100000000 [get_bd_ports pcie_refclk]
create_bd_port -dir I -type rst pcie_reset_n
set_property CONFIG.POLARITY ACTIVE_LOW [get_bd_ports pcie_reset_n]
create_bd_port -dir O -type clk npu_clk
set_property -dict [list CONFIG.FREQ_HZ 50000000 CONFIG.ASSOCIATED_BUSIF mailbox CONFIG.ASSOCIATED_RESET npu_reset_n] [get_bd_ports npu_clk]
create_bd_port -dir O -type rst npu_reset_n
set_property CONFIG.POLARITY ACTIVE_LOW [get_bd_ports npu_reset_n]

connect_bd_intf_net [get_bd_intf_ports pcie_mgt] [get_bd_intf_pins xdma/pcie_mgt]
connect_bd_intf_net [get_bd_intf_ports sys_clock] [get_bd_intf_pins sys_clk/CLK_IN1_D]
connect_bd_intf_net [get_bd_intf_pins xdma/M_AXI_LITE] [get_bd_intf_pins mailbox_cdc/S_AXI]
connect_bd_intf_net [get_bd_intf_pins mailbox_cdc/M_AXI] [get_bd_intf_ports mailbox]
connect_bd_intf_net [get_bd_intf_pins xdma/M_AXI] [get_bd_intf_pins scratch_axi/S_AXI]
connect_bd_intf_net [get_bd_intf_pins scratch_axi/BRAM_PORTA] $dma_bram
connect_bd_net [get_bd_ports pcie_refclk] [get_bd_pins xdma/sys_clk]
connect_bd_net [get_bd_ports pcie_reset_n] [get_bd_pins xdma/sys_rst_n]
connect_bd_net [get_bd_pins xdma/axi_aclk] [get_bd_pins mailbox_cdc/s_axi_aclk] [get_bd_pins scratch_axi/s_axi_aclk]
connect_bd_net [get_bd_pins xdma/axi_aresetn] [get_bd_pins mailbox_cdc/s_axi_aresetn] \
    [get_bd_pins npu_reset/aux_reset_in] [get_bd_pins scratch_axi/s_axi_aresetn]
connect_bd_net [get_bd_pins sys_clk/clk_out1] [get_bd_pins mailbox_cdc/m_axi_aclk] \
    [get_bd_pins npu_reset/slowest_sync_clk] [get_bd_ports npu_clk]
connect_bd_net [get_bd_pins sys_clk/locked] [get_bd_pins npu_reset/dcm_locked]
connect_bd_net [get_bd_pins npu_reset/peripheral_aresetn] [get_bd_pins mailbox_cdc/m_axi_aresetn] [get_bd_ports npu_reset_n]
# Vivado propagates ext_reset_in as active-low on this design.
connect_bd_net [get_bd_pins reset_inactive/dout] [get_bd_pins npu_reset/ext_reset_in]
connect_bd_net [get_bd_pins zero/dout] [get_bd_pins npu_reset/mb_debug_sys_rst] [get_bd_pins xdma/usr_irq_req]
create_bd_addr_seg -range 0x10000 -offset 0xC0000000 [get_bd_addr_spaces xdma/M_AXI] \
    [get_bd_addr_segs scratch_axi/S_AXI/Mem0] SEG_scratch
set_property -dict [list CONFIG.FREQ_HZ 50000000] [get_bd_ports npu_clk]
set mailbox_seg [create_bd_addr_seg -range 0x10000 -offset 0 [get_bd_addr_spaces xdma/M_AXI_LITE] \
    [get_bd_addr_segs mailbox/Reg] SEG_mailbox]
validate_bd_design
if {[get_property CONFIG.C_EXT_RESET_HIGH [get_bd_cells npu_reset]] ne "0"} {
    error "npu_reset ext_reset_in must be active-low when tied high"
}
save_bd_design
generate_target all [get_files pcie_shell.bd]
update_compile_order -fileset sources_1

launch_runs synth_1 -jobs 4
wait_on_run synth_1
if {[get_property PROGRESS [get_runs synth_1]] ne "100%"} {error "Synthesis failed"}
launch_runs impl_1 -to_step route_design -jobs 4
wait_on_run impl_1
if {[get_property PROGRESS [get_runs impl_1]] ne "100%"} {error "Implementation failed"}
open_run impl_1
report_timing_summary -report_unconstrained -file timing.rpt
report_utilization -file utilization.rpt
report_drc -file drc.rpt
foreach delay_type {max min} {
    set path [get_timing_paths -delay_type $delay_type -max_paths 1 -quiet]
    if {[llength $path] != 1 || [get_property SLACK $path] < 0} {error "Timing check failed: $delay_type"}
}
write_bitstream -force chipdesign_vc707.bit
