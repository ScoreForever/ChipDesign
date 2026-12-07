# Keep the priority net's M3+ trunk while repairing stale terminal access on M1.
proc trial {} {
    restoreDesign ../timing/inc_setup/setup_incremental.enc.dat my_soc_top
    setMultiCpuUsage -localCpu 2
    set name i_control/i_npu/n_4750
    set net [dbGetNetByName $name]
    set window {429.0 1329.6 430.6 1331.3}
    set target {}
    foreach w [dbQuery -areas $window -layers METAL2 -objType wire] {
        if {[dbGet $w.net] eq $net} {
            if {[lindex [dbGet $w.box] 0] eq {429.66 1330.14 429.94 1332.1}} {lappend target $w}
        }
    }
    if {[llength $target]!=1} {error "Unexpected M1 access geometry"}
    foreach term [dbGet -e $net.instTerms] {
        puts "ACCESS_TERM [dbGet $term.name] [dbGet $term.inst.box] [dbGet $term.inst.orient]"
    }
    foreach v [dbQuery -areas $window -layers VIA12 -objType viaInst] {
        if {[dbGet $v.net] eq $net && [lindex [dbGet $v.pt] 0] eq {429.8 1330.28}} {puts "ACCESS_VIA [dbGet $v.pt]"; lappend target $v}
    }
    if {[llength $target]!=2} {error "Cannot authenticate the old via and terminal wire"}
    foreach w [dbQuery -areas $window -layers METAL2 -objType wire] {
        if {[dbGet $w.net] eq $net} {puts "ACCESS_M2 [dbGet $w.box]"}
    }
    # The M1 polygon is the old via's enclosure; remove its via and M2 terminal stub.
    deselectAll
    dbSelectObj $target
    editDelete -selected -type Regular -use SIGNAL
    deselectAll
    verifyConnectivity -type regular -error 100000 -report cut_conn.rpt
    set f [open cut_conn.rpt r]
    set conn [read $f]; close $f
    if {[string first $name $conn]>=0} {
        setAttribute -net $name -skip_routing false
        catch {set_dont_touch [get_nets $name] false}
        dbSelectObj $net
        setNanoRouteMode -routeWithEco true -routeSelectedNetOnly true -drouteEndIteration 24 -drouteFixAntenna true -routeInsertAntennaDiode false
        ecoRoute -target
        deselectAll
    }
    verifyConnectivity -type regular -error 100000 -report conn.rpt
    verify_drc -check_only default -limit 100000 -report drc.rpt
    verifyProcessAntenna -report antenna.rpt
    checkPlace placement.rpt -ignoreOutOfCore
    saveDesign pin_access.enc
    puts PIN_ACCESS_DONE
}
if {[catch trial msg options]} {puts stderr [dict get $options -errorinfo]; exit 1}
exit
