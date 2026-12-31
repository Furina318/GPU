# Offline feasibility check only. Do not emit a bitstream using generic PS settings.
set_param general.maxThreads 2
open_checkpoint system_synth.dcp
if {[llength $argv] && [get_property PART [current_project]] ne [lindex $argv 0]} {
    error "Part mismatch. Rebuild the project and synthesis checkpoint with the requested PART."
}
if {[lindex $argv 2] eq "hdmi"} {source [file join [file dirname [info script]] video implement.tcl]}
opt_design
place_design
write_checkpoint -force system_placed.dcp
route_design
write_checkpoint -force system_routed.dcp
report_route_status -file route_status.rpt
report_drc -file drc.rpt
report_utilization -file utilization_routed.rpt
report_utilization -hierarchical -hierarchical_depth 10 -file hierarchy_routed.rpt
report_timing_summary -report_unconstrained -max_paths 10 -file timing_routed.rpt
