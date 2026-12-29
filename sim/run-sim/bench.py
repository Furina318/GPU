"""复跑 PERF.md 的固定负载，每次保留独立的明细和汇总表。"""
import argparse
import csv
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RUN = HERE / "build/run_sim"
LIFE_SIZES = ("24x16", "13x9")
LIFE_FRAMES = 6


def mixed_cases(out):
    """Only the launch header changes. Check the two independent outputs."""
    image = ROOT / "sim/simulator/build/anim.bin"
    colors = [0xff183049, 0xff82afbc, 0xffea824b]
    frame, box = 23, 12
    params = [4096, 64, 0x10000000, frame, 63, 6, box, *colors]
    pixels = []
    for y in range(64):
        for x in range(64):
            inside = (x-3*frame) % 64 + (y-2*frame) % 64 < box
            pixels.append(colors[2 if inside else ((x+y+4*frame) >> 5) & 1])
    (out/"anim.argb").write_bytes(struct.pack("<4096I", *pixels))
    # B is stored transposed. Exercise both completion orders.
    for n in (16, 64, 256):
        a = [[(i*7+j) % 23 - 11 for j in range(128)] for i in range(8)]
        b = [[(i+3*j) % 31 - 15 for j in range(128)] for i in range(n)]
        for name, matrix in (("a", a), ("b", b)):
            (out/f"{name}{n}.bin").write_bytes(bytes(v & 255 for row in matrix for v in row))
        c = [sum(x*y for x, y in zip(row, col)) for row in a for col in b]
        (out/f"c{n}.bin").write_bytes(struct.pack(f"<{len(c)}i", *c))
        for mode in ("sync", "async"):
            name = f"anim-mm{n}-{mode}"
            path = out/f"{name}.kmeta"
            path.write_text("\n".join([
                "schema 2", f"name {name}", "view fb_base=0x10000000 w=64 h=64",
                f"mem 0x80000000 file=a{n}.bin", f"mem 0x80001000 file=b{n}.bin",
                f"image {image}", *(f"param {4*i} {v}" for i, v in enumerate(params)),
                "launch warps=8" + (" async" if mode == "async" else ""),
                f"cmd gemm 0x80000000 0x80001000 0x80010000 {(n<<16)|8} 128 0 0 512 0 0 0 0 0 0",
                "check 0x10000000 words=4096 file=anim.argb",
                f"check 0x80010000 words={len(c)} file=c{n}.bin", ""]))
            yield name, ["--manifest", path]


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
    yield from mixed_cases(out)


def life_cases(out):
    # 两个镜像都用 life 预设，逐帧运行同一个独立 CPU 校验器。
    images = {}
    for mode, source in (("direct", "tests/life_direct.sg"), ("shuffle", "sg/life.sg")):
        target = out / mode
        target.mkdir()
        images[mode] = target / "life.bin"
        subprocess.run([sys.executable, ROOT/"sw/compiler.py", ROOT/"sw"/source,
                        "-o", target/"life.S", "--image", images[mode]], check=True)
    for size in LIFE_SIZES:
        for mode, image in images.items():
            yield f"{size}-{mode}", ["--image", image, "--warps", "8", "--fb", size,
                                     "--frames", str(LIFE_FRAMES)]


def check_life(results):
    for size in LIFE_SIZES:
        direct = results[f"{size}-direct"]
        shuffle = results[f"{size}-shuffle"]
        if direct["launches"] != LIFE_FRAMES or shuffle["launches"] != LIFE_FRAMES:
            raise ValueError(f"{size} 两版都应启动 {LIFE_FRAMES} 帧")
        if direct["sm_write_B"] != shuffle["sm_write_B"]:
            raise ValueError(f"{size} 两版写回量不同")
        for key in ("work", "sm_read_B"):
            if shuffle[key] >= direct[key]:
                raise ValueError(f"{size} 的 {key} 未下降")
            print(f"{size} {key} 相对直接读取减少 {1 - shuffle[key] / direct[key]:.2%}")


def measure(name, args, out, runner=RUN):
    log = out / f"{name}.log"
    cmd = [runner, *args, "--check", "--quiet", "--fps", "0", "--perf-log", log]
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
    if counts["launches"] != counts["completions"]:
        raise ValueError(f"{name} SM 完成次数不符")
    if name.startswith("anim-mm") and (int(counts["sm_gemm"]) > 0) != name.endswith("-async"):
        raise ValueError(f"{name} SM 与 GEMM 重叠状态不符")
    return {"case": name, **{k: int(counts[k]) for k in ("work", "total", "sm_any", "gfx2d", "overlap",
            "sm_gemm", "doorbells", "launches", "startup", "drain", "engines_idle")},
            **{"sm_" + k: sum(int(row[k]) for row in sm) for k in ("read_B", "write_B", "AW_wait")}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner", type=Path, default=RUN)
    parser.add_argument("--life", action="store_true", help="对照 Life 直接读取和 warp 内列和复用")
    parser.add_argument("--baseline", type=Path, help="上一次的 summary.csv，用于计算 work 周期降幅")
    args = parser.parse_args()
    baseline = {}
    if args.baseline:
        with args.baseline.open(newline="") as f:
            baseline = {r["case"]: int(r["work"]) for r in csv.DictReader(f)}
    runner = args.runner.resolve()
    parent = runner.parent / "perf"
    parent.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="bench-", dir=parent))
    print(f"性能日志和汇总表写入 {out}", flush=True)
    results = {}
    with (out / "summary.csv").open("w", newline="") as f:
        for i, (name, argv) in enumerate(life_cases(out) if args.life else cases(out)):
            row = measure(name, argv, out, runner)
            if i == 0:
                writer = csv.DictWriter(f, fieldnames=list(row))
                writer.writeheader()
                fmt = "{:<14}" + " {:>11}" * (len(row) - 1)
                print(fmt.format(*row), "   work 降幅" if baseline else "")
            writer.writerow(row)
            old = baseline.get(name)
            delta = f"{1 - row['work'] / old:>11.2%}" if old else ""
            print(fmt.format(*row.values()), delta, flush=True)
            results[name] = row
    if args.life:
        check_life(results)


if __name__ == "__main__":
    main()
