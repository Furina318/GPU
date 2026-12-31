# Enumerate targets without changing the PL image or resetting the PS.
open_hw_manager
connect_hw_server -url localhost:3121
foreach target [get_hw_targets -quiet] {
    puts "Target $target"
    current_hw_target $target
    open_hw_target
    foreach device [get_hw_devices] {
        puts "Device $device PART=[get_property PART $device]"
    }
    close_hw_target
}
disconnect_hw_server
close_hw_manager
