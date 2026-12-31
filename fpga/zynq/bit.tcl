# PL only. The Navigator DDR and UART setup is loaded separately by XSDB.
set_param general.maxThreads 2
open_checkpoint [lindex $argv 0]
if {[get_property PART [current_project]] ne "xc7z020clg400-1"} { error "Part mismatch" }
if {[llength [get_ports -quiet -filter {NAME !~ DDR* && NAME !~ FIXED_IO*}]]} {
    error "Unexpected external PL ports"
}
foreach type {max min} {
    set path [get_timing_paths -delay_type $type -max_paths 1]
    if {![llength $path] || [get_property SLACK $path] < 0} { error "Check timing ($type)" }
}
report_route_status -file bit_route_status.rpt
write_bitstream -force tiny_gpu.bit
