# Use the exact same filler/metal stage as combined_10 with its original
# active views, then save the scene before switching to reporting views.
set f [open ../../../qualify_eco_20261207.tcl]
set qual [read $f]
close $f
set cutoff [string first "# Export same-checkpoint Calibre inputs first" $qual]
if {$cutoff < 0} {error {Cannot resolve existing fill recipe boundary}}
set recipe [string range $qual 0 [expr {$cutoff-1}]]
regsub -- {setMultiCpuUsage -localCpu 4} $recipe {setMultiCpuUsage -localCpu 2} recipe
eval $recipe
puts COMBINED_12_FILL_RECIPE_DONE
verify_drc -check_only default -limit 100000 -report fill.drc.rpt
verifyProcessAntenna -report fill.antenna.rpt
verifyConnectivity -type regular -error 100000 -report fill.connectivity.rpt
verifyConnectivity -type special -net {VDD VSS} -allPGPinPort -error 100000 -report fill.pg.rpt
checkPlace final_placement.rpt -ignoreOutOfCore
saveDesign fill_candidate.enc
proc read_text {path} {
    set f [open $path];set t [read $f];close $f;return $t
}
if {[string first {No DRC violations were found} [read_text fill.drc.rpt]] < 0 ||
    [string first {No Violations Found} [read_text fill.antenna.rpt]] < 0 ||
    [regexp {IMPVFC-9[24-7]} [read_text fill.connectivity.rpt]] ||
    [string first {Found no problems or warnings.} [read_text fill.pg.rpt]] < 0 ||
    [regexp -nocase {instance.{0,70}overlap.{0,70}blockage|placement blockage|standard cells overlap} [read_text final_placement.rpt]]} {
    puts COMBINED_12_FILLED_NATIVE_REJECTED
    exit 2
}
set f [open native.ok w];puts $f OK;close $f
puts COMBINED_12_FILLED_NATIVE_COMPLETE
set_analysis_view -setup {view_ss125 view_tt25 view_ff0 view_ffm40 view_ss125_rcp15 view_ss125_rcp20} -hold {view_ffm40 view_ff0 view_tt25 view_ss125 view_ffm40_rcm15 view_ffm40_rcm20}
timeDesign -postRoute -expandedViews -outDir all_setup
timeDesign -postRoute -hold -expandedViews -outDir all_hold
report_constraint -all_violators > all_constraints.rpt
puts COMBINED_12_FILLED_STRESS_COMPLETE
exit
