# PL only. The Navigator DDR and UART setup is loaded separately by XSDB.
set_param general.maxThreads 2
open_checkpoint [lindex $argv 0]
if {[get_property PART [current_project]] ne "xc7z020clg400-1"} { error "Part mismatch" }
set extra [get_ports -quiet -filter {NAME !~ DDR* && NAME !~ FIXED_IO*}]
if {[lindex $argv 1] eq "hdmi"} {
    if {[llength $extra] != 8} { error "Expected four differential pairs" }
    foreach pin $extra {
        if {![regexp {^video_[pn]\[[0-3]\]$} $pin] || [get_property IOSTANDARD $pin] ne "TMDS_33"} {
            error "Unexpected HDMI pin $pin"
        }
    }
    report_io -file video_io.rpt
} elseif {[llength $extra]} {
    error "Unexpected external PL ports"
}
foreach type {max min} {
    set path [get_timing_paths -delay_type $type -max_paths 1]
    if {![llength $path] || [get_property SLACK $path] < 0} { error "Check timing ($type)" }
}
report_route_status -file bit_route_status.rpt
write_bitstream -force tiny_gpu.bit
