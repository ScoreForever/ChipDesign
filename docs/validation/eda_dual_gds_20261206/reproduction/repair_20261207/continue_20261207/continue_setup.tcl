setMultiCpuUsage -localCpu 4
set checkpoint source_candidates/priority/route_eco_0.enc.dat
restoreDesign $checkpoint my_soc_top
setMultiCpuUsage -localCpu 4
puts "TIMING_TRIAL_INPUT [file normalize $checkpoint]"
setExtractRCMode -engine postRoute -effortLevel low -tQuantusForPostRoute false
setNanoRouteMode -routeDesignFixClockNets true -drouteFixAntenna true -routeInsertAntennaDiode true
setOptMode -setupTargetSlack 0.15 -holdTargetSlack 0.08 -fixHoldAllowSetupTnsDegrade false
setOptMode -maxDensity 0.90 -usefulSkewPostRoute false
setOptMode -checkRoutingCongestion true -honorDensityScreenInOpt true
set setup_views {view_ss125_rcp15 view_ss125 view_tt25}
set hold_views {view_ffm40_rcm20 view_ffm40 view_ff0 view_tt25 view_ss125}
set_analysis_view -setup $setup_views -hold $hold_views

proc verify_checkpoint {prefix} {
    puts "TIMING_NATIVE_START $prefix"
    verify_drc -check_only default -limit 100000 -report $prefix.drc.rpt
    verifyProcessAntenna -report $prefix.antenna.rpt
    verifyConnectivity -type regular -error 100000 -report $prefix.connectivity.rpt
    verifyConnectivity -type special -net {VDD VSS} -allPGPinPort -error 100000 -report $prefix.pg.rpt
    puts "TIMING_NATIVE_DONE $prefix"
}
verify_checkpoint before
set fp [open before.drc.rpt]
set report [read $fp]
close $fp
if {[string first {No DRC violations were found} $report] < 0} {
    error {Input priority checkpoint is no longer native DRC clean}
}

# Preserve the track allocation of the net whose prior routing shorted two
# peers. No timing exception or clock change is made.
set protect {i_control/i_npu/n_4750}
if {[dbGetNetByName $protect] eq "0x0"} {error "Missing priority wire $protect"}
setAttribute -net $protect -skip_routing true
if {[catch {set_dont_touch [get_nets $protect] true} message]} {
    puts "TIMING_PROTECT_OPT_NOTICE $message"
}
puts TIMING_SETUP_INCREMENTAL_START
optDesign -postRoute -setup -incremental -outDir optimize_setup
puts TIMING_SETUP_INCREMENTAL_DONE
setAttribute -net $protect -skip_routing false
saveDesign setup_incremental.enc
verify_checkpoint setup_incremental

timeDesign -postRoute -expandedViews -outDir timing_setup
timeDesign -postRoute -hold -expandedViews -outDir timing_hold
report_timing -late -max_paths 20 > timing_setup_top20.rpt
report_timing -early -max_paths 20 > timing_hold_top20.rpt
puts TIMING_TRIAL_COMPLETE
exit
