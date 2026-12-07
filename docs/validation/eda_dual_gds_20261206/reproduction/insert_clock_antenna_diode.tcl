# Add a library antenna diode at the offending clock sink. Preserve all
# clock-tree instances and reconnect the new load with a pre-mask ECO.
set clock_net {i_control/i_npu/CTS_526}
set clock_sink {i_control/i_npu/i_array_deskew[0].delayed.delay_reg[6][7]}
set diode {i_control/i_npu/DIODE_CTS_526}
set sink [dbGetInstByName $clock_sink]
if {$sink eq "0x0" || [dbGetNetByName $clock_net] eq "0x0"} {
    error "Clock antenna ECO is not applicable to this checkpoint"
}
lassign [lindex [dbGet $sink.box] 0] sink_x sink_y sink_right sink_top
lassign [lindex [dbGet top.fPlan.coreBox] 0] core_left core_bottom core_right core_top
set location {}
for {set step 0} {$step <= 128 && [llength $location] == 0} {incr step} {
    foreach direction {1 -1} {
        set x [expr {$sink_x + 0.56*$direction*$step}]
        if {$x < $core_left || $x+1.12 > $core_right} {continue}
        set interior [list [expr {$x+0.01}] [expr {$sink_y+0.01}] [expr {$x+1.11}] [expr {$sink_y+3.91}]]
        if {[llength [dbQuery -areas $interior -objType row]] != 1} {continue}
        if {[llength [dbQuery -areas $interior -objType {inst pBlkg}]] == 0} {
            set location [list $x $sink_y]
            break
        }
    }
}
if {[llength $location] != 2} {error "No legal antenna diode site near the clock sink"}
puts "CLOCK_DIODE_SINK x=$sink_x y=$sink_y location=$location orient=[dbGet $sink.orient]"
addInst -cell ANTENNABWP7T -inst $diode -loc $location -ori [dbGet $sink.orient] -place_status placed
attachTerm -noNewPort $diode I $clock_net
globalNetConnect VDD -type pgpin -pin VDD -all
globalNetConnect VSS -type pgpin -pin VSS -all
set diode_inst [dbGetInstByName $diode]
if {[dbGet $diode_inst.pStatus] eq "unplaced"} {error "Clock antenna diode was not placed"}
setAttribute -net $clock_net -skip_routing false
setAttribute -net $clock_net -top_preferred_routing_layer METAL3 -preferred_routing_layer_effort hard
deselectAll
selectNet $clock_net
setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -drouteFixAntenna true
ecoRoute -target
setNanoRouteMode -reset -routeSelectedNetOnly
deselectAll
verifyProcessAntenna -report clock_diode_prefill_antenna.rpt
saveDesign clock_diode_prefill.enc
set fp [open clock_diode_prefill_antenna.rpt r]
set check_report [read $fp]
close $fp
if {[string first "$clock_net (" $check_report] >= 0} {error "Clock antenna remains after local diode routing"}
