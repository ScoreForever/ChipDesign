# Try local corrections on the routed checkpoint. A failed trial remains
# visibly provisional and is exported only for downstream diagnostics.
proc count_signal_drc {report} {
    verify_drc -check_only default -limit 100000 -report $report
    set fp [open $report r]
    set text [read $fp]
    close $fp
    if {[string first "No DRC violations were found" $text] >= 0} {return 0}
    if {![regexp {Total Violations\s*:\s*([1-9][0-9]*) Viols\.} $text match count]} {
        error "Unrecognized signal DRC report"
    }
    return $count
}

proc repair_signal_drc {} {
    set count [count_signal_drc signal_drc_attempt_0.rpt]
    set regions {{1406 600 1426 622} {1474 598 1507 622} {1488 566 1509 591} {1515 550 1565 595} {1593 499 1620 520}}
    set attempt 0
    foreach area [concat {{all} {all}} $regions] {
        if {$count == 0} {return}
        if {$area eq "all"} {
            ecoRoute -fix_drc
        } else {
            ecoRoute -fix_drc $area
        }
        incr attempt
        set count [count_signal_drc signal_drc_attempt_${attempt}.rpt]
        puts "REGIONAL_SIGNAL_DRC attempt=$attempt count=$count"
    }
    if {$count > 0} {
        set fp [open provisional_physical_export.txt w]
        puts $fp "Unresolved signal DRC count: $count"
        puts $fp "Diagnostic export only. Full final verification remains enabled."
        close $fp
        puts "PROVISIONAL_PHYSICAL_EXPORT signal_drc=$count"
    }
}
