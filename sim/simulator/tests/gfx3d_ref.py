#!/usr/bin/env python3
"""3D 引擎的独立参考模型 —— 按 docs/GFX.md §10 从零实现一遍, 与 C++ 引擎逐像素对拍。

为什么要独立实现: 透视除法、视口变换、背面剔除的符号、透视校正插值(插 c/w 与 1/w 再相除)、
深度的 f32 舍入 —— 每一条都是"错一位就看不出来"的东西(画面依然是个三角形)。判据只能是与
另一个实现产出**同一份帧缓冲与深度缓冲**。

用法(与模拟器吃同一份命令脚本):
    python3 tests/gfx3d_ref.py --script s.txt --fb-base 0x10000000 --fb-words 4096 --out exp.txt
可选:
    --preload 0x80000000 d.txt   从模拟器的 --dump 文件预载一段内存(顶点缓冲)
    --depth-base 0x20000000 --depth-words 4096 --depth-out depth.txt

脚本里认识的命令(其余行忽略): 3dsetreg / 3dclear / 3ddraw / mem / write_reg 0x38
"""

import argparse
import math
import struct
import sys

FB_REG_OFF = 0x38          # CMDS §7: FB_BASE(与 2D 参考模型同一套口径)


def f32(x):
    """把结果截成 FP32 —— §10.10 的 EXACT 级别要求每个 FP32 运算后立即舍入。"""
    return struct.unpack("<f", struct.pack("<f", x))[0]


def bits_f32(w):
    return struct.unpack("<f", struct.pack("<I", w & 0xFFFF_FFFF))[0]


def f32_bits(v):
    return struct.unpack("<I", struct.pack("<f", v))[0]


def clamp_u8(v):
    if not v > 0.0:            # 同时挡住 NaN
        return 0
    if v > 1.0:
        v = 1.0
    return int((v * 255.0) + 0.5)


def clamp_bits(v, n):
    if not v > 0.0:
        return 0
    if v > 1.0:
        v = 1.0
    return int(v * ((1 << n) - 1) + 0.5)


def to_fx(v):
    """§5.2: s32.16 定点, 与 C++ 的 llround 一致(半值远离 0)。"""
    x = v * 65536.0
    return int(math.floor(x + 0.5)) if x >= 0 else int(math.ceil(x - 0.5))


# ── GFX §10.10: FP32 确定性运算 ──────────────────────────────────────────
# Python 的 float 是 double。为了与 C++ 的 float 逐位一致，每个乘/加/减/除之后都
# 立刻截成 FP32。加/减/乘的 double 中间结果是精确的（float32 的 24 位有效数字在
# double 的 53 位里放得下），所以这里不会引入双重舍入；除法由 f32 统一到最近偶数。
def fadd(a, b):
    return f32(a + b)


def fsub(a, b):
    return f32(a - b)


def fmul(a, b):
    return f32(a * b)


def fdiv(a, b):
    return f32(a / b)


