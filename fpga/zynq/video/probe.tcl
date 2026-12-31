# Read-only SAMPLE, with the original PL image kept running. Index values
# from Vivado data/parts/xilinx/zynq/public/bsdl/xc7z020_clg400.bsd
# (SAMPLE=000001, 1077 cells, first bit shifted out is cell zero).
if {[llength $argv] ni {1 2}} {error "Usage: xsdb probe.tcl CABLE_SERIAL ?rounds?"}
lassign $argv serial rounds
if {$rounds eq ""} {set rounds 1}
if {![regexp {^[[:alnum:]]+$} $serial] || ![string is integer -strict $rounds] ||
    $rounds < 1 || $rounds > 120} {error "Invalid serial or round count"}
connect
after 1200
set chain [jtag targets]
if {[string first $serial $chain] < 0 || [regexp -all {idcode} $chain]!=2 ||
    [string first "xc7z020" $chain] < 0} {error "Expected one XC7Z020 and ARM DAP on the specified cable"}
jtag targets -set -filter {name == "xc7z020"}
jtag frequency 3000000
set seq [jtag sequence]
$seq irshift -state IDLE -int 6 1
$seq drshift -state IDLE -capture -tdi 0 1077
$seq irshift -state IDLE -register bypass
try {
    for {set round 0} {$round < $rounds} {incr round} {
        set hpd 0
        set scl 0
        set sda 0
        set clocks {}
        set colors {}
        for {set i 0} {$i < 12} {incr i} {
            set bits [lindex [$seq run -bits] 0]
            if {[string length $bits] != 1077} {error "Unexpected boundary scan length"}
            incr hpd [string index $bits 424]
            incr scl [string index $bits 325]
            incr sda [string index $bits 241]
            append clocks [string index $bits 393]
            lappend colors [string index $bits 375][string index $bits 417][string index $bits 369]
            after [expr {41+$i}]
        }
        puts "High samples: HPD=$hpd/12 SCL=$scl/12 SDA=$sda/12. TMDS clock samples=$clocks data patterns=[llength [lsort -unique $colors]]"
        flush stdout
        if {$round+1 < $rounds} {after 1000}
    }
} finally {
    $seq delete
    disconnect
}
exit
