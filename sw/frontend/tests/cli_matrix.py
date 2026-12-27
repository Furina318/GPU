#!/usr/bin/env python3
"""CLI 选项矩阵：逐个跑一遍两个前端的全部命令行选项，验证"选项被接受 + 行为对"。

两个前端共用 sw/frontend/cli.h 的同一张选项表，所以矩阵也共用：
  python3 sw/frontend/tests/cli_matrix.py --bin sim/simulator/build/simulator --backend simu
  python3 sw/frontend/tests/cli_matrix.py --bin sim/run-sim/build/run_sim   --backend rtl

每个用例断言：退出码、关键字、产物文件（PPM/JSON/日志/波形/dump）。
用法选项 `--only 子串` 只跑名字匹配的用例，`--list` 列出用例。
"""
import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[3]
MANIFEST = "sw/tests/gfx2d_ops/gfx2d_ops.kmeta"
GOLDEN_MD5 = "0d367683b0f1b6bfc90bbec96cda248e"


class Ctx:
    def __init__(self, bin_path, backend, cwd, work):
        self.bin = str(bin_path)
        self.backend = backend
        self.cwd = str(cwd)
        self.work = pathlib.Path(work)
        self.failures = []

    def run(self, args, stdin=None, timeout=600, env_extra=None):
        env = dict(os.environ)
        env.setdefault("SDL_VIDEODRIVER", "dummy")
        env.setdefault("SDL_AUDIODRIVER", "dummy")
        if env_extra:
            env.update(env_extra)
        argv = [a.replace("{work}", str(self.work)) for a in args]
        p = subprocess.run([self.bin] + argv, cwd=self.cwd, input=stdin,
                           capture_output=True, text=True, timeout=timeout, env=env)
        return p

    def path(self, name):
        return self.work / name


def has(s, what):
    return what in s


def md5(path):
    return hashlib.md5(pathlib.Path(path).read_bytes()).hexdigest()


def check_perf(ctx, result):
    """Verify the default path, opt-out, append mode and both SM probes."""
    log = pathlib.Path(ctx.bin).parent / "perf/kernel-clear.log"
    previous = log.stat().st_size
    text = log.read_text().split("=== RTL PERF |")[-1]
    cycles = re.search(r"共 (\d+) 周期", result.stdout).group(1)
    if f"work={cycles} frames=1 " not in text or "AXI vs RTL: OK" not in text:
        return False
    disabled = ctx.run(["--image", "clear", "--no-perf"])
    if disabled.returncode or disabled.stdout != result.stdout or log.stat().st_size != previous:
        return False
    custom = ctx.path("perf/two-sm.log")
    for _ in range(2):
        p = ctx.run(["clear", "--warps", "8", "--perf", "--perf-log", str(custom), "--quiet"])
        if p.returncode or "性能日志" in p.stderr:
            return False
    data = custom.read_text()
    return (data.count("AXI vs RTL: OK") == 2
            and len(re.findall(r"^SM[01]\s+[1-9]", data, re.M)) == 4
            and len(re.findall(r"^A/SM[01]\s+[1-9]", data, re.M)) == 4)


