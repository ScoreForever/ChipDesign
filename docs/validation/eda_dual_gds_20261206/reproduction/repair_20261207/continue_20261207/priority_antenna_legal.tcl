proc read_text {path} {
    set handle [open $path r]
    set contents [read $handle]
    close $handle
    return $contents
}

proc signal_drc_count {path} {
    set contents [read_text $path]
    if {[string first {No DRC violations were found} $contents] >= 0} {return 0}
    if {[regexp {Total Violations\s*:\s*(\d+)} $contents match count]} {return $count}
    error "Unrecognized DRC report $path"
}

proc antenna_count {path} {
    set contents [read_text $path]
    if {[string first {No Violations Found} $contents] >= 0} {return 0}
    if {[regexp {Total number of process antenna violations:\s*(\d+)} $contents match count]} {return $count}
    error "Unrecognized antenna report $path"
}

proc regular_connectivity_ok {path} {
    set contents [read_text $path]
    if {[string first {Found no problems or warnings} $contents] >= 0} {return 1}
    set recognized_io_rails {}
    foreach line [split $contents \n] {
        if {[regexp {Net (\S+):} $line match name]} {lappend recognized_io_rails $name}
    }
    return [expr {[lsort $recognized_io_rails] eq {VDDPST VSSPST} &&
        [string first {2 total info(s)} $contents] >= 0 &&
        [string first {2 Problem(s) (IMPVFC-98)} $contents] >= 0 &&
        ![regexp -nocase {dangling|open|unconnected} $contents]}]
}

proc require_legal_placement {label} {
    set path ${label}_placement.rpt
    checkPlace $path -ignoreOutOfCore
    set contents [read_text $path]
    if {![regexp {Number of Unplaced Instances\s*=\s*0\s} $contents]} {error "Unplaced instances in $path"}
    if {[regexp {Total instances with placement violations:\s*(\d+)} $contents match count] && $count != 0} {
        error "Placement violation count $count in $path"
    }
    foreach {match violation_list} [regexp -all -inline {set (pchk\w+List)} $contents] {
        if {$violation_list ne {pchkIoOverlapList}} {error "Placement violation $violation_list in $path"}
    }
}

proc placement_snapshot {} {
    set snapshot [dict create]
    foreach name [dbGet top.insts.name] point [dbGet top.insts.pt] orient [dbGet top.insts.orient] {
        dict set snapshot $name [list $point $orient]
    }
    return $snapshot
}

proc native_state {label} {
    verify_drc -check_only default -limit 100000 -report ${label}_drc.rpt
    verifyConnectivity -type regular -error 100000 -report ${label}_conn.rpt
    verifyProcessAntenna -report ${label}_antenna.rpt
    set drc [signal_drc_count ${label}_drc.rpt]
    set antenna [antenna_count ${label}_antenna.rpt]
    set connectivity [regular_connectivity_ok ${label}_conn.rpt]
    puts "ANTENNA_NATIVE stage=$label drc=$drc antenna=$antenna regular_connectivity=$connectivity"
    return [list $drc $antenna $connectivity]
}

proc repair {} {
    setMultiCpuUsage -localCpu 2
    restoreDesign $::env(ANTENNA_START_ENC) my_soc_top
    setMultiCpuUsage -localCpu 2
    require_legal_placement baseline
    lassign [native_state baseline] baseline_drc baseline_antenna baseline_connectivity
    if {$baseline_drc != 0 || $baseline_antenna < 1 || !$baseline_connectivity} {error {Unexpected native baseline state}}
    set original [placement_snapshot]
    set diode_specs [read_text $::env(ANTENNA_DIODE_SITES)]
    set selected_nets {}
    foreach {net_name inst_name terminal x y orientation} $diode_specs {
        set net [dbGetNetByName $net_name]
        set instance [dbGetInstByName $inst_name]
        if {$net eq {0x0} || $instance eq {0x0}} {error "Missing antenna net or sink: $net_name / $inst_name"}
        set matched 0
        foreach pin [dbGet -e $instance.instTerms] {
            if {[lindex [dbGet $pin.cellTerm.name] 0] eq $terminal && [dbGet $pin.net] eq $net} {incr matched}
        }
        if {$matched != 1} {error "Antenna sink differs from requested net: $net_name / $inst_name $terminal"}
        if {$orientation eq {SCAN_SRAM_LEFT}} {
            set ::env(ANTENNA_SITE_LIBRARY_ONLY) 1
            source [file join [file dirname [info script]] priority_antenna_sites.tcl]
            lassign [lindex [dbGet $instance.box] 0] macro_left macro_bottom macro_right macro_top
            set halo [lindex [dbGet $instance.pHaloLeft] 0]
            set max_x [expr {$macro_left-$halo-0.01}]
            set positions [candidate_sites $net_name $x $y 112 9 2000 0 $max_x]
            if {![llength $positions]} {error "No electrically clear diode site outside the macro halo"}
            lassign [lindex $positions 0] score x y orientation distance corridor_blocked pad_blocked
        }
        set result [attachDiode -diodeCell ANTENNABWP7T -pin $inst_name $terminal -loc $x $y -orient $orientation -prefix ANT_LEGAL_]
        lappend selected_nets $net
        puts "ANTENNA_DIODE net={$net_name} sink={$inst_name} pin={$terminal} at={$x $y $orientation} result={$result}"
    }
    set count 0
    foreach instance [dbGet -p2 top.insts.cell.name ANTENNABWP7T] {
        set name [lindex [dbGet $instance.name] 0]
        if {[dict exists $original $name]} {continue}
        incr count
        globalNetConnect VDD -type pgpin -pin VDD -inst $name
        globalNetConnect VSS -type pgpin -pin VSS -inst $name
        puts "ANTENNA_PLACEMENT cell={$name} at={[dbGet $instance.pt]} orient={[dbGet $instance.orient]}"
    }
    if {$count < 1 || $count != [llength $selected_nets]} {error "Unexpected number of added antenna diodes: $count"}
    require_legal_placement attached

    deselectAll
    dbSelectObj $selected_nets
    if {[lsort -unique [dbGet selected]] ne [lsort -unique $selected_nets]} {error {Unexpected ECO net selection}}
    setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -routeDesignFixClockNets true
    setNanoRouteMode -routeDesignRouteClockNetsFirst false -drouteEndIteration 16 -drouteFixAntenna true -routeInsertAntennaDiode false
    set block_names {}
    if {[info exists ::env(ANTENNA_TEMP_BLOCKS)]} {
        foreach {block_name layer bounds} $::env(ANTENNA_TEMP_BLOCKS) {
            createRouteBlk -name $block_name -box $bounds -layer $layer
            lappend block_names $block_name
        }
    }
    ecoRoute -target
    foreach block_name $block_names {deleteRouteBlk -name $block_name}
    deselectAll

    require_legal_placement joined
    lassign [native_state joined] drc antenna connectivity
    set final [placement_snapshot]
    set moved 0
    dict for {name position} $original {
        if {![dict exists $final $name] || [dict get $final $name] ne $position} {incr moved}
    }
    puts "ANTENNA_FINAL drc=$drc antenna=$antenna regular_connectivity=$connectivity existing_instances_moved=$moved"
    if {$drc != 0 || $antenna >= $baseline_antenna || !$connectivity || $moved != 0} {error {Native closure acceptance criteria failed}}
    saveDesign repaired.enc
    puts ANTENNA_IMPROVEMENT_SAVED
}

if {[catch repair message details]} {
    puts stderr "ANTENNA_ERROR $message"
    puts stderr [dict get $details -errorinfo]
    exit 1
}
exit
