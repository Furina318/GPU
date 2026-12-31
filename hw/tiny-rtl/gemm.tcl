# Same clock, part and OOC mode for both engines. Never load simulated RAM.
set dir [file normalize [file dirname [info script]]]
lassign $argv part variant
set_param general.maxThreads 2
set options {}
if {$variant eq "tiny"} {
    read_verilog -sv [lsort [glob $dir/tensor/*.sv]]
    lappend options -verilog_define TINY_GEMM
} elseif {$variant ne "ref"} {
    error "Expected tiny or ref"
}
read_verilog -sv $dir/../rtl/tensor/gemm_engine.sv
read_xdc $dir/../../fpga/clock.xdc
synth_design -mode out_of_context -top gemm_engine -part $part {*}$options
report_utilization -file utilization.rpt
report_utilization -hierarchical -hierarchical_depth 3 -file hierarchy.rpt
write_checkpoint -force gemm_engine.dcp