# 每个用例: dict(name, args, rc=0, stdin=None, timeout, out=子串, err=子串,
#                not_out=子串, files=[(相对路径, 最小字节数)], check=callable(ctx, p))
def cases(backend):
    is_rtl = backend == "rtl"
    C = []

    def add(name, args, **kw):
        kw.setdefault("name", name)
        kw["args"] = list(args)
        kw.setdefault("rc", 0)
        C.append(kw)

    # ---- 帮助 / 位置参数 ----
    add("help", ["--help"], out="用法:")
    add("help-short", ["-h"], out="退出码:")
    add("default-image", [])
    add("positional-image", ["clear"], out="clear")
    add("image-name", ["--image", "clear"], out="clear")
    add("image-bin-name", ["--image", "clear.bin"])

    # ---- 内核/启动 ----
    add("kernel-preset", ["--image", "clear", "--kernel", "clear"])
    add("kernel-mismatch", ["--image", "clear", "--kernel", "abs", "--max-cycles", "5000"],
        rc=None, err="不是同一个程序")
    add("warps", ["--image", "clear", "--warps", "8"])
    for warps in (1, 2, 3, 4):
        add(f"matmul-{warps}", ["--image", "matmul", "--warps", str(warps), "--check"],
            out="校验通过")
    add("matmul-zero-stride", ["--image", "matmul", "--warps", "3", "--param", "24=0",
                               "--check"], out="校验通过")
    add("gouraud-partial", ["--image", "gouraud", "--warps", "2", "--param", "8=13",
                            "--check"], out="13 个顶点")
    add("gouraud-double-sm", ["--image", "gouraud", "--warps", "8", "--check"],
        out="校验通过")
    add("anim-double-sm", ["--image", "anim", "--warps", "8", "--frames", "4",
                           "--check"], out="校验通过")
    # 24 lane 依次处理 32 列，只有 warp 0 需要第二组。跨多帧检查条纹与坐标回绕。
    add("anim-columns", ["--image", "anim", "--warps", "3", "--fb", "32x32",
                         "--frames", "13", "--check"], out="校验通过")
    add("warps-zero", ["--image", "clear", "--warps", "0"], rc=1)
    add("frames", ["--image", "clear", "--frames", "2"])

    # ---- 参数 / 校验 ----
    add("param", ["--image", "clear", "--param", "0=16"], out="16 个像素")
    add("param-color", ["--image", "clear", "--param", "4=0xff00ffff"], out="0xff00ffff")
    add("param-twice", ["--image", "clear", "--param", "0=16", "--param", "0=32"])
    add("param-unaligned", ["--image", "clear", "--param", "3=1"], rc=1)
    add("param-bad", ["--image", "clear", "--param", "0"], rc=1, err="OFF=VAL")
    add("params-alias", ["--image", "clear", "--params", "16"], err="旧名")
    add("check", ["--image", "clear", "--check"])
    add("no-check", ["--image", "clear", "--no-check"])
    add("init", ["--image", "abs", "--init"])
    add("no-init", ["--image", "abs", "--no-init", "--no-check"])

    # ---- 周期 / 尺寸 ----
    add("max-cycles", ["--image", "clear", "--max-cycles", "40"], rc=1, err="TIMEOUT")
    add("cycles-alias", ["--image", "clear", "--cycles", "500000"], err="旧名")
    add("fb", ["--image", "clear", "--fb", "32x32"])
    add("wh", ["--image", "clear", "--w", "32", "--h", "32"])
    add("fb-bad", ["--image", "clear", "--fb", "abc"], rc=1)
    add("fb-base", ["--image", "clear", "--fb-base", "0x10000000"])

    # ---- 输出 ----
    add("fb-out", ["--image", "clear", "--fb-out", "{work}/clear.ppm"],
        files=[("clear.ppm", 15)],
        check=lambda c, p: (c.path("clear.ppm").read_bytes()[:2] == b"P6"))
    add("dump-with-file", ["--image", "clear", "--dump", "0x10000000,32,{work}/dump1.bin"],
        files=[("dump1.bin", 128)])
    add("dump-default-file", ["--image", "clear", "--dump", "0x10000000,32"])
    add("json-needs-manifest", ["--image", "clear", "--json", "{work}/x.json"], rc=1)
    add("quiet", ["--image", "clear", "--quiet"], out=None)
    add("trace", ["--image", "clear", "--trace"])

    # ---- 清单 ----
    add("manifest", ["--manifest", MANIFEST], out="通过")
    add("manifest-gemm", ["--manifest", "{work}/gemm.kmeta"], out="通过")
    add("manifest-gemm-split", ["--manifest", "{work}/gemm-split.kmeta"], out="通过")
    add("manifest-gemm-wrap", ["--manifest", "{work}/gemm-wrap.kmeta"], out="通过")
    add("manifest-gemm-short", ["--manifest", "{work}/gemm-short.kmeta"], rc=1, err="14")
    add("manifest-gemm-overflow", ["--manifest", "{work}/gemm-overflow.kmeta"], rc=1, err="0x100000000")
    add("manifest-gemm-async", ["--manifest", "{work}/gemm-async.kmeta"], rc=1, err="async")
    add("manifest-abs-path", ["--manifest", str(ROOT / MANIFEST)])
    add("manifest-missing", ["--manifest", "no_such.kmeta"], rc=1, err="读不到清单")
    add("manifest-json", ["--manifest", MANIFEST, "--json", "{work}/out.json", "--quiet"],
        files=[("out.json", 20)],
        check=lambda c, p: json.loads((c.path("out.json")).read_text())["ok"] is True)
    add("manifest-golden-bad", [], rc=3, err="不符")   # 下面单独构造
    add("manifest-clear-matmul", ["--manifest", "{work}/clear-matmul.kmeta"], out="通过")

    if is_rtl:
        add("tinygpt-sm-missing", ["--tinygpt-sm", "{work}/no-model"], rc=1, err="sm-request.txt")
        add("tinygpt-sm-conflict", ["--tinygpt-sm", "{work}", "--tinygpt", "{work}"], rc=1, err="--tinygpt-sm")
        add("tinygpt-missing", ["--tinygpt", "{work}/no-model"], rc=1, err="request.txt")
        add("tinygpt-conflict", ["--tinygpt", "{work}", "--image", "clear"], rc=1, err="--tinygpt")
        add("fps-view", ["--image", "clear", "--view", "--frames", "1", "--fps", "0"])
        add("ppm-dir", ["--image", "clear", "--frames", "2", "--ppm-dir", "{work}/ppm"],
            check=lambda c, p: len(list((c.work / "ppm").glob("frame_*.ppm"))) == 2)
        add("ascii", ["--image", "clear", "--ascii", "--ascii-cols", "16", "--ascii-rows", "2"])
        add("scale-vsync", ["--image", "clear", "--view", "--frames", "1",
                            "--scale", "2", "--vsync"])
        add("trace-rtl", ["--image", "clear", "--trace-rtl"])
        add("perf-default", ["--image", "clear"], err="性能日志", check=check_perf)
        add("perf-conflict", ["--no-perf", "--perf-log", "{work}/off.log"], rc=1, err="不能和")
        add("perf-manifest", ["--manifest", MANIFEST, "--perf-log", "{work}/manifest.log"],
            check=lambda c, p: "AXI vs RTL: OK" in c.path("manifest.log").read_text())
        add("manifest-ring-wrap", ["--manifest", "{work}/badpkg/long.kmeta"], out="通过")
        add("perf-hybrid-overlap", ["--manifest", "sw/tests/hybrid_frame/hybrid_frame.kmeta",
                                    "--perf-log", "{work}/hybrid.log"],
            check=lambda c, p: re.search(r"\boverlap=[1-9]\d*", c.path("hybrid.log").read_text())
            is not None and "AXI vs RTL: OK" in c.path("hybrid.log").read_text())
        add("launch-sem", ["clear", "--fb", "37x1", "--frames", "3", "--fps", "0",
                           "--dump", "0x03000000,1,{work}/sem.bin"], out="校验通过",
            check=lambda c, p: int.from_bytes(c.path("sem.bin").read_bytes(), "little") == 3)
        # 64 像素，24 lane，通用路径的最后一轮只有部分 warp 有效。
        add("anim-tail", ["anim", "--warps", "3", "--fb", "8x8", "--frames", "3",
                                 "--fps", "0", "--dump", "0x10000100,32,{work}/tail.bin"],
            out="校验通过", check=lambda c, p: c.path("tail.bin").read_bytes() == bytes(128))
        add("perf-scene", ["--scene", "gfx2d", "--frames", "2", "--perf-log", "{work}/scene.log"],
            check=lambda c, p: "frames=2 " in c.path("scene.log").read_text()
            and "AXI vs RTL: OK" in c.path("scene.log").read_text())
        add("perf-failed", ["matmul", "--warps", "8", "--perf-log", "{work}/error.log"],
            rc=1, check=lambda c, p: "exit=1 " in c.path("error.log").read_text())
        add("fst", ["--image", "clear", "--fst", "{work}/wave.fst"],
            files=[("wave.fst", 1)])
        add("vcd", ["--image", "clear", "--vcd", "{work}/wave.vcd"], rc=1, err="trace")
        add("box", ["--image", "anim", "--box", "8"], out="半径 8")
        add("box-param", ["anim", "--box", "8", "--param", "24=5"], out="半径 5")
        add("scene", ["--scene", "gfx2d", "--frames", "2", "--quiet"], out="校验通过", timeout=600)
        add("scene-unknown", ["--scene", "bogus"], rc=1, err="未知场景")
        add("scene-mutex", ["--scene", "gfx2d", "--image", "clear"], rc=1, err="不能和")
        add("scene-json", ["--scene", "gfx2d", "--frames", "1", "--json", "{work}/scene.json", "--quiet"],
            files=[("scene.json", 20)],
            check=lambda c, p: json.loads(c.path("scene.json").read_text())["ok"] is True)
    else:
        add("view", ["--image", "clear", "--view"], timeout=120)
        add("trace-instr", ["--image", "clear", "--trace-instr"])
        add("debug-quit", ["--image", "clear", "--debug"], stdin="q\n", timeout=120)
        add("div-cost", ["--image", "clear", "--div-cost", "10"])
        add("strict-mem", ["--image", "clear", "--strict-mem"])
        add("dump-regs", ["--image", "clear", "--dump-regs"], out="寄存器")
        add("verbose", ["--image", "clear", "--verbose"])
        add("log", ["--image", "clear", "--log", "{work}/run.log", "--log-level", "info"],
            files=[("run.log", 10)])
        add("direct", ["--image", "clear", "--direct"])
        add("cp-script", [], out="命令脚本")   # 下面单独构造
        add("cp-demo", ["--image", "clear", "--cp-demo"])
        add("cp-fill", ["--image", "clear", "--cp-fill", "4"])
        add("write-word", ["--image", "clear", "--write-word", "0x10000000=0xff00ff00"])
        add("load-extra", [])       # 下面单独构造

    # ---- 非法用法 ----
    add("unknown-option", ["--image", "clear", "--nope"], rc=1, err="未知选项")
    add("missing-value", ["--image"], rc=1, err="缺少参数")
    add("bad-image", ["--image", "nope_xyz"], rc=1, err=("找不到镜像" if is_rtl else "读不到镜像"))
    if is_rtl:
        add("simu-only-option", ["--image", "clear", "--debug"], rc=1, err="不适用")
    else:
        add("rtl-only-option", ["--image", "clear", "--ascii"], rc=1, err="不适用")
    return C


