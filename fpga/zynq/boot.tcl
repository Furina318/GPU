# Run from fpga/build/navigator7020 using XSDB on a JTAG-booted board.
# Usage: xsdb ../../zynq/boot.tcl CABLE_SERIAL plan.bin output_prefix
# For the built-in test pattern only: xsdb ../../zynq/boot.tcl CABLE_SERIAL bars
set bars [expr {[llength $argv] == 2 && [lindex $argv 1] eq "bars"}]
set mode [lindex $argv 3]
set kernel [expr {$mode in {kernel hdmi}}]
set chat [expr {[llength $argv] == 4 && ($mode eq "chat" || $kernel)}]
set uart [expr {$chat || ([llength $argv] == 4 && [lindex $argv 3] eq "uart")}]
if {!$bars && !$uart && [llength $argv] != 3} {error "Expected cable serial, plan.bin, output prefix, optional uart, chat, kernel or hdmi"}
set elf [expr {$uart ? "tiny_uart.elf" : "tiny.elf"}]
lassign $argv serial plan out
set init tiny_soc/tiny_soc.gen/sources_1/bd/system/ip/system_ps_0/ps7_init.tcl
if {$kernel} {set elf kernel.elf}
set bit tiny_gpu.bit
if {$bars || $mode eq "hdmi"} {
    set init [file join .. navigator-hdmi $init]
    set bit ../navigator-hdmi/tiny_gpu.bit
}
set files [list $init $bit]
if {!$bars} {lappend files $elf $plan}
foreach f $files {
    if {![file isfile $f]} {error "Missing $f"}
}
if {!$bars} {
    set bytes [file size $plan]
    if {$bytes < 8 || $bytes % 8 || $bytes > 0x1000000} {error "Invalid plan size"}
}
source $init
connect
after 1000
set chain [jtag targets]
puts $chain
if {![regexp {^[[:alnum:]]+$} $serial] || [string first $serial $chain] < 0 ||
    [regexp -all {idcode} $chain] != 2 || [string first "xc7z020" $chain] < 0} {
    error "Expected only one XC7Z020 and ARM DAP on the specified cable"
}
proc cpu {} { targets -set -filter {name =~ "ARM*#0"} }
proc recover_dap {} {
    for {set retry 0} {$retry < 8} {incr retry} {
        after 1500
        if {![catch {reset_debug_port} reason]} {return}
        puts "Waiting for ARM DAP: $reason"
    }
    error "Cannot reconnect to ARM DAP"
}
proc reset_debug_port {} {
    global serial
    set chain [jtag targets]
    if {[string first $serial $chain] < 0 || [regexp -all {idcode} $chain] != 2} {
        error "Waiting for original cable"
    }
    set listing [targets]
    puts $listing
    if {![regexp -line {^ *([0-9]+)\*? +(DAP|APU)\M} $listing -> id]} {
        error "No ARM debug port"
    }
    targets $id
    rst -dap
    after 1500
    puts [targets]
    cpu
    jtag targets -set -filter {name == "xc7z020"}
    jtag frequency 3000000
}
jtag targets -set -filter {name == "xc7z020"}
puts "Cable clocks [jtag frequency -list]"
puts "JTAG Hz [jtag frequency 6000000]"
if {[catch cpu]} {recover_dap}
if {([mrd -value 0xf800025c] & 0xf) != 0} {error "Use JTAG boot mode"}
rst -system
after 1000
cpu
stop
targets -set -filter {name == "xc7z020"}
fpga -file $bit
puts "PL configured"
cpu
ps7_init
ps7_post_config
after 100
puts "DDR [mrd 0xf8006054]"
if {([mrd -value 0xf8006054] & 7) != 1} {
    error "DDR not ready"
}
if {$bars} {
    # The PL produces bars until the first framebuffer write. Leave CPU0 stopped.
    puts "HDMI color bars selected. Use run_kernel.py --hdmi to start a kernel session."
    disconnect
    exit
}
# Exercise DDR in the scratch space before downloading any commands.
mwr 0x18000000 0xa55a5aa5
mwr 0x04000000 0x5aa5a55a
if {([mrd -value 0x18000000] & 0xffffffff) != 0xa55a5aa5 ||
    [mrd -value 0x04000000] != 0x5aa5a55a} {error "DDR readback failed"}
puts "Data clock [jtag frequency 3000000]"
if {!$uart} {
    # Keep a transient USB/DAP failure local to a single transfer. The
    # processor is stopped, so repeating a DDR write has no side effects.
    set fd [open $plan rb]
    set temp [file tempfile chunk]
    close $temp
    try {
        for {set pos 0} {$pos < $bytes} {incr pos 65536} {
            set data [read $fd 65536]
            set part [open $chunk wb]
            puts -nonewline $part $data
            close $part
            for {set attempt 1} {1} {incr attempt} {
                if {![catch {dow -data $chunk [expr {0x04000004+$pos}]} msg]} break
                if {![regexp -nocase {DAP|APB|memory write|stopped} $msg]} {error $msg}
                if {$attempt >= 6} {error $msg}
                puts "Retrying DDR block at $pos: [string range $msg 0 99]"
                after 500
                recover_dap
                rst -processor -stop
            }
            puts "Uploaded [expr {$pos + [string length $data]}] / $bytes"
        }
    } finally {
        close $fd
        file delete $chunk
    }
}
rst -processor -stop
dow $elf
mwr 0x04000000 [expr {$bytes/4}]
mwr 0x00500000 0xffffffff
mwr 0x00500004 0
con
if {$chat} {
    # The interactive and kernel hosts read completion over UART.
    disconnect
    exit
}
set deadline [expr {[clock seconds]+($uart ? 90+$bytes/10000 : 30)}]
while {1} {
    after [expr {$uart ? 2000 : 100}]
    set rc [expr {[mrd -value 0x00500000] & 0xffffffff}]
    if {$rc != 0xffffffff} break
    if {[clock seconds] >= $deadline} {
        puts "ARM mailbox [mrd 0x00500000 4]"
        stop
        puts [rrd pc]
        error "ARM completion timeout"
    }
}
set steps [mrd -value 0x00500004]
puts "ARM result $rc, steps $steps, CP status/error [mrd 0x00500008 2]"
if {$rc == 7} {
    error "ARM rejected an unaligned or out-of-range address. Check BAD_ADDRESS in the UART log (word offset, address, reread)."
}
if {$rc != 0 || $steps < 1 || $steps > 128 ||
    ([mrd -value 0x00500008] & 7) != 1 || [mrd -value 0x0050000c] != 0} {
    error "ARM inference failed"
}
# Check against the checksum generated by the ARM at sampling time.
# No reference files are visible to XSDB. Bulk JTAG reads over USB may
# return stale words without signalling a transfer error.
jtag frequency 2000000
mrd -bin -file $out.tokens 0x00500010 [expr {2*$steps}]
set log [open $out.logits wb]
for {set j 0} {$j < $steps} {incr j} {
    set checksum [mrd -value [expr {0x00500014 + 8*$j}]]
    for {set attempt 1} {$attempt <= 12} {incr attempt} {
        set data [mrd -bin [expr {0x00600000+4096*$j}] 1024]
        binary scan $data i* words
        set sum 2166136261
        foreach word $words {set sum [expr {(($sum ^ $word) * 16777619) & 0xffffffff}]}
        if {[string length $data] == 4096 && $sum == ($checksum & 0xffffffff)} break
        puts "Retrying logits read for step $j"
    }
    if {$attempt > 12} {error "JTAG readback checksum failure at step $j"}
    puts -nonewline $log $data
}
close $log
disconnect
exit