class Ref3D:
    def __init__(self):
        self.mem = {}                     # 字地址 → 值(未写过 = 0)
        self.fb_base = 0x1000_0000
        self.fb_size = 8 << 20
        # 寄存器(GFX.md §10.3)
        self.fb_w = self.fb_h = self.fb_stride = 0
        self.fb_fmt = 0
        self.depth_base = 0
        self.depth_test = 0               # 0 ALWAYS, 1 LESS, 2 LEQUAL
        self.depth_write = False
        self.cull_mode = 0                # 0 none, 1 丢 area<0, 2 丢 area>0
        self.blend = 0
        self.vp_x = self.vp_y = self.vp_w = self.vp_h = 0.0
        self.sx = self.sy = self.sw = self.sh = 0
        self.stats = dict(tris=0, culled=0, rejected=0, px=0, zfail=0, clipped=0)

    # ── 内存 ──
    def ld(self, addr):
        return self.mem.get(addr & ~3, 0)

    def st(self, addr, v):
        self.mem[addr & ~3] = v & 0xFFFF_FFFF

    # ── 派生量 ──
    def bpp(self):
        return 2 if self.fb_fmt == 1 else 4

    def stride(self):
        return self.fb_stride or (self.fb_w * self.bpp())

    def clipped(self, x, y):
        if not (self.sw and self.sh):
            return False
        return not (self.sx <= x < self.sx + self.sw and self.sy <= y < self.sy + self.sh)

    # ── 像素 ──
    def expand(self, bits):
        if self.fb_fmt == 1:
            return (f32(((bits >> 11) & 0x1F) / 31.0), f32(((bits >> 5) & 0x3F) / 63.0),
                    f32((bits & 0x1F) / 31.0), 1.0)
        return (f32(((bits >> 16) & 0xFF) / 255.0), f32(((bits >> 8) & 0xFF) / 255.0),
                f32((bits & 0xFF) / 255.0), f32(((bits >> 24) & 0xFF) / 255.0))

    def convert(self, c):
        if self.fb_fmt == 1:
            return (clamp_bits(c[0], 5) << 11) | (clamp_bits(c[1], 6) << 5) | clamp_bits(c[2], 5)
        return ((clamp_u8(c[3]) << 24) | (clamp_u8(c[0]) << 16) |
                (clamp_u8(c[1]) << 8) | clamp_u8(c[2]))

    def load_pixel(self, addr):
        if self.fb_fmt == 1:
            w = self.ld(addr)
            return self.expand((w >> 16) if (addr & 2) else (w & 0xFFFF))
        return self.expand(self.ld(addr))

    def emit(self, addr, c):
        if not (self.fb_base <= addr and (addr - self.fb_base) + self.bpp() <= self.fb_size):
            self.stats["clipped"] += 1
            return
        out = c
        if self.blend:                                    # §6.2, 逐通道 FP32(与 2D 同一规则)
            d = self.load_pixel(addr)
            if self.blend == 1:                           # SRC_OVER
                a = f32(c[3])
                out = tuple(f32(f32(c[i] * a) + f32(d[i] * f32(1.0 - a))) for i in range(4))
            else:                                         # ADD
                out = tuple(min(f32(c[i] + d[i]), 1.0) for i in range(4))
        bits = self.convert(out)
        if self.bpp() == 4:
            self.st(addr, bits)
        else:
            cur = self.ld(addr)
            self.st(addr, ((cur & 0x0000_FFFF) | (bits << 16)) if (addr & 2)
                    else ((cur & 0xFFFF_0000) | (bits & 0xFFFF)))

    def load_depth(self, addr):
        return bits_f32(self.ld(addr))

    def store_depth(self, addr, d):
        self.st(addr, f32_bits(d))

    # ── 命令 ──
    def set_reg(self, off, val):
        m = 0xFFFF_FFFF
        if off == 0x00: self.fb_w = val
        elif off == 0x04: self.fb_h = val
        elif off == 0x08: self.fb_stride = val
        elif off == 0x0C: self.fb_fmt = val
        elif off == 0x10: self.depth_base = val
        elif off == 0x14: self.depth_test = val
        elif off == 0x18: self.depth_write = val != 0
        elif off == 0x1C: self.cull_mode = val
        elif off == 0x20: self.blend = val
        elif off == 0x24: self.vp_x = bits_f32(val)
        elif off == 0x28: self.vp_y = bits_f32(val)
        elif off == 0x2C: self.vp_w = bits_f32(val)
        elif off == 0x30: self.vp_h = bits_f32(val)
        elif off == 0x34: self.sx = val & m
        elif off == 0x38: self.sy = val & m
        elif off == 0x3C: self.sw = val & m
        elif off == 0x40: self.sh = val & m
        else:
            raise SystemExit("参考模型: 未定义的 3D 寄存器偏移 0x%02x" % off)

    def clear(self, color, depth_bits):
        bits = (color & 0xFFFF) if self.fb_fmt == 1 else color
        d = bits_f32(depth_bits)
        stride, bpp = self.stride(), self.bpp()
        for y in range(self.fb_h):
            for x in range(self.fb_w):
                addr = self.fb_base + y * stride + x * bpp
                if bpp == 4:
                    self.st(addr, bits)
                else:
                    cur = self.ld(addr)
                    self.st(addr, ((cur & 0x0000_FFFF) | (bits << 16)) if (addr & 2)
                            else ((cur & 0xFFFF_0000) | (bits & 0xFFFF)))
        if self.depth_base:
            for i in range(self.fb_w * self.fb_h):
                self.store_depth(self.depth_base + i * 4, d)

    def draw(self, vtx_addr, count, flags):
        clip_en = (flags & 1) != 0
        for t in range(0, count - 2, 3):
            vs = []
            w_ok = True
            for k in range(3):
                a = vtx_addr + (t + k) * 32
                vals = [bits_f32(self.ld(a + j * 4)) for j in range(8)]
                v = dict(x=vals[0], y=vals[1], z=vals[2], w=vals[3],
                         r=vals[4], g=vals[5], b=vals[6], a=vals[7])
                if not (v["w"] > 0.0):
                    w_ok = False
                vs.append(v)
            self.stats["tris"] += 1
            if not w_ok:
                self.stats["rejected"] += 1
                continue
            # §10.5.2 透视除法 + 视口变换（FP32，每个运算后舍入；§10.10）
            for v in vs:
                iw = fdiv(1.0, v["w"])
                ndc_x = fmul(v["x"], iw)
                ndc_y = fmul(v["y"], iw)
                ndc_z = fmul(v["z"], iw)
                tx = fadd(fmul(ndc_x, 0.5), 0.5)
                ty = fsub(0.5, fmul(ndc_y, 0.5))
                v["sx"] = fadd(self.vp_x, fmul(tx, self.vp_w))
                v["sy"] = fadd(self.vp_y, fmul(ty, self.vp_h))
                v["iw"] = iw
                # c/w 在顶点上预乘，逐像素只插值 cw 与 iw（§10.5.5）
                v["cw"] = (fmul(v["r"], iw), fmul(v["g"], iw),
                           fmul(v["b"], iw), fmul(v["a"], iw))
                z01 = fadd(fmul(ndc_z, 0.5), 0.5)
                v["z01"] = f32(min(max(z01, 0.0), 1.0))
            self.triangle(vs[0], vs[1], vs[2], clip_en)

    def triangle(self, v0, v1, v2, clip_en):
        X0, Y0 = to_fx(v0["sx"]), to_fx(v0["sy"])
        X1, Y1 = to_fx(v1["sx"]), to_fx(v1["sy"])
        X2, Y2 = to_fx(v2["sx"]), to_fx(v2["sy"])

        def edge(ax, ay, bx, by, px, py):
            return (bx - ax) * (py - ay) - (by - ay) * (px - ax)

        area = edge(X0, Y0, X1, Y1, X2, Y2)
        if area == 0:
            self.stats["rejected"] += 1
            return
        if (self.cull_mode == 1 and area < 0) or (self.cull_mode == 2 and area > 0):
            self.stats["culled"] += 1
            return
        sgn = -1 if area < 0 else 1
        A = sgn * area
        invA = fdiv(1.0, f32(float(A)))          # §10.10: setup 一次 1/A

        ea = [(X0, Y0, X1, Y1), (X1, Y1, X2, Y2), (X2, Y2, X0, Y0)]
        tl = []
        for (ax, ay, bx, by) in ea:
            dx, dy = sgn * (bx - ax), sgn * (by - ay)
            tl.append(dy > 0 or (dy == 0 and dx < 0))

        minx = min(v0["sx"], v1["sx"], v2["sx"])
        maxx = max(v0["sx"], v1["sx"], v2["sx"])
        miny = min(v0["sy"], v1["sy"], v2["sy"])
        maxy = max(v0["sy"], v1["sy"], v2["sy"])
        bx0 = max(0, int(math.floor(minx)))
        bx1 = min(self.fb_w - 1, int(math.ceil(maxx)))
        by0 = max(0, int(math.floor(miny)))
        by1 = min(self.fb_h - 1, int(math.ceil(maxy)))
        stride, bpp = self.stride(), self.bpp()

        for py in range(by0, by1 + 1):
            for px in range(bx0, bx1 + 1):
                CX, CY = px * 65536 + 32768, py * 65536 + 32768       # 像素中心(§5.1)
                e0 = sgn * edge(X0, Y0, X1, Y1, CX, CY)
                e1 = sgn * edge(X1, Y1, X2, Y2, CX, CY)
                e2 = sgn * edge(X2, Y2, X0, Y0, CX, CY)
                if not (e0 > 0 or (e0 == 0 and tl[0])):
                    continue
                if not (e1 > 0 or (e1 == 0 and tl[1])):
                    continue
                if not (e2 > 0 or (e2 == 0 and tl[2])):
                    continue
                if clip_en and self.clipped(px, py):
                    self.stats["clipped"] += 1
                    continue
                # §10.10: 重心权重也是 FP32；每步都舍入
                l0 = fmul(f32(float(e1)), invA)
                l1 = fmul(f32(float(e2)), invA)
                l2 = fmul(f32(float(e0)), invA)

                # §10.5.4 深度: z/w 在屏幕空间仿射
                depth = fadd(fadd(fmul(l0, v0["z01"]), fmul(l1, v1["z01"])),
                             fmul(l2, v2["z01"]))
                paddr = self.fb_base + py * stride + px * bpp
                if self.depth_base and self.depth_test != 0:
                    old = self.load_depth(self.depth_base + (py * self.fb_w + px) * 4)
                    ok = (depth < old) if self.depth_test == 1 else (depth <= old)
                    if not ok:
                        self.stats["zfail"] += 1
                        continue

                # §10.5.5 透视校正: 插 c/w 与 1/w，再乘一次 1/iw
                iw = fadd(fadd(fmul(l0, v0["iw"]), fmul(l1, v1["iw"])), fmul(l2, v2["iw"]))
                invIw = fdiv(1.0, iw)
                c = tuple(fmul(fadd(fadd(fmul(l0, v0["cw"][i]), fmul(l1, v1["cw"][i])),
                                    fmul(l2, v2["cw"][i])), invIw) for i in range(4))

                if self.depth_base and self.depth_write:
                    self.store_depth(self.depth_base + (py * self.fb_w + px) * 4, depth)
                self.emit(paddr, c)
                self.stats["px"] += 1

    # ── 脚本 ──
    def parse(self, path):
        ops = []
        for line in open(path, encoding="utf-8"):
            line = line.split("#")[0].split()
            if not line:
                continue
            try:
                n = [int(t, 0) for t in line[1:]]
            except ValueError:
                continue
            ops.append((line[0], n))
        return ops

    def execute(self, ops):
        for op, n in ops:
            if op == "mem":
                for i, v in enumerate(n[1:]):
                    self.st(n[0] + i * 4, v)
            elif op == "write_reg" and len(n) >= 2 and n[0] == FB_REG_OFF:
                self.fb_base = n[1]
            elif op == "3dsetreg" and len(n) >= 2:
                self.set_reg(n[0] & 0xFFFF, n[1])
            elif op == "3dclear" and len(n) >= 2:
                self.clear(n[0], n[1])
            elif op == "3ddraw" and len(n) >= 3:
                self.draw(n[0], n[1], n[2])
            # 其余行(2D/CP 命令)与本模型无关


