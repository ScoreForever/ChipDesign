# Reuse audit helpers without running the unrelated bridge trial.
set fp [open manual_bridge_probe.tcl r]
set code [read $fp]
close $fp
set boundary [string first "\nproc probe " $code]
if {$boundary < 0} {error {Cannot find audit helpers}}
eval [string range $code 0 [expr {$boundary - 1}]]

proc via_at {net_ptr where} {
    lassign $where x y
    set box [list [expr {$x-0.01}] [expr {$y-0.01}] [expr {$x+0.01}] [expr {$y+0.01}]]
    set matches {}
    foreach via [dbQuery -areas $box -layers VIA45 -objType viaInst] {
        lassign [lindex [dbGet $via.pt] 0] vx vy
        if {[dbGet $via.net] eq $net_ptr && abs($vx-$x) < 0.001 && abs($vy-$y) < 0.001} {
            lappend matches $via
        }
    }
    return $matches
}

proc inspect_via_move_region {stage box} {
    foreach layer {METAL4 METAL5} {
        foreach wire [dbQuery -areas $box -layers $layer -objType {wire pWire sWire}] {
            puts "MANUAL_VIA_NEAR_WIRE $stage $layer net={[dbGet $wire.net.name]} box={[dbGet $wire.box]}"
        }
    }
    foreach layer {VIA34 VIA45} {
        foreach via [dbQuery -areas $box -layers $layer -objType viaInst] {
            puts "MANUAL_VIA_NEAR_CUT $stage $layer net={[dbGet $via.net.name]} pt={[dbGet $via.pt]}"
        }
    }
}

proc repair_via_move {} {
    setMultiCpuUsage -localCpu 2
    restoreDesign ../../e0d09ec/candidates/1980_region1/final.enc.dat my_soc_top
    setMultiCpuUsage -localCpu 2
    set victim {i_control/i_npu/ret2_reduced[135]}
    set other i_control/i_npu/FE_PHN9575_ret2_reduced_8
    set victim_ptr [dbGetNetByName $victim]
    if {$victim_ptr eq "0x0" || $victim_ptr eq {}} {error "Missing net $victim"}
    set old_pt {1524.6 570.92}
    set new_pt {1524.6 569.8}
    set region {1524.12 569.30 1525.08 571.42}
    set marker {1524.460 570.220 1524.740 570.500}
    verify_drc -check_only default -limit 100000 -report via_before_drc.rpt
    verifyConnectivity -type regular -error 100000 -report via_before_conn.rpt
    set baseline [count_drc via_before_drc.rpt]
    if {![regular_conn_ok via_before_conn.rpt]} {error {Unexpected starting regular connectivity}}
    inspect_via_move_region before $region
    set old_vias [via_at $victim_ptr $old_pt]
    if {[llength $old_vias] != 1 || [llength [via_at $victim_ptr $new_pt]] != 0} {error {Unexpected old/new VIA45 geometry}}
    set existing [lindex $old_vias 0]
    setEditMode -type regular -nets [list $victim] -snap false -via_auto_snap false -return_object_pointer true
    deselectAll
    dbSelectObj $existing
    if {[dbGet selected] ne $existing} {error {Wrong physical VIA45 selection}}
    editMove -to $new_pt
    deselectAll
    if {[llength [via_at $victim_ptr $old_pt]] != 0 || [llength [via_at $victim_ptr $new_pt]] != 1} {
        error {Via was not moved exactly between the expected coordinates}
    }
    puts "MANUAL_VIA_MOVED net={$victim} from={$old_pt} to={$new_pt}"
    set selected_wires {}
    foreach wire [dbQuery -areas $marker -layers METAL5 -objType wire] {
        if {[dbGet $wire.net] eq $victim_ptr && [dbGet $wire.box] eq {{1524.46 569.66 1524.74 571.06}}} {
            lappend selected_wires $wire
        }
    }
    if {[llength $selected_wires] != 1} {error {Original vertical shorted wire no longer has the expected geometry}}
    set redundant [lindex $selected_wires 0]
    dbSelectObj $redundant
    if {[dbGet selected] ne $redundant} {error {Wrong physical wire selection}}
    editDelete -selected -object_type Wire
    deselectAll
    if {[llength [via_at $victim_ptr $new_pt]] == 0} {
        # The original DEF uses the standard VIA4 cell at the old location.
        setEditMode -via_create_by viacell -via_cell_name VIA4 -via_cut_layer VIA45 -via_type regular
        editAddVia {*}$new_pt
    }
    if {[llength [via_at $victim_ptr $new_pt]] != 1} {error {Wire deletion also removed the relocated VIA45}}
    inspect_via_move_region after $region
    verify_drc -check_only default -limit 100000 -report via_after_drc.rpt
    verifyConnectivity -type regular -error 100000 -report via_after_conn.rpt
    verifyProcessAntenna -report via_after_antenna.rpt
    set after [count_drc via_after_drc.rpt]
    set pair_present 0
    foreach line [split [read_text via_after_drc.rpt] \n] {
        if {[string match {SHORT:*} $line] && [string first "$victim " $line] >= 0 && [string first "$other " $line] >= 0} {set pair_present 1}
    }
    set conn_ok [regular_conn_ok via_after_conn.rpt]
    puts "MANUAL_VIA_RESULT drc_before=$baseline drc_after=$after original_short_present=$pair_present regular_connectivity=$conn_ok"
    if {$after < $baseline && !$pair_present && $conn_ok} {
        saveDesign manual_lvs3_improved.enc
        puts MANUAL_VIA_IMPROVEMENT_SAVED
    }
}

if {[catch {repair_via_move} message]} {puts stderr "MANUAL_VIA_ERROR $message"; exit 1}
puts MANUAL_VIA_PROBE_COMPLETE
exit
