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
    set ff {i_control/i_npu/psum_reg[14][123]}
    set decap DECAP_4204
    set d [dbGetInstByName $decap]
    set p [dbGetInstByName $ff]
    if {[dbGet $p.cell.name] ne {SDFQD0BWP7T} || [dbGet $d.cell.name] ne {DCAP4BWP7T}} {error {Unexpected masters at target site}}
    set old [placement_snapshot]
    set pt [lindex [dbGet $p.pt] 0]
    set ori [dbGet $d.orient]
    set names [lsort -unique [dbGet -e $p.instTerms.net.name]]
    deleteFiller -inst $decap
    if {[dbGetInstByName $decap] ne {0x0}} {error {Cannot clear original decap}}
    setEcoMode -updateTiming false -refinePlace false -LEQCheck true -preserveModuleFunction true -batchMode true
    ecoChangeCell -inst $ff -cell SDFQD1BWP7T
    setEcoMode -batchMode false
    set p [dbGetInstByName $ff]
    if {[dbGet $p.cell.name] ne {SDFQD1BWP7T} || [lindex [dbGet $p.pt] 0] ne $pt
        || [lsort -unique [dbGet -e $p.instTerms.net.name]] ne $names} {error {Unexpected flop replacement}}
    addInst -physical -cell DCAPBWP7T -inst $decap -loc {207.76 1766.80} -ori $ori -place_status fixed
    globalNetConnect VDD -type pgpin -pin VDD -all
    globalNetConnect VSS -type pgpin -pin VSS -all
    set nets {}
    foreach pin [dbGet -e $p.instTerms] {
        set pinname [lindex [split [lindex [dbGet $pin.name] 0] /] end]
        if {$pinname eq "CP"} {
            puts "SIZE_CLOCK_NET [dbGet $pin.net.name]"
        } else {
            lappend nets [dbGet $pin.net]
        }
    }
    deselectAll
    dbSelectObj [lsort -unique $nets]
    setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -drouteEndIteration 18 -drouteFixAntenna true -routeInsertAntennaDiode false
    ecoRoute -target
    setNanoRouteMode -reset -routeSelectedNetOnly
    deselectAll
    set after [placement_snapshot]
    dict for {name value} $old {
        if {$name ni [list $decap $ff] && [dict get $after $name] ne $value} {error "Changed unrelated cell $name"}
    }
    saveDesign resize_diagnostic.enc
    require_native_clean
    saveDesign size_native.enc
    puts SIZE_NATIVE_COMPLETE
}
if {[catch repair msg options]} {puts stderr [dict get $options -errorinfo];exit 1}
exit
