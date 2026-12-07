proc find_wire {net layer box} {
    set matches {}
    foreach wire [dbQuery -areas $box -layers $layer -objType wire] {
        if {[dbGet $wire.net.name] eq $net} {lappend matches $wire}
    }
    if {[llength $matches] != 1} {error "Expected one wire for $net on $layer in $box, got [llength $matches]"}
    return [lindex $matches 0]
}

proc print_region {stage box} {
    foreach layer {METAL5 METAL6} {
        foreach wire [dbQuery -areas $box -layers $layer -objType {wire pWire sWire}] {
            puts "MANUAL_WIRE $stage $layer net={[dbGet $wire.net.name]} box={[dbGet $wire.box]}"
        }
    }
    foreach via [dbQuery -areas $box -layers VIA56 -objType viaInst] {
        puts "MANUAL_VIA $stage net={[dbGet $via.net.name]} point={[dbGet $via.pt]}"
    }
}

proc clipped_vias {net point} {
    lassign $point x y
    set rect [list [expr {$x-0.01}] [expr {$y-0.01}] [expr {$x+0.01}] [expr {$y+0.01}]]
    set count 0
    foreach via [dbQuery -areas $rect -layers VIA56 -objType viaInst] {
        lassign [lindex [dbGet $via.pt] 0] vx vy
        if {[dbGet $via.net.name] eq $net && abs($vx-$x) < 0.001 && abs($vy-$y) < 0.001} {incr count}
    }
    return $count
}

proc read_text {path} {
    set f [open $path r]
    set text [read $f]
    close $f
    return $text
}

proc count_drc {report} {
    set text [read_text $report]
    if {[string first {No DRC violations were found} $text] >= 0} {return 0}
    if {[regexp {Total Violations\s*:\s*([0-9]+)} $text match count]} {return $count}
    error "Could not count DRC in $report"
}

proc regular_conn_ok {report} {
    set text [read_text $report]
    if {[string first {Found no problems or warnings} $text] >= 0} {return 1}
    set names {}
    foreach line [split $text \n] {
        if {[regexp {Net (\S+):} $line match name]} {lappend names $name}
    }
    return [expr {[lsort $names] eq {VDDPST VSSPST} &&
        [string first {2 total info(s)} $text] >= 0 &&
        [string first {2 Problem(s) (IMPVFC-98)} $text] >= 0 &&
        ![regexp -nocase {dangling|open|unconnected} $text]}]
}

proc probe {} {
    setMultiCpuUsage -localCpu 2
    restoreDesign ../../e0d09ec/candidates/1980_region1/final.enc.dat my_soc_top
    setMultiCpuUsage -localCpu 2
    set victim i_control/i_npu/FE_PHN5922_results_3_166
    set other i_control/i_npu/FE_OFN755_n_5487
    set region {1414.10 609.73 1415.58 612.76}
    set marker {1414.700 611.100 1414.980 611.380}
    verify_drc -check_only default -limit 100000 -report before_drc.rpt
    verifyConnectivity -type regular -error 100000 -report before_conn.rpt
    set baseline [count_drc before_drc.rpt]
    puts "MANUAL_BASELINE drc=$baseline regular_connectivity=[regular_conn_ok before_conn.rpt]"
    print_region before $region
    set wrong [find_wire $victim METAL5 $marker]
    if {[dbGet $wrong.box] ne {{1414.7 609.98 1414.98 612.5}}} {
        error "Unexpected original geometry: [dbGet $wrong.box]"
    }
    deselectAll
    dbSelectObj $wrong
    if {[dbGet selected] ne $wrong} {error {Wrong physical-wire selection}}
    setEditMode -type regular -nets [list $victim] -snap false -return_object_pointer true
    editCutWire -selected -lines {1414.40 610.6 1415.3 610.6 1414.40 611.88 1415.3 611.88}
    deselectAll
    set middle [find_wire $victim METAL5 $marker]
    lassign [lindex [dbGet $middle.box] 0] x0 y0 x1 y1
    if {$y0 < 610.45 || $y1 > 612.03} {error "Wire cut did not isolate the requested middle: [dbGet $middle.box]"}
    puts "MANUAL_MIDDLE [dbGet $middle.box]"
    dbSelectObj $middle
    if {[dbGet selected] ne $middle} {error {Wrong middle-wire selection}}
    editChangeLayer -layer_vertical METAL6
    deselectAll
    set bridge [find_wire $victim METAL6 $marker]
    if {[dbGet $bridge.width] < 0.439} {
        dbSelectObj $bridge
        setEditMode -unrestricted_regular_wire_width true
        editResize -keep_center_line 1 -to 0.44
        deselectAll
    }
    setEditMode -via_create_by viacell -via_cell_name VIA5 -via_type regular -via_auto_snap false -via_snap_to_intersection false
    foreach point {{1414.84 610.6} {1414.84 611.88}} {
        if {[clipped_vias $victim $point] == 0} {editAddVia {*}$point}
        if {[clipped_vias $victim $point] != 1} {error "Missing or duplicate regular VIA56 at $point"}
    }
    print_region after $region
    verify_drc -check_only default -limit 100000 -report after_drc.rpt
    verifyConnectivity -type regular -error 100000 -report after_conn.rpt
    verifyProcessAntenna -report after_antenna.rpt
    set after [count_drc after_drc.rpt]
    set old_pair_present 0
    foreach line [split [read_text after_drc.rpt] \n] {
        if {[string match {SHORT:*} $line] && [string first "$victim " $line] >= 0 && [string first "$other " $line] >= 0} {
            set old_pair_present 1
        }
    }
    set connect_ok [regular_conn_ok after_conn.rpt]
    puts "MANUAL_RESULT drc_before=$baseline drc_after=$after original_short_present=$old_pair_present regular_connectivity=$connect_ok"
    if {$after < $baseline && !$old_pair_present && $connect_ok} {
        saveDesign manual_lvs1_improved.enc
        puts MANUAL_IMPROVEMENT_SAVED
    }
}

if {[catch {probe} message]} {
    puts stderr "MANUAL_ERROR $message"
    exit 1
}
puts MANUAL_PROBE_COMPLETE
exit
