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
    restoreDesign $::env(ECO_INPUT) my_soc_top
    setMultiCpuUsage -localCpu 2
    set name i_control/i_npu/CTS_92
    set clock [dbGetNetByName $name]
    set vias {}
    foreach via [dbQuery -areas {197.25 1768.55 197.55 1768.98} -layers VIA12 -objType viaInst] {
        if {[dbGet $via.net] eq $clock && [lindex [dbGet $via.pt] 0] eq {197.4 1768.76}} {
            lappend vias $via
        }
    }
    if {[llength $vias]!=1} {error "Could not authenticate stale clock pin via"}
    set count_before [llength [dbGet -e $clock.wires]]
    set logical_before [lsort [dbGet $clock.instTerms.name]]
    deselectAll
    dbSelectObj $vias
    editDelete -selected -type Regular -use CLOCK
    deselectAll
    foreach v [dbQuery -areas {197.25 1768.55 197.55 1768.98} -layers VIA12 -objType viaInst] {
        if {[dbGet $v.net] eq $clock && [lindex [dbGet $v.pt] 0] eq {197.4 1768.76}} {
            error "Stale via persisted after selected deletion"
        }
    }
    setAttribute -net $name -skip_routing false
    catch {set_dont_touch [get_nets $name] false}
    dbSelectObj $clock
    setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -routeDesignFixClockNets false -routeDesignRouteClockNetsFirst false
    setNanoRouteMode -drouteEndIteration 18 -drouteFixAntenna true -routeInsertAntennaDiode false
    if {[info exists ::env(CLOCK_AVOID)]} {
        createRouteBlk -name CTS92_TEMP -layer METAL2 -box $::env(CLOCK_AVOID)
    }
    ecoRoute -target
    if {[info exists ::env(CLOCK_AVOID)]} {deleteRouteBlk -name CTS92_TEMP}
    setNanoRouteMode -reset -routeSelectedNetOnly
    deselectAll
    set count_after [llength [dbGet -e $clock.wires]]
    puts "CLOCK_RECONNECT wires_before=$count_before wires_after=$count_after"
    if {[lsort [dbGet $clock.instTerms.name]] ne $logical_before} {error {Clock fanout changed}}
    saveDesign clock_diagnostic.enc
    require_native_clean
    saveDesign clock_repaired.enc
    puts CLOCK_NATIVE_COMPLETE
}
if {[catch repair msg options]} {puts stderr [dict get $options -errorinfo];exit 1}
exit
