# Evaluate the full course corner matrix, including the alternate RC scales,
# on the exact same filled database that was used for the Calibre input pair.
source config.tcl
restoreDesign $::env(ECO_INPUT) my_soc_top
setMultiCpuUsage -localCpu 2
set_analysis_view -setup {view_ss125 view_tt25 view_ff0 view_ffm40 view_ss125_rcp15 view_ss125_rcp20} -hold {view_ffm40 view_ff0 view_tt25 view_ss125 view_ffm40_rcm15 view_ffm40_rcm20}
timeDesign -postRoute -expandedViews -outDir all_setup
timeDesign -postRoute -hold -expandedViews -outDir all_hold
report_constraint -all_violators > all_constraints.rpt
puts STRESS_VIEWS_COMPLETE
exit
