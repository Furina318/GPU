#!/usr/bin/env bash
# 两个后端的 CLI 选项矩阵各跑一遍;任一失败则非 0 退出。
# 用法: sw/frontend/tests/run_cli_matrix.sh [--only 子串]
set -u
ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
SIMU="$ROOT/sim/simulator/build/simulator"
RTL="$ROOT/sim/run-sim/build/run_sim"
MATRIX="$ROOT/sw/frontend/tests/cli_matrix.py"

for bin in "$SIMU" "$RTL"; do
    if [ ! -x "$bin" ]; then
        echo "缺二进制: $bin(先 make -C $(dirname "$bin")/..)" >&2
        exit 1
    fi
done

rc=0
python3 "$MATRIX" --bin "$SIMU" --backend simu "$@" || rc=1
python3 "$MATRIX" --bin "$RTL" --backend rtl "$@" || rc=1
exit $rc
