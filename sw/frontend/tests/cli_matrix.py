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
import shutil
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
    add("manifest-abs-path", ["--manifest", str(ROOT / MANIFEST)])
    add("manifest-missing", ["--manifest", "no_such.kmeta"], rc=1, err="读不到清单")
    add("manifest-json", ["--manifest", MANIFEST, "--json", "{work}/out.json", "--quiet"],
        files=[("out.json", 20)],
        check=lambda c, p: json.loads((c.path("out.json")).read_text())["ok"] is True)
    add("manifest-golden-bad", [], rc=3, err="不符")   # 下面单独构造

    if is_rtl:
        add("fps-view", ["--image", "clear", "--view", "--frames", "1", "--fps", "0"])
        add("ppm-dir", ["--image", "clear", "--frames", "2", "--ppm-dir", "{work}/ppm"],
            check=lambda c, p: len(list((c.work / "ppm").glob("frame_*.ppm"))) == 2)
        add("ascii", ["--image", "clear", "--ascii", "--ascii-cols", "16", "--ascii-rows", "2"])
        add("scale-vsync", ["--image", "clear", "--view", "--frames", "1",
                            "--scale", "2", "--vsync"])
        add("trace-rtl", ["--image", "clear", "--trace-rtl"])
        add("fst", ["--image", "clear", "--fst", "{work}/wave.fst"],
            files=[("wave.fst", 1)])
        add("vcd", ["--image", "clear", "--vcd", "{work}/wave.vcd"], rc=1, err="trace")
        add("box", ["--image", "anim", "--box", "8", "--no-check"])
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
