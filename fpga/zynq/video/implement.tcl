# Vivado 2024.1 RuntimeOptimized can replicate ptr[17] once per RAMB36.
# A cascaded pair must share its physical ADDR15 net (REQP-1962). Rejoin
# only this write-address bit and only for copies of the same register.
set frame system_i/gpu/inst/video/frame
set fixed 0
foreach upper [get_cells -hier -filter {REF_NAME == RAMB36E1 && RAM_EXTENSION_A == UPPER && NAME =~ */video/frame/*}] {
    set casc [get_nets -of_objects [get_pins $upper/CASCADEINA]]
    set lower [get_cells -of_objects [get_pins -of_objects $casc -filter {REF_PIN_NAME == CASCADEOUTA}]]
    if {[llength $lower] != 1 || [get_property RAM_EXTENSION_A $lower] ne "LOWER"} {
        error "Unexpected framebuffer cascade for $upper"
    }
    set a [get_pins -of_objects $lower -filter {REF_PIN_NAME == "ADDRARDADDR[15]"}]
    set b [get_pins -of_objects $upper -filter {REF_PIN_NAME == "ADDRARDADDR[15]"}]
    set shared [get_nets -of_objects $a]
    set old [get_nets -of_objects $b]
    if {$shared eq $old} continue
    foreach net [list $old $shared] {
        set driver [get_cells -of_objects [get_pins -of_objects $net -filter {DIRECTION == OUT}]]
        if {[llength $driver] != 1 || [get_property REF_NAME $driver] ne "FDRE" ||
            ![regexp {^system_i/gpu/inst/video/frame/ptr_reg\[17\](_rep(_+[0-9]+)?)?$} $driver]} {
            error "Unexpected framebuffer address driver $driver"
        }
    }
    disconnect_net -net $old -objects $b
    connect_net -net $shared -objects $b
    incr fixed
}
puts "Reconnected $fixed duplicated cascade inputs"
# 'seen' is sticky until reset. Only the first stage of the 2-FF
# synchronizer crosses clock domains. Bound the actual route to 10 ns.
set ready [get_cells [format {%s/ready_reg[0]} $frame]]
if {[llength $ready] != 1 || ![get_property ASYNC_REG $ready]} {error "Missing display synchronizer"}
set_max_delay 10.0 -datapath_only -from [get_cells $frame/seen_reg] -to $ready
