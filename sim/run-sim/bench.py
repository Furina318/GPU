"""复跑 PERF.md 的固定负载，每次保留独立的明细和汇总表。"""
import argparse
import csv
from pathlib import Path
import re
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RUN = HERE / "build/run_sim"


def cases(out):
    for kernel in ("abs", "clear", "gouraud"):
        yield kernel, [kernel, "--warps", "4"]
    for w in (1, 2, 3, 4):
        yield f"matmul-{w}", ["matmul", "--warps", str(w)]
    for w in (1, 2, 4, 8):
        yield f"anim-{w}", ["anim", "--warps", str(w), "--fb", "64x64"]
    yield "gfx2d", ["--scene", "gfx2d", "--frames", "3"]
    for name in ("gfx2d_ops", "hybrid_frame"):
        manifest = ROOT / f"sw/tests/{name}/{name}.kmeta"
        yield name, ["--manifest", manifest]

    # 只改变 FILL 同步方式。临时清单仍引用原图、原内核与原黄金文件。
    hybrid = ROOT / "sw/tests/hybrid_frame/hybrid_frame.kmeta"
    text, count = re.subn(r"^(cmd\s+fill\s+.+) async$", r"\1", hybrid.read_text(), flags=re.M)
    if count != 1:
        raise ValueError("混合帧中应有一条异步 FILL")
    text = re.sub(r"(^image\s+|\bfile=)(\S+)",
                  lambda m: m[1] + str((hybrid.parent / m[2]).resolve()), text, flags=re.M)
    sync = out / "hybrid-sync.kmeta"
    sync.write_text(text)
    yield "hybrid-sync", ["--manifest", sync]


def measure(name, args, out):
    log = out / f"{name}.log"
    cmd = [RUN, *args, "--check", "--quiet", "--fps", "0", "--perf-log", log]
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"{name} 校验失败\n{result.stdout}\n{result.stderr}")
    text = log.read_text()
    if "AXI vs RTL: OK" not in text:
        raise ValueError(f"{log} 的软件计数和 RTL 不一致")
    counts = dict(re.findall(r"\b(\w+)=(\d+)", text, flags=re.ASCII))
    rows = [line.split() for line in text.splitlines()]
    axi = next(row for row in rows if row and row[0] == "AXI")
    sm = [dict(zip(axi, row)) for row in rows if row and row[0] in ("A/SM0", "A/SM1")]
    if len(sm) != 2:
        raise ValueError(f"{log} 缺少 SM 计数")
    return {"case": name, **{k: int(counts[k]) for k in ("work", "total", "sm_any", "gfx2d", "overlap")},
            **{"sm_" + k: sum(int(row[k]) for row in sm) for k in ("read_B", "write_B", "AW_wait")}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="上一次的 summary.csv，用于计算 work 周期降幅")
    args = parser.parse_args()
    baseline = {}
    if args.baseline:
        with args.baseline.open(newline="") as f:
            baseline = {r["case"]: int(r["work"]) for r in csv.DictReader(f)}
    parent = RUN.parent / "perf"
    parent.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="bench-", dir=parent))
    print(f"性能日志和汇总表写入 {out}", flush=True)
    with (out / "summary.csv").open("w", newline="") as f:
        for i, (name, argv) in enumerate(cases(out)):
            row = measure(name, argv, out)
            if i == 0:
                writer = csv.DictWriter(f, fieldnames=list(row))
                writer.writeheader()
                fmt = "{:<14}" + " {:>11}" * (len(row) - 1)
                print(fmt.format(*row), "   work 降幅" if baseline else "")
            writer.writerow(row)
            old = baseline.get(name)
            delta = f"{1 - row['work'] / old:>11.2%}" if old else ""
            print(fmt.format(*row.values()), delta, flush=True)


if __name__ == "__main__":
    main()
