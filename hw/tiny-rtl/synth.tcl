set dir [file normalize [file dirname [info script]]]
set_param general.maxThreads 2
set fd [open $dir/sources.f r]
set sources {}
foreach src [split [read $fd] "\n"] {
    if {$src ne ""} { lappend sources [file normalize [file join $dir $src]] }
}
close $fd
read_verilog -sv $sources
read_xdc $dir/../../fpga/clock.xdc
synth_design -mode out_of_context -top tiny_gpu -part [lindex $argv 0] \
    -include_dirs [list $dir/../rtl $dir/../rtl/fpu] -verilog_define TINY_GEMM
report_utilization -file utilization.rpt
report_utilization -hierarchical -hierarchical_depth 5 -file hierarchy.rpt
write_checkpoint -force tiny_gpu.dcp
