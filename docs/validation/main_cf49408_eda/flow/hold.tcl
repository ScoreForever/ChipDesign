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

proc repair {} {
    setMultiCpuUsage -localCpu 2
    restoreDesign $::env(SLEW_INPUT) my_soc_top
    setMultiCpuUsage -localCpu 2
    setExtractRCMode -engine postRoute -effortLevel low -tQuantusForPostRoute false
    set pin {i_control/i_npu/i_array_deskew[3].delayed.delay_reg[2][1]/CN}
    set dst 0x0
    set inst [dbGetInstByName {i_control/i_npu/i_array_deskew[3].delayed.delay_reg[2][1]}]
    foreach pt [dbGet $inst.instTerms] {
        puts "HOLD_PIN [dbGet $pt.name] on [dbGet $pt.net.name]"
        if {[lindex [dbGet $pt.name] 0] eq $pin} {set dst $pt}
    }
    if {$dst eq "0x0" || [lindex [dbGet $dst.net.name] 0] ne {i_control/i_npu/i_array_deskew[3].delayed.delay[1][1]}} {error "Unexpected hold path"}
    set before [llength [dbGet top.insts.name]]
    setEcoMode -refinePlace false -updateTiming false -LEQCheck true -preserveModuleFunction true
    ecoAddRepeater -term $pin -cell BUFFD1BWP7T -relativeDistToSink 0.4
    if {[llength [dbGet top.insts.name]] != $before + 1} {error "Expected one new buffer"}
    if {![legal_place_report sizing_placement.rpt]} {
        setPlaceMode -place_detail_eco_max_distance 150.0
        refinePlace
        if {![legal_place_report localized_placement.rpt]} {error {Buffer placement failed}}
    }
    puts "HOLD_BUFFER_INSTALLED"
    setNanoRouteMode -routeWithEco true -routeSelectedNetOnly false -drouteFixAntenna true -routeInsertAntennaDiode true
    ecoRoute
    verify_drc -check_only default -limit 100000 -report reroute_drc.rpt
    if {[string first {No DRC violations were found} [read_report reroute_drc.rpt]] < 0} {ecoRoute -fix_drc}
    saveDesign eco_test.enc
    require_native_clean
    verify_drc -check_only special -limit 100000 -report pg_drc.rpt
    if {[string first {No DRC violations were found} [read_report pg_drc.rpt]] < 0} {error {PG DRC failed}}
    setNanoRouteMode -routeSelectedNetOnly false -routeWithEco false -routeDesignRouteClockNetsFirst true
    set_analysis_view -setup {view_ss125_rcp15 view_ss125 view_tt25} -hold {view_ffm40_rcm20 view_ffm40 view_ff0 view_tt25 view_ss125}
    saveDesign slew_native.enc
    puts SRAM_SLEW_NATIVE_SAVED

}
if {[catch repair message options]} {puts stderr [dict get $options -errorinfo];exit 1}
exit
