# Open a short interval on each antenna-sensitive wire so the router can add a layer jumper.
proc occupied {box layer} {
    return [llength [dbQuery -areas $box -layers $layer -objType {wire pWire sWire viaInst sViaInst}]]
}
proc segment {net level anchor} {
    set layer METAL$level
    set upper METAL[expr {$level+1}]
    set best {}
    set nearest 1e30
    foreach length {2.80 2.24 1.68} {
        foreach wire [dbGet -e $net.wires] {
            if {[dbGet $wire.layer.name] ne $layer} {continue}
            lassign [lindex [dbGet $wire.box] 0] x0 y0 x1 y1
            set h [expr {$x1-$x0 > $y1-$y0}]
            if {$h} {set low $x0; set high $x1; set c [expr {($y0+$y1)/2}]} else {set low $y0; set high $y1; set c [expr {($x0+$x1)/2}]}
            for {set a [expr {$low+1.26}]} {$a+$length+1.0 < $high} {set a [expr {$a+0.56}]} {
                set b [expr {$a+$length}]
                if {$h} {set first [list $a $c]; set last [list $b $c]} else {set first [list $c $a]; set last [list $c $b]}
                lassign $first sx sy
                lassign $last ex ey
                set occ [list [expr {$sx-0.58}] [expr {$sy-0.58}] [expr {$ex+0.58}] [expr {$ey+0.58}]]
                if {[occupied $occ $upper]} {continue}
                set cutbox [list [expr {$sx-0.14}] [expr {$sy-0.14}] [expr {$ex+0.14}] [expr {$ey+0.14}]]
                if {[llength [dbQuery -areas $cutbox -layers $layer -objType {wire viaInst}]]!=1} {continue}
                set result [list $wire $h $sx $sy $ex $ey]
                if {$anchor eq {}} {return $result}
                lassign $anchor ax ay
                set distance [expr {abs($sx-$ax)+abs($sy-$ay)}]
                if {$distance < $nearest} {set nearest $distance; set best $result}
            }
        }
    }
    return $best
}
proc run {} {
    restoreDesign $::env(JUMP_INPUT) my_soc_top
    setMultiCpuUsage -localCpu 2
    set blocks {}
    set nets {}
    foreach {name level} {
        {i_control/wd[30]} 3
        i_control/i_npu/FE_PHN6576_psum_0_66 5
        i_control/i_npu/FE_PHN5027_psum_13_83 4
        i_control/FE_OFN146_i_activation_i_store_sram_wdata_28 5
    } {
        set net [dbGetNetByName $name]
        if {$net eq "0x0"} {error "Unknown target net $name"}
        set bridge [info exists ::env(JUMP_BRIDGE)]
        if {$bridge && $level != 3} {continue}
        set anchor {}
        set wide [info exists ::env(JUMP_WIDE)]
        if {$wide} {
            if {[string match *psum* $name]} {continue}
            if {$level==5} {set anchor {1034.88 1249.36}} else {set anchor {1533.84 559.44}}
        }
        set rect [segment $net $level $anchor]
        if {![llength $rect]} {puts "JUMPER_NO_WINDOW net=$name"; continue}
        lassign $rect original horiz sx sy ex ey
        set layer METAL$level
        set points {}
        foreach {x y} [list $sx $sy $ex $ey] {
            if {$horiz} {lappend points $x [expr {$y-.5}] $x [expr {$y+.5}]} else {lappend points [expr {$x-.5}] $y [expr {$x+.5}] $y}
        }
        puts "JUMPER_TARGET net=$name layer=$layer from={$sx $sy} to={$ex $ey}"
        setEditMode -type regular -nets [list $name] -snap false
        deselectAll
        dbSelectObj $original
        editCutWire -selected -lines $points
        deselectAll
        set cx [expr {($sx+$ex)/2}]
        set cy [expr {($sy+$ey)/2}]
        set mid [list [expr {$cx-.015}] [expr {$cy-.015}] [expr {$cx+.015}] [expr {$cy+.015}]]
        set w [dbQuery -areas $mid -layers $layer -objType wire]
        if {[llength $w] != 1 || [dbGet $w.net] ne $net} {error "Unexpected cut on $name"}
        lassign [lindex [dbGet $w.box] 0] x0 y0 x1 y1
        if {$x1-$x0 > $ex-$sx+0.35 || $y1-$y0 > $ey-$sy+0.35} {error "Cut was not confined on $name"}
        dbSelectObj $w
        if {$bridge} {
            set upper METAL[expr {$level+1}]
            editChangeLayer -layer_horizontal $upper -layer_vertical $upper
        } else {
            editDelete -selected -type Regular -use SIGNAL
        }
        deselectAll
        if {$bridge} {
            set via_layer VIA${level}[expr {$level+1}]
            set via_name VIA$level
            setEditMode -type regular -layer_horizontal $upper -layer_vertical $layer -snap false -via_create_by viacell -via_cell_name $via_name -via_type regular -via_auto_snap false -via_snap_to_intersection false
            set made 0
            foreach {x y} [list $sx $sy $ex $ey] {
                set point [list [expr {$x-.01}] [expr {$y-.01}] [expr {$x+.01}] [expr {$y+.01}]]
                set found {}
                foreach attempt {check add recheck} {
                    if {$attempt eq "add"} {editAddVia $x $y}
                    foreach via [dbQuery -areas $point -layers $via_layer -objType viaInst] {
                        if {[dbGet $via.net] eq $net} {set found $via; break}
                    }
                    if {$found ne {}} {break}
                }
                if {$found ne {}} {incr made}
            }
            puts "JUMPER_EXPLICIT layer=$upper vias=$made expected=2"
            if {$made == 2} {continue}
        }
        set block ANT_JUMP_[llength $nets]
        set dx 0.21
        set dy 0.21
        if {$wide && $horiz} {set dy 3.22}
        if {$wide && !$horiz} {set dx 3.22}
        createRouteBlk -name $block -box [list [expr {$cx-$dx}] [expr {$cy-$dy}] [expr {$cx+$dx}] [expr {$cy+$dy}]] -layer $layer
        lappend blocks $block
        lappend nets $net
    }
    if {[llength $nets]} {
        dbSelectObj $nets
        setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -drouteEndIteration 24 -drouteFixAntenna true -routeInsertAntennaDiode false
        ecoRoute -target
    }
    deselectAll
    foreach block $blocks {deleteRouteBlk -name $block}
    verify_drc -check_only default -limit 100000 -report drc.rpt
    verifyConnectivity -type regular -error 100000 -report conn.rpt
    verifyProcessAntenna -report antenna.rpt
    checkPlace placement.rpt -ignoreOutOfCore
    saveDesign jumped.enc
    puts JUMPER_DONE
}
if {[catch {run} msg options]} {puts stderr [dict get $options -errorinfo]; exit 1}
exit
