# Source in an open Vivado project. Leave board top and constraints to the SoC.
namespace eval ::tiny_gpu {
    set dir [file normalize [file dirname [info script]]]
    set fs [current_fileset]
    set fp [open [file join $dir sources.f] r]
    set files {}
    while {[gets $fp line] >= 0} {
        if {$line ne ""} { lappend files [file normalize [file join $dir $line]] }
    }
    close $fp
    add_files -norecurse -fileset $fs $files
    set_property file_type SystemVerilog [get_files -of_objects $fs $files]
    set inc [get_property include_dirs $fs]
    foreach path [list $dir/../rtl $dir/../rtl/fpu] {
        set path [file normalize $path]
        if {$path ni $inc} { lappend inc $path }
    }
    set_property include_dirs $inc $fs
    set defs [get_property verilog_define $fs]
    if {"TINY_GEMM" ni $defs} { lappend defs TINY_GEMM }
    set_property verilog_define $defs $fs
}
