# Add local diodes on the four reported nets while retaining the existing routes.
proc add_local_diode {net sink_name layer diode} {
    set sink [dbGetInstByName $sink_name]
    if {$sink eq "0x0" || [dbGetNetByName $net] eq "0x0"} {
        error "Antenna ECO endpoint missing for $net"
    }
    lassign [lindex [dbGet $sink.box] 0] sink_x sink_y sink_right sink_top
    lassign [lindex [dbGet top.fPlan.coreBox] 0] core_left core_bottom core_right core_top
    set location {}
    set distance 1e30
    foreach row_offset {0 1 -1 2 -2 3 -3 4 -4} {
        set y [expr {$sink_y + 3.92*$row_offset}]
        if {$y < $core_bottom || $y+3.92 > $core_top} {continue}
        for {set step 0} {$step <= 128} {incr step} {
            set test_distance [expr {abs(3.92*$row_offset) + 0.56*$step}]
            if {$test_distance >= $distance} {break}
            foreach direction {1 -1} {
                set x [expr {$sink_x + 0.56*$direction*$step}]
                if {$x < $core_left || $x+1.12 > $core_right} {continue}
                set interior [list [expr {$x+0.01}] [expr {$y+0.01}] [expr {$x+1.11}] [expr {$y+3.91}]]
                set row [dbQuery -areas $interior -objType row]
                if {[llength $row] != 1} {continue}
                if {[llength [dbQuery -areas $interior -objType {inst pBlkg}]] == 0} {
                    set location [list $x $y]
                    set orientation [dbGet $row.orient]
                    set distance $test_distance
                    break
                }
            }
        }
    }
    if {[llength $location] != 2} {error "No local legal diode site for $net"}
    puts "LOCAL_ANTENNA_DIODE net=$net sink=$sink_name location=$location"
    addInst -cell ANTENNABWP7T -inst $diode -loc $location -ori $orientation -place_status placed
    attachTerm -noNewPort $diode I $net
    setAttribute -net $net -skip_routing false -top_preferred_routing_layer $layer -preferred_routing_layer_effort hard
}

verify_drc -check_only default -limit 100000 -report prefill_before_local_diodes_drc.rpt
set specs {
    {i_control/i_npu/CTS_526 {i_control/i_npu/i_array_deskew[0].delayed.delay_reg[6][7]} METAL3 i_control/i_npu/DIODE_CTS_526}
    {i_control/i_npu/FE_PHN8491_psum_4_119 {i_control/i_npu/psum_reg[4][119]} METAL3 i_control/i_npu/DIODE_PSUM_4_119}
    {{i_control/i_npu/psum[15][56]} i_control/i_npu/FE_PHC4666_psum_15_56 METAL5 i_control/i_npu/DIODE_PSUM_15_56}
    {i_control/i_npu/n_16585 {i_control/i_npu/ret2_reduced_reg[79]} METAL4 i_control/i_npu/DIODE_RET2_79}
}
foreach spec $specs {add_local_diode {*}$spec}
globalNetConnect VDD -type pgpin -pin VDD -all
globalNetConnect VSS -type pgpin -pin VSS -all
deselectAll
foreach spec $specs {selectNet [lindex $spec 0]}
setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -drouteFixAntenna true
ecoRoute -target
setNanoRouteMode -reset -routeSelectedNetOnly
deselectAll
verifyProcessAntenna -report prefill_after_local_diodes_antenna.rpt
verify_drc -check_only default -limit 100000 -report prefill_after_local_diodes_drc.rpt
saveDesign local_diode_prefill.enc
