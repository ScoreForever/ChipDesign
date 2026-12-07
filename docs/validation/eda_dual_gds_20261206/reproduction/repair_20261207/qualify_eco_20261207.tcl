# Finalize a separately saved pre-fill trial under the original Lab 4 exports.
source config.tcl
set here $opt_dir
source $here/sram_roles.tcl
source $here/cell_stats.tcl
source $here/npu_jtag_cdc.tcl
setMultiCpuUsage -localCpu 4
restoreDesign $::env(ECO_INPUT) my_soc_top
source config.tcl

lassign [lindex [dbGet top.fPlan.box] 0] dx0 dy0 dx1 dy1
set die_w_um [expr {$dx1-$dx0}]
set die_h_um [expr {$dy1-$dy0}]
set die_side_um $die_h_um
set signal_ports {}
foreach spec $pads {
    lassign $spec name master port direction side x y orient
    if {$direction ne "supply"} {lappend signal_ports $port}
}
set file [open prects_cells.json r]
set prects_text [read $file]
close $file
foreach key {active_standard_instances active_standard_area_um2 macro_count macro_area_um2} {
    if {![regexp [format {"%s":\s*([0-9.eE+-]+)} $key] $prects_text match number]} {
        error "Missing pre-CTS statistic $key"
    }
    lappend prects_stats $number
}

if {[info exists ::env(ECO_INSERT_FILLERS)] && $::env(ECO_INSERT_FILLERS) eq "1"} {
    if {[catch {addFiller -cell {DCAP16BWP7T DCAP8BWP7T DCAP4BWP7T} -prefix DCAP -fitGap true -check_signal_drc true -add_fillers_with_drc false} msg]} {
        puts "DECAP_SKIPPED: $msg"
    }
    setFillerMode -core {FILL64BWP7T FILL32BWP7T FILL16BWP7T FILL8BWP7T FILL4BWP7T FILL2BWP7T FILL1BWP7T} -corePrefix FILLER -createRows false -diffCellViol true -ecoMode true -fitGap true -scheme locationFirst -honorPrerouteAsObs false -check_signal_drc true -add_fillers_with_drc false
    addFiller
    globalNetConnect VDD -type pgpin -pin VDD -all
    globalNetConnect VSS -type pgpin -pin VSS -all
    editTrim -nets {VDD VSS}
}
if {[info exists ::env(ECO_FIX_HOLD)] && $::env(ECO_FIX_HOLD) eq "1"} {
    setNanoRouteMode -routeWithEco true -routeWithTimingDriven true
    setOptMode -fixHoldAllowSetupTnsDegrade false -holdTargetSlack 0.06
    optDesign -postRoute -hold -incremental -outDir postroute_hold_eco
}

if {[info exists ::env(ECO_REPAIR_PREFILL)] && $::env(ECO_REPAIR_PREFILL) eq "1"} {
    set ::env(ECO_LIBRARY_ONLY) 1
    source [file join [file dirname [info script]] repair_targeted_20261207.tcl]
    set before [count_drc prefill_before_global_eco.rpt]
    if {$before > 0} {
        ecoRoute -fix_drc
        puts "PREFILL_GLOBAL_ECO before=$before after=[count_drc prefill_after_global_eco.rpt]"
    }
}
if {![info exists ::env(ECO_PRESERVE_FILL)] || $::env(ECO_PRESERVE_FILL) ne "1"} {
    setMetalFill -layer {METAL5 METAL6} -minDensity 30 -preferredDensity 35 -maxDensity 70 -windowSize 200 200 -windowStep 100 100
    addMetalFill -layer {METAL5 METAL6} -timingAware sta
}

# Export same-checkpoint Calibre inputs first, even if physical diagnostics are pending.
# The original flow exports these exact inputs again alongside LEC and SDF artifacts.
set diagnostic_dir early_calibre
file mkdir $diagnostic_dir/outputs
file copy -force config.tcl $diagnostic_dir/config.tcl
saveNetlist $diagnostic_dir/outputs/physical.v -excludeLeafCell -flat -phys -excludeCellInst {FILL1BWP7T FILL2BWP7T FILL4BWP7T FILL8BWP7T FILL16BWP7T FILL32BWP7T FILL64BWP7T TAPCELLBWP7T PCORNER PFILLER20 PFILLER10 PFILLER5 PFILLER1 PFILLER05 PFILLER0005 PRCUT PAD60LU_OBV}
set file [open $diagnostic_dir/outputs/physical.v r]
set text [read $file]
close $file
foreach port $signal_ports {regsub -all -- "${port}_pad" $text $port text}
set file [open $diagnostic_dir/outputs/physical.v w]
puts -nonewline $file $text
close $file
setStreamOutMode -labelAllPinShape true -virtualConnection false
streamOut $diagnostic_dir/outputs/chip.gds.gz -mapFile $gds_map -merge [list $std_gds $io_gds $bond_gds $macro_gds] -mode ALL -units 2000
set ready [open $diagnostic_dir/inputs_ready w]
puts $ready SAME_CHECKPOINT_EXPORT_COMPLETE
close $ready
if {[info exists ::env(ECO_DIAGNOSTIC_ONLY)] && $::env(ECO_DIAGNOSTIC_ONLY) eq "1"} {
    verify_drc -check_only default -limit 100000 -report drc.rpt
    verifyConnectivity -type regular -error 100000 -report connectivity.rpt
    verifyProcessAntenna -report antenna.rpt
    timeDesign -postRoute -expandedViews -outDir timing_setup
    timeDesign -postRoute -hold -expandedViews -outDir timing_hold
    report_timing -late -max_paths 20 > timing_setup.rpt
    report_timing -early -max_paths 20 > timing_hold.rpt
    saveDesign fill_candidate.enc
    puts DIAGNOSTIC_EXPORT_COMPLETE
    exit
}

set original_flow $source_root/hardware/asic/week3/tapeout_1980_pnr.tcl
set file [open $original_flow r]
set text [read $file]
close $file
set resume_at [string first "\ncheckPlace placement.rpt -ignoreOutOfCore\n" $text]
if {$resume_at < 0} {error "Cannot locate original Lab 4 verification and export section"}
eval [string range $text $resume_at end]