_WORK_HOLDER = {}


def build_special(ctx, C):
    """需要临时文件的用例：坏黄金、cp-script、load-extra。"""
    work = pathlib.Path(ctx.work)
    # 复制整个 2D 用例包, 把 check 指向全 0 黄金 -> 必须校验失败
    pkg = work / "badpkg"
    shutil.copytree(ROOT / "sw/tests/gfx2d_ops", pkg)
    (pkg / "bad.golden").write_bytes(b"\0" * 3072 * 4)
    text = (pkg / "gfx2d_ops.kmeta").read_text()
    # 追加一整圈命令，若未先提交就回卷，会覆盖绘图指令。
    (pkg / "long.kmeta").write_text(text + "\n" + "cmd flush\n" * 64)
    lines = []
    for ln in text.splitlines():
        if ln.startswith("check "):
            parts = ln.split()
            ln = "check " + parts[1] + " words=3072 file=bad.golden"
        lines.append(ln)
    (pkg / "bad.kmeta").write_text("\n".join(lines) + "\n")
    for c in C:
        if c["name"] == "manifest-golden-bad":
            c["args"] = ["--manifest", str(pkg / "bad.kmeta"), "--quiet"]

    # 转置 B，两个有符号点积，独立给出期望结果。无需训练依赖。
    (work / "gemm-a.bin").write_bytes(struct.pack("<4b", -128, 3, 2, 0))
    (work / "gemm-b.bin").write_bytes(struct.pack("<8b", -1, 5, -2, 1, 0, 127, 0, 0))
    (work / "gemm-c.bin").write_bytes(struct.pack("<2i", 139, 126))
    (work / "gemm.kmeta").write_text(
        "schema 1\nname gemm\nmem 0x80000000 file=gemm-a.bin\nmem 0x80000010 file=gemm-b.bin\n"
        "cmd gemm 0x80000000 0x80000010 0x80000020 0x20001 3 0 0 0x200 0 0 0 0 0 0\n"
        "check 0x80000020 words=2 file=gemm-c.bin\n")
    (work / "gemm-short.kmeta").write_text("schema 1\ncmd gemm 0 0 0\n")
    desc = (work / "gemm.kmeta").read_text()
    (work / "gemm-overflow.kmeta").write_text(desc.replace("cmd gemm 0x80000000", "cmd gemm 0x100000000"))
    (work / "gemm-async.kmeta").write_text(desc.replace("cmd gemm ", "cmd gemm async "))

    # 两条 K=16 命令共用整行量化值和跨度，首块覆盖，次块累加。
    a_rows = [list(range(-16, 16)), [127, -128]*16]
    b_rows = [[2]*16 + [-1]*16, list(range(32)), [-4, 3]*16]
    (work / "split-a.bin").write_bytes(struct.pack("<64b", *sum(a_rows, [])))
    (work / "split-b.bin").write_bytes(struct.pack("<96b", *sum(b_rows, [])))
    dots = [sum(x*y for x, y in zip(a, b)) for a in a_rows for b in b_rows]
    (work / "split-c.bin").write_bytes(struct.pack("<6i", *dots))
    (work / "gemm-split.kmeta").write_text(
        "schema 1\nname split_k\nmem 0x80000000 file=split-a.bin\nmem 0x80000040 file=split-b.bin\n"
        "cmd gemm 0x80000000 0x80000040 0x800000a0 0x30002 16 0x200020 0 0x200 0 0 0 0 0 0\n"
        "cmd gemm 0x80000010 0x80000050 0x800000a0 0x30002 16 0x200020 0 0x300 0 0 0 0 0 0\n"
        "check 0x800000a0 words=6 file=split-c.bin\n")
    (work / "old-c.bin").write_bytes(struct.pack("<2i", 2**31-1, -127))
    (work / "wrap-c.bin").write_bytes(struct.pack("<2I", 2**31+138, 0xffffffff))
    (work / "gemm-wrap.kmeta").write_text(
        desc.replace("cmd gemm ", "mem 0x80000020 file=old-c.bin\ncmd gemm ")
            .replace(" 0x200 ", " 0x300 ").replace("file=gemm-c.bin", "file=wrap-c.bin"))

    # 两个镜像共用上传地址。先用 clear 写出全 1.0 的 B，再用 matmul 算前 8 行。
    # K 块按 24、16、8、0 累加时先抵消大数，结果是 0.25。升序则会舍入为 0。
    images = ROOT / "sim/simulator/build"
    a = [0.0] * 32
    a[0], a[8], a[24] = 0.25, 2**26, -(2**26)
    (work / "a.bin").write_bytes(b"".join(struct.pack("<f", x) * 32 for x in a))
    (work / "c.golden").write_bytes(struct.pack("<f", 0.25) * (8 * 32))
    (work / "clear-matmul.kmeta").write_text(
        "schema 2\nname clear_matmul\nmem 0x10001000 file=a.bin\n"
        f"image {images}/clear.bin\nparam 0 1024\nparam 4 0x3f800000\nparam 8 32\n"
        "param 12 0\nparam 16 0\nlaunch warps=4\n"
        f"image {images}/matmul.bin\nparam 0 0x10001000\nparam 4 0x10000000\n"
        "param 8 0x10002000\nparam 12 32\nparam 16 32\nparam 20 32\nparam 24 8\n"
        "launch warps=1\ncheck 0x10002000 words=256 file=c.golden\n")

    # cp-script: 2D 引擎的最小命令流(配 64x48 视口)
    if ctx.backend == "simu":
        script = work / "cp.txt"
        script.write_text(
            "setreg 0x00 64\nsetreg 0x04 48\nsetreg 0x08 256\nsetreg 0x0c 0\n"
            "fill 0x10000000 0xff203040 0 0 64 48\nflush\ndoorbell\n")
        extra = work / "extra.bin"
        extra.write_bytes(bytes(range(16)))
        for c in C:
            if c["name"] == "cp-script":
                c["args"] = ["--image", "clear", "--cp-script", str(script), "--no-check"]
                c["out"] = "命令脚本"
            if c["name"] == "load-extra":
                c["args"] = ["--image", "clear", "--load-extra", f"{extra}@0x10000000"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--backend", required=True, choices=["simu", "rtl"])
    ap.add_argument("--cwd", default=None)
    ap.add_argument("--only", default=None)
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()

    bin_path = pathlib.Path(a.bin).resolve()
    cwd = pathlib.Path(a.cwd).resolve() if a.cwd else bin_path.parent.parent
    work = pathlib.Path(tempfile.mkdtemp(prefix=f"climatrix_{a.backend}_"))
    _WORK_HOLDER["work"] = work
    ctx = Ctx(bin_path, a.backend, cwd, work)
    C = cases(a.backend)
    build_special(ctx, C)

    if a.list:
        for c in C:
            print(c["name"])
        return 0

    sel = [c for c in C if not a.only or a.only in c["name"]]
    fails = 0
    for c in sel:
        try:
            p = ctx.run(c["args"], stdin=c.get("stdin"), timeout=c.get("timeout", 600))
        except subprocess.TimeoutExpired:
            print(f"FAIL {c['name']}: 超时")
            fails += 1
            continue
        why = []
        both = p.stdout + p.stderr
        if c["rc"] is not None and p.returncode != c["rc"]:
            why.append(f"rc={p.returncode} 期望 {c['rc']}")
        if c.get("out") and c["out"] not in both:
            why.append(f"stdout 缺 {c['out']!r}")
        if c.get("err") and c["err"] not in both:
            why.append(f"stderr 缺 {c['err']!r}")
        for rel, nbytes in c.get("files", []):
            f = ctx.path(rel)
            if not f.exists() or f.stat().st_size < nbytes:
                why.append(f"缺文件/太小 {rel}")
        if c.get("check"):
            try:
                ok = c["check"](ctx, p)
            except Exception as e:  # noqa: BLE001
                ok, why = False, why + [f"check 抛异常 {e!r}"]
            if not ok:
                why.append("check 失败")
        if not why:
            print(f"PASS {c['name']}")
        else:
            fails += 1
            print(f"FAIL {c['name']}: " + "; ".join(why))
            tail = (p.stdout + p.stderr).strip().splitlines()[-4:]
            for ln in tail:
                print("     | " + ln)
    print(f"\n{a.backend}: {len(sel) - fails}/{len(sel)} 通过")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
