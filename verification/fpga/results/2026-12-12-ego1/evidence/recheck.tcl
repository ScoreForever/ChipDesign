set_param general.maxThreads 6
open_checkpoint route.dcp
if {[get_property PART [current_design]] ne "xc7a35tcsg324-1"} {error "part mismatch"}
set core [get_clocks -of_objects [get_pins u_clk_wiz/clk_out1]]
if {[llength $core] != 1 || [get_property PERIOD $core] != 20.0} {error "wrong clock"}
source constrain_npu_jtag_cdc.tcl
source audit_jtag_io.tcl
report_route_status -file route_status.rpt
report_timing_summary -delay_type min_max -report_unconstrained -file route_timing_summary.rpt
report_utilization -file route_utilization.rpt
report_drc -file route_drc.rpt
set drc [llength [get_drc_violations -quiet -filter {SEVERITY == "Error"}]]
set wns [get_property SLACK [lindex [get_timing_paths -delay_type max -max_paths 1] 0]]
set whs [get_property SLACK [lindex [get_timing_paths -delay_type min -max_paths 1] 0]]
puts "EGO1 DRC_ERRORS=$drc WNS=$wns WHS=$whs"
if {$drc || $wns < 0 || $whs < 0} {error "timing or DRC failed"}
audit_npu_jtag_cdc route_npu_jtag_cdc.tsv
audit_jtag_io io_audit
report_cdc -details -file route_cdc.rpt
reject_critical_npu_jtag_cdc route_cdc.rpt
write_bitstream -force fpga_top.bit
puts "EGO1 PASS"
