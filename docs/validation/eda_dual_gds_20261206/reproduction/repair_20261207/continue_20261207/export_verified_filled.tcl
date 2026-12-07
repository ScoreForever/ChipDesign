# Export signoff and simulation views from the already filled and checked database.
source config.tcl
restoreDesign $::env(ECO_INPUT) my_soc_top
source config.tcl
setMultiCpuUsage -localCpu 3
set signal_ports {}
foreach spec $pads {
    lassign $spec name master port direction side x y orient
    if {$direction ne "supply"} {lappend signal_ports $port}
}
checkPlace placement.rpt -ignoreOutOfCore
verify_drc -check_only special -limit 100000 -report pg_drc.rpt
verifyConnectivity -type special -net {VDD VSS VDDPST VSSPST} -allPGPinPort -error 100000 -report pg_connectivity.rpt
# Use the frozen source's netlist conventions, path-adjustment file, parasitics
# and all three delay exports. The calibration run already has native timing and
# GDS checks on this filled database.
set original $source_root/hardware/asic/week3/tapeout_1980_pnr.tcl
set f [open $original r]
set code [read $f]
close $f
set first [string first "\nfile mkdir outputs\nsaveNetlist outputs/physical.v " $code]
if {$first < 0} {error "Cannot locate official Lab 4 export"}
set_analysis_view -setup {view_ss125 view_tt25} -hold {view_ffm40 view_ff0 view_tt25 view_ss125}
eval [string range $code $first end]
