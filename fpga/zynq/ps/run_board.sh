#!/usr/bin/env bash
# Start a new JTAG-boot session and check both independent return paths.
set -euo pipefail
if [[ $# != 3 ]]; then
    echo "Usage: $0 VERIFIED_TINY_REQUEST CABLE_SERIAL CH340_PORT" >&2
    exit 2
fi
request=$(realpath "$1")
serial=$2
port=$(realpath "$3")
src=$(cd "$(dirname "$0")" && pwd)
build="$src/../../build/navigator7020"
test -f "$request/result.json"
for f in tiny_uart.elf tiny_gpu.bit pack; do test -s "$build/$f"; done
if ! grep -qi '^PRODUCT=1a86/7523/' "/sys/class/tty/${port##*/}/device/../uevent"; then
    echo "Expected a CH340 serial port" >&2
    exit 1
fi
run=$(mktemp -d "$build/run-XXXXXXXX")
echo "Output $run"
"$build/pack" "$request" "$run/plan.bin"
python3 "$src/capture.py" "$port" "$run/board.uart" --plan "$run/plan.bin" --timeout 420 &
reader=$!
trap 'kill "$reader" 2>/dev/null || true' EXIT
sleep 1
kill -0 "$reader"
(cd "$build" && xsdb "$src/../boot.tcl" "$serial" "$run/plan.bin" "$run/board" uart) 2>&1 | tee "$run/boot.log"
python3 "$src/check.py" "$request" --dump "$run/board"
wait "$reader"
trap - EXIT
python3 "$src/check.py" "$request" --uart "$run/board.uart"
