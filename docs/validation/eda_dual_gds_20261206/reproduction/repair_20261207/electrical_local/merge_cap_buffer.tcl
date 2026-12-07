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

setMultiCpuUsage -localCpu 2
restoreDesign $::env(ECO_INPUT) my_soc_top
setMultiCpuUsage -localCpu 2
set driver {i_control/i_npu/FE_OFC2955_md_14}
set outnet {i_control/i_npu/FE_OFN127_md_14}
set master BUFFD2BWP7T
set inst [dbGetInstByName $driver]
if {$inst eq "0x0" || [dbGet $inst.cell.name] ne "BUFFD1BWP7T"} {error {Input buffer driver not as expected}}
lassign [lindex [dbGet $inst.box] 0] oldx oldy oldright oldtop
set nx 640.64
set ny 1194.48
set nr [expr {$nx+[dbGet [dbGet head.libCells.name $master -p].size_x]}]
set nu [expr {$ny+[dbGet [dbGet head.libCells.name $master -p].size_y]}]
if {abs($oldx-641.76)+abs($oldy-$ny)+abs($oldright-$nr)+abs($oldtop-$nu) > .002} {error {Input did not match validated DEF grid}}
set area [list [expr {$nx+.01}] [expr {$ny+.01}] [expr {$nr-.01}] [expr {$nu-.01}]]
set occup [dbQuery -areas $area -objType inst]
set rows [dbQuery -areas $area -objType row]
set blkg [dbQuery -areas $area -objType pBlkg]
if {$occup ne $inst || [llength $rows] != 1 || [llength $blkg] != 0} {
    error "New footprint is not legal: occ=$occup rows=$rows blkg=$blkg"
}
set orient [dbGet $inst.orient]
set nets [lsort -unique [dbGet -e $inst.instTerms.net.name]]
if {[llength $nets] != 2 || $outnet ni $nets} {error "Unexpected buffer nets $nets"}
puts "CAP_BUF_SITE old_bbox=[dbGet $inst.box] legal_bbox={[list $nx $ny $nr $nu]} orient=$orient nets=$nets"
checkPlace > before.placement.rpt
setEcoMode -batchMode true -updateTiming false -refinePlace false
help ecoChangeCell
ecoChangeCell -inst $driver -cell $master
placeInstance $driver $nx $ny $orient
setEcoMode -batchMode false
set after [dbGetInstByName $driver]
set box [lindex [dbGet $after.box] 0]
puts "CAP_BUF_AFTER master=[dbGet $after.cell.name] bbox=$box"
lassign $box ax ay ar au
if {[dbGet $after.cell.name] ne $master || abs($ax-$nx)+abs($ay-$ny)+abs($ar-$nr)+abs($au-$nu) > .002} {
    error {Buffer did not occupy the exact new row site}
}
if {[lsort -unique [dbGet -e $after.instTerms.net.name]] ne $nets} {error {Resize changed logical nets}}
globalNetConnect VDD -type pgpin -pin VDD -all
globalNetConnect VSS -type pgpin -pin VSS -all
deselectAll
foreach name $nets {dbSelectObj [dbGetNetByName $name]}
if {[llength [dbGet selected]] != 2} {error {Only two nets are permitted}}
setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -routeDesignFixClockNets true
setNanoRouteMode -routeWithTimingDriven false -drouteEndIteration 16 -drouteFixAntenna true -routeInsertAntennaDiode false
puts CAP_BUF_ROUTE_START
ecoRoute -target
puts CAP_BUF_ROUTE_DONE
setNanoRouteMode -reset -routeSelectedNetOnly
deselectAll
verify_drc -check_only default -limit 100000 -report cap_buf.drc.rpt
verifyProcessAntenna -report cap_buf.antenna.rpt
verifyConnectivity -type regular -error 100000 -report cap_buf.connectivity.rpt
verifyConnectivity -type special -net {VDD VSS} -allPGPinPort -error 100000 -report cap_buf.pg.rpt
checkPlace > cap_buf.placement.rpt
saveDesign cap_buf_size.enc
puts CAP_BUF_NATIVE_SAVED
proc read_text {path} {
    set fp [open $path]
    set text [read $fp]
    close $fp
    return $text
}
if {[string first {No DRC violations were found} [read_text cap_buf.drc.rpt]] < 0 ||
    [string first {No Violations Found} [read_text cap_buf.antenna.rpt]] < 0 ||
    [regexp {IMPVFC-9[24-7]} [read_text cap_buf.connectivity.rpt]] ||
    [string first {Found no problems or warnings.} [read_text cap_buf.pg.rpt]] < 0} {
    error CAP_BUF_GEOMETRY_REJECTED
}

if {![legal_place_report final_placement.rpt]} {error "Placement changed illegally"}
puts COMBINED_CAP_COMPLETE
exit
