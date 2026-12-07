set fp [open ../manual_bridge_probe.tcl r]
set code [read $fp]
close $fp
set boundary [string first "\nproc probe " $code]
if {$boundary < 0} {error {Cannot find audit helpers}}
eval [string range $code 0 [expr {$boundary - 1}]]

proc via56_at {net_ptr where} {
    lassign $where x y
    set box [list [expr {$x-0.01}] [expr {$y-0.01}] [expr {$x+0.01}] [expr {$y+0.01}]]
    set matches {}
    foreach via [dbQuery -areas $box -layers VIA56 -objType viaInst] {
        lassign [lindex [dbGet $via.pt] 0] vx vy
        if {[dbGet $via.net] eq $net_ptr && abs($vx-$x) < 0.001 && abs($vy-$y) < 0.001} {lappend matches $via}
    }
    return $matches
}

proc native_markers {report} {
    set markers {}
    set pending {}
    foreach line [split [read_text $report] \n] {
        if {[regexp {^(SHORT|SPACING): .*Regular Wire of Net (\S+) & Regular Wire of Net (\S+)\s+\( (METAL[2-6]) \)} $line match kind first second layer]} {
            set pending [list $kind $layer [lsort [list $first $second]]]
        } elseif {[llength $pending] && [string match {Bounds :*} $line]} {
            lappend markers [concat $pending [list [string trim $line]]]
            set pending {}
        }
    }
    if {[llength $markers] != [count_drc $report]} {error "Unsupported DRC marker report in $report"}
    return $markers
}

proc spacing_edit {} {
    setMultiCpuUsage -localCpu 2
    restoreDesign ../manual_lvs3_improved.enc.dat my_soc_top
    setMultiCpuUsage -localCpu 2
    set low {i_control/i_npu/psum[0][3]}
    set low_ptr [dbGetNetByName $low]
    set via_net i_control/i_npu/FE_PDN10759_psum_11_7
    set via_ptr [dbGetNetByName $via_net]
    set upper i_control/i_npu/FE_PHN5948_results_2_167
    set original_rect {1484.14 609.37 1490.02 609.65}
    set target_rect {1484.14 609.31 1490.02 609.59}
    set original_via {1485.4 610.12}
    set new_via {1485.4 610.06}
    verify_drc -check_only default -limit 100000 -report spacing_before_drc.rpt
    verifyConnectivity -type regular -error 100000 -report spacing_before_conn.rpt
    set baseline [count_drc spacing_before_drc.rpt]
    if {![regular_conn_ok spacing_before_conn.rpt]} {error {Unexpected starting regular connectivity}}

    # Reject metal intersections before the move. The foundry/Innovus distance rules
    # govern corner spacing, verified separately by the full-chip marker diff.
    set obstacles {}
    foreach p [dbQuery -areas $target_rect -layers METAL5 -objType {wire pWire sWire viaInst}] {
        if {[dbGet $p.net] ne $low_ptr} {lappend obstacles [list [dbGet $p.net.name] [dbGet $p.box]]}
    }
    puts "MANUAL_SPACING_CLEARANCE obstacles={$obstacles}"
    if {[llength $obstacles]} {error {The lower segment would intersect an unrelated route}}
    set targets {}
    foreach wire [dbQuery -areas $original_rect -layers METAL5 -objType wire] {
        if {[dbGet $wire.net] eq $low_ptr && [lindex [dbGet $wire.box] 0] eq $original_rect} {lappend targets $wire}
    }
    if {[llength $targets] != 1} {error {Unable to select exactly one lower M5 wire}}
    set wire [lindex $targets 0]
    setEditMode -type regular -snap false -via_auto_snap false -return_object_pointer true
    deselectAll
    dbSelectObj $wire
    if {[dbGet selected] ne $wire} {error {Unexpected physical wire selection}}
    editMove -dx 0 -dy -0.06
    deselectAll
    set moved {}
    foreach wire [dbQuery -areas $target_rect -layers METAL5 -objType wire] {
        if {[dbGet $wire.net] eq $low_ptr && [lindex [dbGet $wire.box] 0] eq $target_rect} {lappend moved $wire}
    }
    if {[llength $moved] != 1} {error {Lower M5 wire did not move to the requested geometry}}
    puts "MANUAL_SPACING_WIRE_MOVED net={$low} from={$original_rect} to={$target_rect}"

    set before_vias [via56_at $via_ptr $original_via]
    if {[llength $before_vias] != 1 || [llength [via56_at $via_ptr $new_via]] != 0} {error {Unexpected VIA56 geometry}}
    set via [lindex $before_vias 0]
    dbSelectObj $via
    if {[dbGet selected] ne $via} {error {Unexpected physical VIA56 selection}}
    editMove -to $new_via
    deselectAll
    if {[llength [via56_at $via_ptr $original_via]] != 0 || [llength [via56_at $via_ptr $new_via]] != 1} {
        error {VIA56 did not move to the requested point}
    }
    puts "MANUAL_SPACING_VIA_MOVED net={$via_net} from={$original_via} to={$new_via}"

    # Complete only the opened joins on the two modified nets.
    deselectAll
    dbSelectObj [list $low_ptr $via_ptr]
    if {[llength [dbGet selected]] != 2} {error {Unexpected ECO net selection count}}
    setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -routeDesignFixClockNets true
    setNanoRouteMode -routeDesignRouteClockNetsFirst false -drouteEndIteration 16
    routeDesign -selected
    deselectAll

    verify_drc -check_only default -limit 100000 -report spacing_after_drc.rpt
    verifyConnectivity -type regular -error 100000 -report spacing_after_conn.rpt
    verifyProcessAntenna -report spacing_after_antenna.rpt
    set after [count_drc spacing_after_drc.rpt]
    set old_pair_present 0
    foreach line [split [read_text spacing_after_drc.rpt] \n] {
        if {[string match {SPACING:*} $line] && [string first "$via_net " $line] >= 0 && [string first "$upper " $line] >= 0} {
            set old_pair_present 1
        }
    }
    set conn_ok [regular_conn_ok spacing_after_conn.rpt]
    set old [native_markers spacing_before_drc.rpt]
    set added {}
    foreach marker [native_markers spacing_after_drc.rpt] {
        if {[lsearch -exact $old $marker] < 0} {lappend added $marker}
    }
    puts "MANUAL_SPACING_RESULT drc_before=$baseline drc_after=$after original_spacing_present=$old_pair_present regular_connectivity=$conn_ok new_markers={$added}"
    if {$after < $baseline && !$old_pair_present && $conn_ok && ![llength $added] &&
            [string first {No Violations Found} [read_text spacing_after_antenna.rpt]] >= 0} {
        saveDesign manual_lvs3_spacing1_improved.enc
        puts MANUAL_SPACING_IMPROVEMENT_SAVED
    }
}

if {[catch {spacing_edit} message]} {puts stderr "MANUAL_SPACING_ERROR $message"; exit 1}
puts MANUAL_SPACING_COMPLETE
exit
