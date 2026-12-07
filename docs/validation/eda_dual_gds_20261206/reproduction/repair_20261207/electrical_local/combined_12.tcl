setMultiCpuUsage -localCpu 2
restoreDesign ../../root/combined_10/cap_buf_size.enc.dat my_soc_top
setMultiCpuUsage -localCpu 2
set oldnet {i_control/i_npu/n_16520}
set fa {i_control/i_npu/add_1269_125_I7_g422}
set tag CAP_FA422_INV
set master INVD1BWP7T
set site1 {213.92 1774.64 MX}
set site2 {232.96 1739.36 R0}
set cp [dbGet head.libCells.name $master -p]
if {$cp eq "0x0"} {error {No INVD1 master}}
set width [dbGet $cp.size_x]
set height [dbGet $cp.size_y]
if {abs($width-1.68)+abs($height-3.92) > .002} {error {Unexpected compact inverter geometry}}
proc assert_site {where width height} {
    lassign $where x y orient
    set interior [list [expr {$x+.01}] [expr {$y+.01}] [expr {$x+$width-.01}] [expr {$y+$height-.01}]]
    set rows [dbQuery -areas $interior -objType row]
    if {[llength $rows] != 1 || [dbGet [lindex $rows 0].orient] ne $orient ||
        [llength [dbQuery -areas $interior -objType inst]] != 0 ||
        [llength [dbQuery -areas $interior -objType pBlkg]] != 0} {
        error "Illegal inverter site $where"
    }
}
assert_site $site1 $width $height
assert_site $site2 $width $height
proc term_named {name pin} {
    set obj [dbGetInstByName $name]
    if {$obj eq "0x0"} {error "No instance $name"}
    foreach t [dbGet -e $obj.instTerms] {
        if {[lindex [split [lindex [dbGet $t.name] 0] /] end] eq $pin} {return $t}
    }
    error "No pin $pin on $name"
}
set fa_term [term_named $fa S]
set before [lsort [dbGet -e [dbGetNetByName $oldnet].instTerms.name]]
if {[llength $before] != 18 || [dbGet $fa_term.net.name] ne $oldnet} {error "Unexpected FA topology $before"}
set expected_sinks {}
foreach term $before {if {$term ne "$fa/S"} {lappend expected_sinks $term}}
checkPlace > before.placement.rpt
setEcoMode -batchMode true -updateTiming false -refinePlace false
set pair_xy [concat [lrange $site1 0 1] [lrange $site2 0 1]]
puts "CAP_PAIR_SITE plan=$site1,$site2 sinks=[llength $expected_sinks]"
ecoAddRepeater -net $oldnet -cell $master -name $tag -newNetName CAP_FA422_NET -loc $pair_xy
proc only_other {net known} {
    set others {}
    foreach t [dbGet -e $net.instTerms] {
        if {[lindex [dbGet $t.name] 0] ne $known} {lappend others $t}
    }
    if {[llength $others] != 1} {error "Expected a unique inverter sink for $known"}
    return [lindex $others 0]
}
set n1 [dbGet [term_named $fa S].net]
set sink1 [only_other $n1 "$fa/S"]
set i1 [lindex [dbGet $sink1.inst.name] 0]
set n2 [dbGet [term_named $i1 ZN].net]
set sink2 [only_other $n2 "$i1/ZN"]
set i2 [lindex [dbGet $sink2.inst.name] 0]
set n3 [dbGet [term_named $i2 ZN].net]
set after_sinks {}
foreach term [lsort [dbGet -e $n3.instTerms.name]] {if {$term ne "$i2/ZN"} {lappend after_sinks $term}}
if {$expected_sinks ne $after_sinks ||
    [dbGet [dbGetInstByName $i1].cell.name] ne $master ||
    [dbGet [dbGetInstByName $i2].cell.name] ne $master ||
    $i1 eq $i2} {
    error {The original 17 FA fanout endpoints are not behind exactly two inverters}
}
foreach name [list $i1 $i2] site [list $site1 $site2] {
    lassign $site x y orient
    placeInstance $name $x $y $orient
    set inst [dbGetInstByName $name]
    lassign [lindex [dbGet $inst.box] 0] ax ay ux uy
    if {abs($ax-$x)+abs($ay-$y)>.002 || [dbGet $inst.orient] ne $orient} {error "Wrong ECO inverter site $name"}
    puts "CAP_PAIR_PLACED $name bbox=[dbGet $inst.box] orient=$orient"
}
setEcoMode -batchMode false
globalNetConnect VDD -type pgpin -pin VDD -all
globalNetConnect VSS -type pgpin -pin VSS -all
deselectAll
foreach p [list $n1 $n2 $n3] {
    puts "CAP_PAIR_NET [dbGet $p.name] terms=[llength [dbGet -e $p.instTerms]]"
    dbSelectObj $p
}
if {[llength [dbGet selected]] != 3} {error {Only three isolated ECO nets may be routed}}
setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -routeDesignFixClockNets true
setNanoRouteMode -routeWithTimingDriven false -drouteEndIteration 16 -drouteFixAntenna true -routeInsertAntennaDiode false
puts CAP_PAIR_ROUTE_START
ecoRoute -target
puts CAP_PAIR_ROUTE_DONE
setNanoRouteMode -reset -routeSelectedNetOnly
deselectAll

