# Run in a dedicated build directory. The default is an offline reference.
set here [file normalize [file dirname [info script]]]
set_param general.maxThreads 2
set part [lindex $argv 0]
create_project -force tiny_soc ./tiny_soc -part $part
set_property target_language Verilog [current_project]
source $here/../../hw/tiny-rtl/add_sources.tcl
add_files -norecurse [list $here/../../hw/rtl/defines.vh $here/../../hw/rtl/fpu/fpu_config.vh]
add_files -norecurse $here/tiny_window.v
set video [expr {[lindex $argv 2] eq "hdmi"}]
if {$video} {
    if {[lindex $argv 1] ne "navigator7020"} {error "HDMI requires Navigator 7020"}
    # IP Integrator discovers module pins before applying fileset defines.
    set src [open $here/tiny_zynq.v r]
    set dst [open tiny_zynq_video.v w]
    puts $dst {`define TINY_VIDEO}
    puts $dst [read $src]
    puts $dst {`undef TINY_VIDEO}
    close $src
    close $dst
    add_files -norecurse [file normalize tiny_zynq_video.v]
    add_files -norecurse [list $here/video/video.v $here/video/hdmi.v]
    add_files -fileset constrs_1 -norecurse $here/video/hdmi.xdc
} else {
    add_files -norecurse $here/tiny_zynq.v
}
update_compile_order -fileset sources_1
create_bd_design system

proc add_ip {name type} {
    create_bd_cell -type ip -vlnv xilinx.com:ip:$type $name
}
proc net {src args} {
    foreach dst $args {
        connect_bd_net [get_bd_pins $src] [get_bd_pins $dst]
    }
}
proc bus {src dst} {
    connect_bd_intf_net [get_bd_intf_pins $src] [get_bd_intf_pins $dst]
}
add_ip ps processing_system7:5.5
set board [lindex $argv 1]
set high 0x1FFFFFFF
if {$board eq "navigator7020"} {
    if {$part ne "xc7z020clg400-1"} {error "Expected XC7Z020 CLG400"}
    set high 0x3FFFFFFF
    set_property -dict [list CONFIG.PCW_CRYSTAL_PERIPHERAL_FREQMHZ 33.333333 \
        CONFIG.PCW_UART0_PERIPHERAL_ENABLE 1 CONFIG.PCW_UART0_UART0_IO {MIO 14 .. 15} \
        CONFIG.PCW_UART0_BAUD_RATE 115200 CONFIG.PCW_UART_PERIPHERAL_FREQMHZ 50 \
        CONFIG.PCW_UIPARAM_DDR_MEMORY_TYPE {DDR 3 (Low Voltage)} \
        CONFIG.PCW_UIPARAM_DDR_PARTNO {MT41K256M16 RE-125} \
        CONFIG.PCW_UIPARAM_DDR_BUS_WIDTH {32 Bit}] [get_bd_cells ps]
} elseif {$board ne ""} {
    error "Unknown board: $board"
}
set_property -dict [list CONFIG.PCW_USE_M_AXI_GP0 1 \
    CONFIG.PCW_USE_S_AXI_HP0 1 CONFIG.PCW_S_AXI_HP0_DATA_WIDTH 32 \
    CONFIG.PCW_USE_S_AXI_HP1 1 CONFIG.PCW_S_AXI_HP1_DATA_WIDTH 64 \
    CONFIG.PCW_USE_FABRIC_INTERRUPT 1 CONFIG.PCW_IRQ_F2P_INTR 1 \
    CONFIG.PCW_EN_CLK0_PORT 1 CONFIG.PCW_EN_RST0_PORT 1 \
    CONFIG.PCW_DDR_RAM_HIGHADDR $high CONFIG.PCW_FPGA0_PERIPHERAL_FREQMHZ 30] [get_bd_cells ps]
foreach port {DDR FIXED_IO} {
    make_bd_intf_pins_external [get_bd_intf_pins ps/$port]
    set_property name $port [get_bd_intf_ports ${port}_0]
}

create_bd_cell -type module -reference tiny_zynq gpu
if {$video} {
    foreach name {video_p video_n} {
        connect_bd_net [create_bd_port -dir O -from 3 -to 0 $name] [get_bd_pins gpu/$name]
    }
}
add_ip reset proc_sys_reset:5.0
net ps/FCLK_CLK0 ps/M_AXI_GP0_ACLK ps/S_AXI_HP0_ACLK ps/S_AXI_HP1_ACLK reset/slowest_sync_clk gpu/clk
net ps/FCLK_RESET0_N reset/ext_reset_in
net reset/peripheral_aresetn gpu/resetn
net gpu/irq ps/IRQ_F2P

# Separate clock-synchronous bridges convert between PS AXI3 and GPU
# AXI4-Lite / AXI4, including splitting long GEMM bursts for the HP ports.
foreach {name source sink} {
    control ps/M_AXI_GP0 gpu/S_AXI
    port_a gpu/M_AXI_A ps/S_AXI_HP0
    port_b gpu/M_AXI_B ps/S_AXI_HP1
} {
    add_ip $name smartconnect:1.0
    set_property -dict {CONFIG.NUM_SI 1 CONFIG.NUM_MI 1} [get_bd_cells $name]
    net ps/FCLK_CLK0 $name/aclk
    net reset/interconnect_aresetn $name/aresetn
    bus $source $name/S00_AXI
    bus $name/M00_AXI $sink
}
puts "Segments: [get_bd_addr_segs]"
puts "Spaces: [get_bd_addr_spaces]"
assign_bd_address -offset 0x43C00000 -range 4K -target_address_space [get_bd_addr_spaces ps/Data] [get_bd_addr_segs gpu/S_AXI/*]
foreach {master hp} {A 0 B 1} {
    assign_bd_address -offset 0x00000000 -range 512M \
        -target_address_space [get_bd_addr_spaces gpu/M_AXI_$master] \
        [get_bd_addr_segs ps/S_AXI_HP$hp/HP${hp}_DDR_LOWOCM]
}
validate_bd_design
if {[get_property CONFIG.C_EXT_RESET_HIGH [get_bd_cells reset]] != 0} { error "Expected active-low FCLK_RESET0_N" }
save_bd_design
set bd [get_files system.bd]
set_property synth_checkpoint_mode None $bd
if {$board ne ""} {
    generate_target all $bd
    puts "UART MHz: [get_property CONFIG.PCW_ACT_UART_PERIPHERAL_FREQMHZ [get_bd_cells ps]]"
}
set wrapper [make_wrapper -files $bd -top]
add_files -norecurse $wrapper
set_property top system_wrapper [current_fileset]
update_compile_order -fileset sources_1
write_bd_tcl -force system_export.tcl
puts "Validated [get_property top [current_fileset]]"
