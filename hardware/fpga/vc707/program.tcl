# Volatile JTAG programming of the explicitly selected VC707.
if {$argc != 2} {error "Expected bitstream path and Digilent cable serial"}
set bitstream [file normalize [lindex $argv 0]]
set serial [lindex $argv 1]
if {![file isfile $bitstream] || ![regexp {^[[:alnum:]]+$} $serial]} {error "Invalid image path or cable serial"}
open_hw
connect_hw_server
set targets [get_hw_targets -quiet */Digilent/$serial]
if {[llength $targets] != 1} {error "Expected exactly one Digilent target with serial $serial"}
open_hw_target [lindex $targets 0]
set devices [get_hw_devices -quiet xc7vx485t*]
if {[llength $devices] != 1} {error "Expected exactly one XC7VX485T"}
set device [lindex $devices 0]
set_property PROGRAM.FILE $bitstream $device
program_hw_devices $device
refresh_hw_device $device
set done [get_property REGISTER.CONFIG_STATUS.BIT14_DONE_PIN $device]
set crc_error [get_property REGISTER.CONFIG_STATUS.BIT00_CRC_ERROR $device]
puts "DONE=$done CRC_ERROR=$crc_error"
if {$done ne "1" || $crc_error ne "0"} {error "FPGA configuration status failed"}
close_hw