def load_dump(path):
    """读模拟器 --dump 的输出(每行 "地址 十六进制 浮点"), 返回 [(addr, [word...])]。"""
    out = []
    for line in open(path, encoding="utf-8"):
        p = line.split()
        if len(p) >= 2:
            out.append((int(p[0], 16), [int(p[1], 16)]))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", required=True)
    ap.add_argument("--fb-base", default="0x10000000")
    ap.add_argument("--fb-words", type=int, default=4096)
    ap.add_argument("--out", required=True)
    ap.add_argument("--preload", nargs=2, action="append", default=[],
                    metavar=("ADDR", "DUMPFILE"))
    ap.add_argument("--depth-base", default="0")
    ap.add_argument("--depth-words", type=int, default=0)
    ap.add_argument("--depth-out", default="")
    a = ap.parse_args()

    ref = Ref3D()
    ref.fb_base = int(a.fb_base, 0)
    ops = ref.parse(a.script)
    for addr, path in a.preload:
        for base, words in load_dump(path):
            for i, v in enumerate(words):
                ref.st(int(addr, 0) + i * 4, v)
    ref.execute(ops)

    with open(a.out, "w", encoding="utf-8") as f:
        for i in range(a.fb_words):
            addr = ref.fb_base + i * 4
            f.write("0x%08x 0x%08x\n" % (addr, ref.ld(addr)))
    if a.depth_out:
        dbase = int(a.depth_base, 0)
        with open(a.depth_out, "w", encoding="utf-8") as f:
            for i in range(a.depth_words):
                addr = dbase + i * 4
                f.write("0x%08x 0x%08x\n" % (addr, ref.ld(addr)))
    print("3D 参考模型: 帧缓冲 %d 字 → %s (三角形 %d, 剔除 %d, 丢弃 %d, 像素 %d, 深度失败 %d)"
          % (a.fb_words, a.out, ref.stats["tris"], ref.stats["culled"], ref.stats["rejected"],
             ref.stats["px"], ref.stats["zfail"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
