proc read_report {path} {
    set stream [open $path r]
    set report [read $stream]
    close $stream
    return $report
}

proc legal_place_report {path} {
    checkPlace $path -ignoreOutOfCore
    set report [read_report $path]
    if {![regexp {Number of Unplaced Instances\s*=\s*0\s} $report]} {return 0}
    if {[regexp {Total instances with placement violations:\s*(\d+)} $report match count] && $count != 0} {return 0}
    foreach {match category} [regexp -all -inline {set (pchk\w+List)} $report] {
        if {$category ne {pchkIoOverlapList}} {return 0}
    }
    return 1
}

proc placement_snapshot {} {
    set snapshot [dict create]
    foreach name [dbGet top.insts.name] point [dbGet top.insts.pt] master [dbGet top.insts.cell.name] orientation [dbGet top.insts.orient] {
        dict set snapshot $name [list $point $master $orientation]
    }
    return $snapshot
}

proc require_native_clean {} {
    verify_drc -check_only default -limit 100000 -report drc.rpt
    verifyProcessAntenna -report antenna.rpt
    verifyConnectivity -type regular -error 100000 -report conn.rpt
    verifyConnectivity -type special -net {VDD VSS} -allPGPinPort -error 100000 -report pg.rpt
    set report [read_report conn.rpt]
    set rails [regexp -all -inline {Net \S+:} $report]
    set regular [expr {[string first {Found no problems or warnings} $report] >= 0 ||
        ([lsort $rails] eq {{Net VDDPST:} {Net VSSPST:}} && [string first {2 total info(s)} $report] >= 0 &&
         ![regexp -nocase {dangling|open|unconnected} $report])}]
    set drc [expr {[string first {No DRC violations were found} [read_report drc.rpt]] >= 0}]
    set ant [expr {[string first {No Violations Found} [read_report antenna.rpt]] >= 0}]
    set pg [expr {[string first {Found no problems or warnings} [read_report pg.rpt]] >= 0}]
    set place [legal_place_report placement.rpt]
    puts "SRAM_SLEW_NATIVE drc_clean=$drc antenna_clean=$ant regular_clean=$regular pg_clean=$pg placement_clean=$place"
    if {!($drc && $ant && $regular && $pg && $place)} {error {Native physical checks rejected this slew ECO}}
}

proc set_course_views {} {
    set_analysis_view -setup {view_ss125 view_tt25 view_ff0 view_ffm40 view_ss125_rcp15 view_ss125_rcp20} \
                      -hold {view_ffm40 view_ff0 view_tt25 view_ss125 view_ffm40_rcm15 view_ffm40_rcm20}
}

proc run_inverters {} {
  setMultiCpuUsage -localCpu 2
  restoreDesign $::env(ECO_INPUT) my_soc_top
  setMultiCpuUsage -localCpu 2
  setExtractRCMode -engine postRoute -effortLevel low -tQuantusForPostRoute false
  set names [split [string trim [read_report targets]]]
  set nets {}
  setEcoMode -refinePlace false -updateTiming false -LEQCheck true -preserveModuleFunction true
  setEcoMode -batchMode true
  foreach short $names {
    set name i_control/i_npu/$short
    set ip [dbGetInstByName $name]
    if {[dbGet $ip.cell.name] ne "INVD0BWP7T"} {error "Unexpected source $name"}
    set points($short) [dbGet $ip.pt]
    set terms($short) [lsort -unique [dbGet -e $ip.instTerms.net.name]]
    lappend nets {*}[dbGet -e $ip.instTerms.net]
    ecoChangeCell -inst $name -cell INVD1BWP7T
  }
  setEcoMode -batchMode false
  foreach short $names {
    set ip [dbGetInstByName i_control/i_npu/$short]
    if {[dbGet $ip.cell.name] ne "INVD1BWP7T" || [dbGet $ip.pt] ne $points($short) || [lsort -unique [dbGet -e $ip.instTerms.net.name]] ne $terms($short)} {error "In-place cell swap failed $short"}
    puts "INV_ECO $short at $points($short) preserved logical terminals"
  }
  if {$::env(ROUTE) eq "yes"} {
    deselectAll
    dbSelectObj [lsort -unique $nets]
    setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -drouteEndIteration 16 -drouteFixAntenna true -routeInsertAntennaDiode false
    ecoRoute -target
    deselectAll
  }
  require_native_clean
  saveDesign matched.enc
  puts CLEAN_PREFILL_SAVED
  if {[info exists ::env(INVERTER_NATIVE_ONLY)] && $::env(INVERTER_NATIVE_ONLY) eq "1"} {return}
  set_course_views
  timeDesign -postRoute -expandedViews -outDir all_setup
  timeDesign -postRoute -hold -expandedViews -outDir all_hold
  puts INVERTER_SIX_COMPLETE
}
if {[catch run_inverters m o]} {puts stderr [dict get $o -errorinfo];exit 1}
exit
