setMultiCpuUsage -localCpu 2
restoreDesign $env(CAP_BASE) my_soc_top
setMultiCpuUsage -localCpu 2
set oldnet $env(CAP_NET)
set fa $env(CAP_DRIVER)
set tag $env(CAP_TAG)
set master INVD1BWP7T
set site1 $env(CAP_SITE_1)
set site2 $env(CAP_SITE_2)
set orient1 $env(CAP_ORIENT_1)
set orient2 $env(CAP_ORIENT_2)
set cp [dbGet head.libCells.name $master -p]
if {$cp eq "0x0"} {error {No INVD1 master}}
set width [dbGet $cp.size_x]
set height [dbGet $cp.size_y]
if {abs($width-1.68)+abs($height-3.92) > .002} {error {Unexpected compact inverter geometry}}
proc assert_site {where width height} {
    lassign $where x y orient
    set interior [list [expr {$x+.01}] [expr {$y+.01}] [expr {$x+$width-.01}] [expr {$y+$height-.01}]]
    set rows [dbQuery -areas $interior -objType row]
    if {[llength $rows] != 1 ||
        [llength [dbQuery -areas $interior -objType inst]] != 0 ||
        [llength [dbQuery -areas $interior -objType pBlkg]] != 0} {
        error "Illegal inverter site $where"
    }
    return [dbGet [lindex $rows 0].orient]
}
set site1 [lreplace $site1 2 2 [assert_site $site1 $width $height]]
set site2 [lreplace $site2 2 2 [assert_site $site2 $width $height]]
set orient1 [expr {[lindex $site1 2] eq {R0} ? {MY} : {R180}}]
set orient2 [expr {[lindex $site2 2] eq {R0} ? {MY} : {R180}}]
foreach site [list $site1 $site2] orient [list $orient1 $orient2] {
    set row_orient [lindex $site 2]
    if {($row_orient eq {R0} && $orient ni {R0 MY}) ||
        ($row_orient eq {MX} && $orient ni {MX R180})} {
        error "Wrong ECO rail orientation $site $orient"
    }
}
proc term_named {name pin} {
    set obj [dbGetInstByName $name]
    if {$obj eq "0x0"} {error "No instance $name"}
    foreach t [dbGet -e $obj.instTerms] {
        if {[lindex [split [lindex [dbGet $t.name] 0] /] end] eq $pin} {return $t}
    }
    error "No pin $pin on $name"
}
set driver_pin $env(CAP_PIN)
set fa_term [term_named $fa $driver_pin]
set before [lsort [dbGet -e [dbGetNetByName $oldnet].instTerms.name]]
if {[llength $before] != $env(CAP_TERMS) || [lindex [dbGet $fa_term.net.name] 0] ne $oldnet} {error "Unexpected FA topology $before"}
set expected_sinks [list $env(BRANCH_SINK)]
if {$env(BRANCH_SINK) ni $before} {error {The planned remote branch is absent}}
set kept [lmap pin $before {if {$pin in $expected_sinks} {continue};set pin}]
checkPlace > before.placement.rpt
setEcoMode -batchMode true -updateTiming false -refinePlace false
set pair_xy [concat [lrange $site1 0 1] [lrange $site2 0 1]]
puts "CAP_PAIR_SITE plan=$site1,$site2 sinks=[llength $expected_sinks]"
ecoAddRepeater -term $expected_sinks -cell $master -name $tag -newNetName ${tag}_NET -loc $pair_xy
proc only_other {net known} {
    set others {}
    foreach t [dbGet -e $net.instTerms] {
        if {[lindex [dbGet $t.name] 0] ne $known} {lappend others $t}
    }
    if {[llength $others] != 1} {error "Expected a unique inverter sink for $known"}
    return [lindex $others 0]
}
set n1 [dbGet [term_named $fa $driver_pin].net]
set inputs [lsort [dbGet -e $n1.instTerms.name]]
set new_input [lmap pin $inputs {if {$pin in $kept} {continue}; set pin}]
if {[llength $new_input]!=1 || [lsort [concat $kept $new_input]] ne $inputs} {
    error "Branch ECO altered a kept terminal: $inputs"
}
set i1 [join [lrange [split [lindex $new_input 0] /] 0 end-1] /]
if {[dbGet [term_named $i1 I].net] ne $n1} {error {Unexpected input net of first inverter}}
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
    error {The original fanout endpoints are not behind exactly two inverters}
}
foreach name [list $i1 $i2] site [list $site1 $site2] orient [list $orient1 $orient2] {
    lassign $site x y row_orient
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


verify_drc -check_only default -limit 100000 -report first.drc.rpt
proc read_text {path} {
    set f [open $path]; set t [read $f]; close $f; return $t
}
if {[string first {No DRC violations were found} [read_text first.drc.rpt]] < 0} {
    foreach site [list $site1 $site2] {
        lassign $site x y
        set box [list [expr {$x-1.4}] [expr {$y-0.7}] [expr {$x+3.1}] [expr {$y+4.8}]]
        ecoRoute -fix_drc $box
    }
}
verify_drc -check_only default -limit 100000 -report final.drc.rpt
verifyProcessAntenna -report final.antenna.rpt
verifyConnectivity -type regular -error 100000 -report final.connectivity.rpt
verifyConnectivity -type special -net {VDD VSS} -allPGPinPort -error 100000 -report final.pg.rpt
checkPlace final.placement.rpt -ignoreOutOfCore
saveDesign cap_pair.enc
proc checked_connectivity {path} {
    set report [read_text $path]
    set rails [regexp -all -inline {Net \S+:} $report]
    return [expr {[string first {Found no problems or warnings} $report]>=0 ||
      ([lsort $rails] eq {{Net VDDPST:} {Net VSSPST:}} &&
       [string first {2 total info(s)} $report]>=0 &&
       ![regexp -nocase {dangling|open|unconnected} $report])}]
}
proc checked_placement {path} {
    set report [read_text $path]
    if {![regexp {Number of Unplaced Instances\s*=\s*0\s} $report]} {return 0}
    if {[regexp {Total instances with placement violations:\s*(\d+)} $report match count] && $count != 0} {return 0}
    foreach {match category} [regexp -all -inline {set (pchk\w+List)} $report] {
        if {$category ne {pchkIoOverlapList}} {return 0}
    }
    return 1
}
if {[string first {No DRC violations were found} [read_text final.drc.rpt]] < 0 ||
    [string first {No Violations Found} [read_text final.antenna.rpt]] < 0 ||
    ![checked_connectivity final.connectivity.rpt] ||
    [string first {Found no problems or warnings.} [read_text final.pg.rpt]] < 0 ||
    ![checked_placement final.placement.rpt]} {
    puts CAP_PAIR_NATIVE_REJECTED
    exit 2
}
set f [open native.ok w]; puts $f OK; close $f
puts CAP_PAIR_NATIVE_COMPLETE
exit
