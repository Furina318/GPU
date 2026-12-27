#!/usr/bin/env python3
"""两端用同一份清单运行 SG 大矩阵乘法，逐字检查输出和边界。"""
import argparse
import json
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

SW = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SW))
import compiler

HW = compiler.HW
MAX_WARPS = HW['NUM_SM'] * HW['WARPS_PER_SM']


def source(row_major, basic):
    if not basic and not row_major:
        return (SW / 'sg/matmul.sg').read_text(encoding='utf-8')
    # 保留最初的一线程一行算法。两种 A 布局都与分块版本使用相同的 k 累加顺序。
    lhs = 'row * depth + k' if row_major else 'k * rows + row'
    body = f"""
    for row in parallel(rows, stride):
        for col in range(cols):
            total = 0.0
            for k in range(depth):
                total = fma(a[{lhs}], b[k * cols + col], total)
            c[row * cols + col] = total
""" if basic else '    gemm_rows(a, b, c, rows, cols, depth, stride)\n'
    return ('import "lib/matrix.sg"\n'
            'kernel matmul(a: f32[], b: f32[], c: f32[], rows: i32, cols: i32, depth: i32, stride: i32):\n'
            + body)


def prepare(root, m, n, k, warps, row_major):
    # gpu_system.sv 的 DDR_BASE 映射到模拟 RAM 后 16 MiB。隔开输入和输出，C 前后各留一行。
    a = HW['DDR_BASE']
    b = (a + 4 * m * k + 31) & ~31
    c = (b + 4 * k * n + 31) & ~31
    c += 32
    if c + 4 * m * n + 32 > a + 16 * 1024 * 1024:
        raise ValueError("矩阵超过当前 RTL 测试台映射给 DDR 的 16 MiB")
    rng = random.Random(2026)
    # 输入是小整数，即使取内存允许的最大 K，内积的每一步也能用 FP32 精确表示。
    rows = [rng.choices(range(-2, 3), k=k) for _ in range(m)]
    cols = [rng.choices(range(-2, 3), k=k) for _ in range(n)]
    def write_matrix(path, lines):
        with path.open('wb') as out:
            for line in lines:
                out.write(struct.pack(f'<{len(line)}f', *line))
    write_matrix(root / 'a.bin', rows if row_major else zip(*rows))
    write_matrix(root / 'b.bin', zip(*cols))
    guard = struct.pack('<I', 0x7fc00001)
    (root / 'init.bin').write_bytes(guard * (m * n + 16))
    with (root / 'expected.bin').open('wb') as out:
        out.write(guard * 8)
        for row in rows:
            values = [sum(x * y for x, y in zip(row, col)) for col in cols]
            out.write(struct.pack(f'<{n}f', *values))
        out.write(guard * 8)
    params = [a, b, c, m, n, k, warps * HW['WARP_SIZE']]
    lines = ['schema 2', 'name sg_matmul', f'mem {a:#x} file=a.bin', f'mem {b:#x} file=b.bin',
             f'mem {c-32:#x} file=init.bin', 'image matmul.bin']
    lines.extend(f'param {4*i} {v}' for i, v in enumerate(params))
    lines.extend([f'launch warps={warps}', f'check {c-32:#x} words={m*n+16} file=expected.bin'])
    (root / 'case.kmeta').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def run(root, exe, rtl, row_major, basic, budget):
    _, _, asm = compiler.compile_kernel(source(row_major, basic), path=SW / 'sg/matmul.sg')
    (root / 'matmul.bin').write_bytes(asm.image())
    report = root / 'result.json'
    args = [exe, '--manifest', root / 'case.kmeta', '--json', report,
            '--max-cycles', str(budget), '--no-perf' if rtl else '--strict-mem']
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError((result.stdout + result.stderr)[-1500:])
    stats = json.loads(report.read_text())
    if not stats['ok'] or stats['checks'] != 1 or stats['cycles'] <= 0:
        raise RuntimeError(f"清单没有完成校验，{stats}")
    return stats['cycles']


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--exe', type=Path, required=True, help='后端可执行文件')
    ap.add_argument('--rtl', action='store_true', help='使用 RTL 测试台')
    ap.add_argument('--m', type=int, default=32, help='A 和 C 的行数')
    ap.add_argument('--n', type=int, default=32, help='B 和 C 的列数')
    ap.add_argument('--k', type=int, default=32, help='内积长度')
    ap.add_argument('--warps', type=int, default=MAX_WARPS, help='启动的 warp 数')
    ap.add_argument('--row-major', action='store_true', help='A、B、C 都按行存放，默认 A 按列存放')
    ap.add_argument('--compare', action='store_true', help='额外执行一线程一行的 SG 基线')
    ap.add_argument('--max-cycles', type=int, help='覆盖根据运算量估算的周期预算')
    args = ap.parse_args()
    m, n, k = args.m, args.n, args.k
    if min(m, n, k) <= 0 or not 1 <= args.warps <= MAX_WARPS:
        ap.error(f'M、N、K 必须为正整数，warps 取 1 到 {MAX_WARPS}')
    budget = args.max_cycles
    if budget is None:
        budget = min(0xffffffff, max(HW['CP_TIMEOUT_CYCLES'], 64 * m * n * k))
    if not 1 <= budget <= 0xffffffff:
        ap.error('--max-cycles 必须在 1 到 0xffffffff 之间')
    print(f"SG FP32  {m}×{k} × {k}×{n}  A {'行' if args.row_major else '列'}主序  "
          f"{args.warps} warp  预算 {budget:,} 周期", flush=True)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare(root, m, n, k, args.warps, args.row_major)
            fast = run(root, args.exe, args.rtl, args.row_major, False, budget)
            print(f"4×2 分块  {fast:,} 周期，{m*n:,} 个结果和首尾保护区校验通过", flush=True)
            if args.compare:
                base = run(root, args.exe, args.rtl, args.row_major, True, budget)
                print(f"逐行基线  {base:,} 周期，校验通过，分块加速比 {base/fast:.2f}×")
    except (ValueError, RuntimeError, OSError, compiler.SgError) as err:
        ap.exit(1, f'{err}\n')


if __name__ == '__main__':
    main()