# Mirror each new inverter in X while retaining its original legal row's
# power-rail orientation, bbox, and logical connectivity.
set specs {
    {i_control/i_npu/FE_ECOC0_n_16520 213.92 1774.64 MX R180}
    {i_control/i_npu/FE_ECOC1_n_16520 232.96 1739.36 R0 MY}
}
set nlist {}
foreach spec $specs {
    lassign $spec name x y expected next
    set p [dbGetInstByName $name]
    if {$p eq "0x0" || [dbGet $p.cell.name] ne {INVD1BWP7T} || [dbGet $p.orient] ne $expected} {
        error "Unexpected input inverter $name"
    }
    set bbox [dbGet $p.box]
    lappend nlist {*}[dbGet -e $p.instTerms.net.name]
    placeInstance $name $x $y $next
    set p [dbGetInstByName $name]
    if {[dbGet $p.box] ne $bbox || [dbGet $p.orient] ne $next} {error "Illegal mirror attempt $name"}
    puts "CAP_PAIR_MIRRORED $name $bbox $next"
}
set nlist [lsort -unique $nlist]
set expected [lsort {i_control/i_npu/n_16520 i_control/i_npu/FE_ECON0_n_16520 i_control/i_npu/FE_ECON1_n_16520}]
if {$nlist ne $expected} {error "Unexpected routing selection: $nlist"}
deselectAll
foreach name $nlist {dbSelectObj [dbGetNetByName $name]}
setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -routeDesignFixClockNets true
setNanoRouteMode -routeWithTimingDriven false -drouteEndIteration 16 -drouteFixAntenna true -routeInsertAntennaDiode false
ecoRoute -target
setNanoRouteMode -reset -routeSelectedNetOnly
deselectAll
verify_drc -check_only default -limit 100000 -report flip_first.drc.rpt
proc read_text {path} {
    set f [open $path];set t [read $f];close $f;return $t
}
if {[string first {No DRC violations were found} [read_text flip_first.drc.rpt]] < 0} {
    ecoRoute -fix_drc {212.5 1774.0 216.8 1779.1}
    ecoRoute -fix_drc {232.4 1738.9 235.2 1744.0}
}
verify_drc -check_only default -limit 100000 -report flip.drc.rpt
verifyProcessAntenna -report flip.antenna.rpt
verifyConnectivity -type regular -error 100000 -report flip.connectivity.rpt
verifyConnectivity -type special -net {VDD VSS} -allPGPinPort -error 100000 -report flip.pg.rpt
checkPlace > flip.placement.rpt
saveDesign cap_fa_pair_flip.enc

checkPlace final_placement.rpt -ignoreOutOfCore
proc electrical_native_bad {} {
    if {[string first {No DRC violations were found} [read_text flip.drc.rpt]] < 0} {return true}
    if {[string first {No Violations Found} [read_text flip.antenna.rpt]] < 0} {return true}
    if {[regexp {IMPVFC-9[24-7]} [read_text flip.connectivity.rpt]]} {return true}
    if {[string first {Found no problems or warnings.} [read_text flip.pg.rpt]] < 0} {return true}
    if {[regexp -nocase {instance.{0,70}overlap.{0,70}blockage|placement blockage|standard cells overlap} [read_text final_placement.rpt]]} {return true}
    return false
}
if {[electrical_native_bad]} {
    puts COMBINED_12_NATIVE_REJECTED
    exit 2
}
set f [open native.ok w];puts $f OK;close $f
puts COMBINED_12_NATIVE_COMPLETE
exit
