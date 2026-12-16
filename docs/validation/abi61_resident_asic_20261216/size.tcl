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
    set targets [read_report $::env(SLEW_TARGETS)]
    set original [placement_snapshot]
    set fp [open bbox.tsv w]; foreach name [dbGet top.insts.name] rect [dbGet top.insts.box] ori [dbGet top.insts.orient] {puts $fp "$name\t$rect\t$ori"}; close $fp
    set names {}
    set expected_nets {}
    foreach {name old_master new_master expected_net} $targets {
        set instance [dbGetInstByName $name]
        if {$instance eq {0x0} || [dbGet $instance.cell.name] ne $old_master} {error "Unexpected driver $name"}
        set pins [dbGet -e $instance.instTerms.net.name]
        if {$expected_net ni $pins} {error "Target $name does not own its planned SRAM route"}
        lappend names $name
        dict set expected_nets $name [lsort -unique $pins]
        puts "SRAM_SLEW_PLAN inst={$name} master={$old_master $new_master} at={[dbGet $instance.pt]} pins={$pins}"
    }
    if {![llength $names] || [llength $names] > 5} {error {Expected one to five targeted drivers}}
    set locations [dict create]
    if {[info exists ::env(SLEW_LOCATIONS)]} {set locations [read_report $::env(SLEW_LOCATIONS)]}
    setEcoMode -refinePlace false -updateTiming false -LEQCheck true -preserveModuleFunction true
    setEcoMode -batchMode true
    foreach {name old_master new_master expected_net} $targets {
        set site_options {}
        if {[dict exists $locations $name]} {
            lassign [dict get $locations $name] x y orientation
            set site_options [list -loc [list $x $y] -orient $orientation]
        }
        ecoChangeCell -inst $name -cell $new_master {*}$site_options
    }
    setEcoMode -batchMode false

    if {![legal_place_report sizing_placement.rpt]} {
        setPlaceMode -place_detail_eco_max_distance 55.0
        refinePlace -inst $names
        if {![legal_place_report localized_placement.rpt]} {error {Scoped legalizer could not place the resized cells}}
    }
    set net_pointers {}
    foreach {name old_master new_master expected_net} $targets {
        set instance [dbGetInstByName $name]
        if {[dbGet $instance.cell.name] ne $new_master ||
            [lsort -unique [dbGet -e $instance.instTerms.net.name]] ne [dict get $expected_nets $name]} {
            error "ECO master or logical pins were not retained for $name"
        }
        puts "SRAM_SLEW_PLACED inst={$name} at={[dbGet $instance.pt]} orient={[dbGet $instance.orient]}"
        lappend net_pointers {*}[dbGet -e $instance.instTerms.net]
    }
    set net_pointers [lsort -unique $net_pointers]
    deselectAll
    dbSelectObj $net_pointers
    if {[lsort -unique [dbGet selected]] ne $net_pointers} {error {Unexpected selected nets after driver ECO}}
    setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -routeDesignFixClockNets true
    setNanoRouteMode -routeDesignRouteClockNetsFirst false -drouteEndIteration 16 -drouteFixAntenna true -routeInsertAntennaDiode false
    set temporary_blocks {}
    if {[info exists ::env(SLEW_ROUTE_BLOCKS)]} {
        foreach {name layer bounds} [read_report $::env(SLEW_ROUTE_BLOCKS)] {
            createRouteBlk -name $name -box $bounds -layer $layer
            lappend temporary_blocks $name
        }
    }
    ecoRoute -target
    foreach name $temporary_blocks {deleteRouteBlk -name $name}
    deselectAll

    set final [placement_snapshot]
    if {[dict size $final] != [dict size $original]} {error {Unexpected instance count change}}
    dict for {name prior} $original {
        if {$name ni $names && (![dict exists $final $name] || [dict get $final $name] ne $prior)} {
            error "Unrelated placement/master changed: $name"
        }
    }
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
