# Global synthesis keeps SmartConnect, PS7, the AXI windows and GPU in
# the same netlist. No out-of-context IP runs in parallel in the VM.
set_param general.maxThreads 2
open_project ./tiny_soc/tiny_soc.xpr
if {[llength $argv] && [get_property PART [current_project]] ne [lindex $argv 0]} {
    error "Part mismatch. Rebuild the project with the requested PART."
}
set bd [get_files system.bd]
generate_target all $bd
update_compile_order -fileset sources_1
synth_design -top system_wrapper -part [get_property PART [current_project]] -directive RuntimeOptimized
if {[llength [get_cells -hier -filter {IS_BLACKBOX == 1}]]} {
    error "Unresolved black boxes in the SoC"
}
report_utilization -file utilization.rpt
report_utilization -hierarchical -hierarchical_depth 10 -file hierarchy.rpt
report_clocks -file clocks.rpt
report_timing_summary -max_paths 5 -file timing_synth.rpt
write_checkpoint -force system_synth.dcp
