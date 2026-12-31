# Run in a separate directory per configuration, with Vivado in batch mode.
set root [file normalize [file join [file dirname [info script]] ..]]
set rtl $root/hw/rtl
lassign $argv part gemm
set_param general.maxThreads 2
set sources [list $rtl/core/core_pkg.sv $rtl/cp/cp_pkg.sv $rtl/fpu/fpu_pkg.sv]
set inc [list $rtl]
foreach dir {core mem cache cp fpu tensor gfx2d} {
    lappend inc $rtl/$dir
    foreach src [lsort [glob $rtl/$dir/*.{v,sv}]] {
        if {![string match *_pkg.sv $src]} {
            lappend sources $src
        }
    }
}
lappend sources $root/sim/run-sim/rtl/gpu_system.sv
read_verilog -sv $sources
read_xdc $root/fpga/clock.xdc
synth_design -mode out_of_context -top gpu_system -part $part \
    -include_dirs $inc -verilog_define GPU_EXTERNAL_AXI -generic HAS_GEMM=$gemm
report_utilization -file utilization.rpt
report_utilization -hierarchical -hierarchical_depth 4 -file hierarchy.rpt
write_checkpoint -force gpu_system.dcp
