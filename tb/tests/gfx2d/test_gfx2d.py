"""gfx2d 最小 2D 引擎的 cocotb 用例。

DUT 是 `tb/harness/rtl/gfx2d_wrap.sv`:gfx2d + axi_ram_model。用例只从
CP 风格命令口发 SET_REG/FILL/FLUSH, 然后经 host 旁路检查帧缓冲内容。
"""

from itertools import permutations
import os
from pathlib import Path
import random
import struct
import subprocess
from tempfile import TemporaryDirectory

import cocotb
from cocotb.clock import Clock
from cocotb.utils import get_sim_time
from cocotb.triggers import FallingEdge, RisingEdge, Timer

from harness.lib.tb import Scoreboard

FB_BASE = 0x1000_0000
# 每个用例用不同的 4KB 窗口，避免同一仿真内上一个用例的 RAM 残留。
FB0 = FB_BASE
FB1 = FB_BASE + 0x1000
FB2 = FB_BASE + 0x2000
FB3 = FB_BASE + 0x3000
FB4 = FB_BASE + 0x4000
FB5 = FB_BASE + 0x5000
FB6 = FB_BASE + 0x7000
FB7 = FB_BASE + 0x8000
FB8 = FB_BASE + 0x9000
SRC_BASE = FB_BASE + 0x6000
VTX_BASE = FB_BASE + 0xA000

OP_FILL = 0x10
OP_BLIT = 0x11
OP_DRAW = 0x12
OP_SET_REG = 0x13
OP_FLUSH = 0x14

REG_FB_WIDTH = 0x00
REG_FB_HEIGHT = 0x04
REG_FB_STRIDE = 0x08
REG_FB_FORMAT = 0x0C
REG_SCISSOR_X = 0x10
REG_SCISSOR_Y = 0x14
REG_SCISSOR_W = 0x18
REG_SCISSOR_H = 0x1C
REG_BLEND_MODE = 0x20

ERR_NONE = 0
ERR_BAD_FORMAT = 1
ERR_BAD_REG = 2
ERR_BAD_ALIGN = 3
ERR_OUT_OF_RANGE = 4
ERR_BAD_PRIM = 5
ERR_BAD_PARAM = 6
ERR_BUS_ERROR = 7


async def fresh(dut):
    """启动时钟、复位、空闲所有输入。"""
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    dut.rst.value = 1
    dut.cmd_valid.value = 0
    dut.cmd_opcode.value = 0
    dut.cmd_len.value = 0
    dut.cmd_wvalid.value = 0
    dut.cmd_wdata.value = 0
    dut.cmd_wlast.value = 0
    dut.err_clr.value = 0
    dut.fb_base.value = FB_BASE
    dut.hold_aw.value = 0
    dut.hold_b.value = 0
    dut.inject_r_err.value = 0
    dut.inject_b_err.value = 0
    dut.host_we.value = 0
    dut.host_addr.value = 0
    dut.host_wdata.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst.value = 0
    await FallingEdge(dut.clk)


async def _wait_cmd_ready(dut, cycles=200):
    for _ in range(cycles):
        if int(dut.cmd_ready.value):
            return
        await FallingEdge(dut.clk)
    raise AssertionError("cmd_ready 超时")


async def send_cmd(dut, opcode: int, params: list[int]):
    """发一条 2D 命令(两字头 + payload), 返回时 payload 已全部送出。"""
    await FallingEdge(dut.clk)
    dut.cmd_opcode.value = opcode
    dut.cmd_len.value = 2 + len(params)
    dut.cmd_valid.value = 1
    await _wait_cmd_ready(dut)
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.cmd_valid.value = 0

    for i, p in enumerate(params):
        dut.cmd_wvalid.value = 1
        dut.cmd_wdata.value = p
        dut.cmd_wlast.value = 1 if i == len(params) - 1 else 0
        await _wait_cmd_ready(dut)
        await RisingEdge(dut.clk)
        await FallingEdge(dut.clk)
        dut.cmd_wvalid.value = 0
        dut.cmd_wlast.value = 0


async def wait_done(dut, cycles=500):
    """等待 DONE 或 ERROR; 返回 error code(0 表示正常完成)。"""
    for i in range(cycles):
        st = int(dut.status.value)
        if st & 0x4:
            return int(dut.error.value)
        if (st & 0x2) and not (st & 0x1):
            return ERR_NONE
        await FallingEdge(dut.clk)
    raise AssertionError(f"命令完成超时: status=0b{int(dut.status.value):03b}")


async def clear_error(dut):
    await FallingEdge(dut.clk)
    dut.err_clr.value = 1
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.err_clr.value = 0


async def set_reg(dut, off: int, val: int):
    await send_cmd(dut, OP_SET_REG, [off, val])
    return await wait_done(dut)


async def set_fb(dut, width: int, height: int, fmt: int, stride: int = 0,
                 sx: int = 0, sy: int = 0, sw: int = 0, sh: int = 0,
                 blend: int = 0, base: int = FB_BASE):
    dut.fb_base.value = base
    assert await set_reg(dut, REG_FB_WIDTH, width) == 0
    assert await set_reg(dut, REG_FB_HEIGHT, height) == 0
    assert await set_reg(dut, REG_FB_STRIDE, stride) == 0
    assert await set_reg(dut, REG_FB_FORMAT, fmt) == 0
    assert await set_reg(dut, REG_SCISSOR_X, sx) == 0
    assert await set_reg(dut, REG_SCISSOR_Y, sy) == 0
    assert await set_reg(dut, REG_SCISSOR_W, sw) == 0
    assert await set_reg(dut, REG_SCISSOR_H, sh) == 0
    assert await set_reg(dut, REG_BLEND_MODE, blend) == 0


async def fill(dut, dst: int, color: int, x: int, y: int, w: int, h: int):
    await send_cmd(dut, OP_FILL, [dst, color, (y << 16) | x, (h << 16) | w])
    return await wait_done(dut, cycles=20000)


async def blit(dut, src: int, dst: int, x: int, y: int, w: int, h: int,
               *, src_stride: int = 0, flags: int = 0, colkey: int = 0):
    await send_cmd(dut, OP_BLIT,
                   [src, dst, src_stride, (y << 16) | x,
                    (h << 16) | w, flags, colkey])
    return await wait_done(dut, cycles=20000)


def f32_bits(v: float) -> int:
    return struct.unpack("<I", struct.pack("<f", v))[0]


async def draw(dut, vtx_addr: int, count: int, *, flags: int = 0,
               prim: int = 0, fmt: int = 0):
    await send_cmd(dut, OP_DRAW,
                   [vtx_addr, count, (prim << 8) | fmt, flags, 0, 0])
    return await wait_done(dut, cycles=30000)


async def write_vertices(dut, addr: int, verts):
    words = []
    for (x, y, r, g, b, a) in verts:
        words += [f32_bits(x), f32_bits(y), f32_bits(r), f32_bits(g),
                  f32_bits(b), f32_bits(a)]
    for i, w in enumerate(words):
        await host_write(dut, addr + 4 * i, w)


async def host_write(dut, addr: int, data: int):
    await FallingEdge(dut.clk)
    dut.host_we.value = 1
    dut.host_addr.value = addr
    dut.host_wdata.value = data
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.host_we.value = 0
    await Timer(1, "ns")


async def host_read(dut, addr: int) -> int:
    await FallingEdge(dut.clk)
    dut.host_addr.value = addr
    await Timer(1, "ns")
    return int(dut.host_rdata.value)


@cocotb.test()
async def test_fill_argb8888(dut):
    """ARGB8888 全行 FILL: 每像素整字写, 4 行各一个 32B AXI 写。"""
    await fresh(dut)
    sb = Scoreboard("argb_fill")
    await set_fb(dut, 8, 4, 0)
    color = 0xAABBCCDD
    err = await fill(dut, FB0, color, 0, 0, 8, 4)
    sb.check_int(err, ERR_NONE, "fill error")
    for i in range(8 * 4):
        sb.check(await host_read(dut, FB0 + 4 * i), color, f"word{i}")
    aw_exp = 4 if int(dut.DATA_W.value) == 32 else 2
    sb.check_int(int(dut.stat_aw_cnt.value), aw_exp, "AW 事务数")
    sb.report()


@cocotb.test()
async def test_fill_rgb565_two_rows_one_line(dut):
    """RGB565 8×2: 两行共 32B, ROP 合并成一条 AXI 行写。"""
    await fresh(dut)
    sb = Scoreboard("rgb565_fill")
    await set_fb(dut, 8, 2, 1, base=FB1)
    color = 0xF800  # red, 5-6-5
    err = await fill(dut, FB1, color, 0, 0, 8, 2)
    sb.check_int(err, ERR_NONE, "fill error")
    for i in range(4):
        sb.check(await host_read(dut, FB1 + 4 * i), 0xF800F800, f"word{i}")
    sb.check_int(int(dut.stat_aw_cnt.value), 1, "AW 事务数")
    sb.report()


@cocotb.test()
async def test_fill_rgb565_partial_byte_strobe(dut):
    """RGB565 奇像素地址: 只写半字, 不得破坏同字另一半。"""
    await fresh(dut)
    sb = Scoreboard("rgb565_strobe")
    await set_fb(dut, 8, 1, 1, base=FB2)
    await host_write(dut, FB2, 0x11223344)
    err = await fill(dut, FB2 + 2, 0xF800, 1, 0, 1, 1)
    sb.check_int(err, ERR_NONE, "fill error")
    sb.check(await host_read(dut, FB2), 0xF8003344, "高半字写保留低半字")
    err = await fill(dut, FB2, 0x07E0, 0, 0, 1, 1)
    sb.check_int(err, ERR_NONE, "fill low error")
    sb.check(await host_read(dut, FB2), 0xF80007E0, "低半字写保留高半字")
    sb.check_int(int(dut.stat_aw_cnt.value), 2, "AW 事务数")
    sb.report()


@cocotb.test()
async def test_fill_scissor(dut):
    """scissor 只裁剪写入区域, 区域外保持原值。"""
    await fresh(dut)
    sb = Scoreboard("scissor")
    await set_fb(dut, 8, 4, 0, sx=2, sy=1, sw=4, sh=2, base=FB3)
    color = 0x01020304
    err = await fill(dut, FB3, color, 0, 0, 8, 4)
    sb.check_int(err, ERR_NONE, "fill error")
    for y in range(4):
        for x in range(8):
            in_roi = (2 <= x < 6) and (1 <= y < 3)
            exp = color if in_roi else 0
            got = await host_read(dut, FB3 + y * 32 + x * 4)
            sb.check(got, exp, f"({x},{y})")
    sb.report()


@cocotb.test()
async def test_fill_out_of_range(dut):
    """w 超出 FB_WIDTH 且未被 scissor 完全包含 -> OUT_OF_RANGE。"""
    await fresh(dut)
    sb = Scoreboard("range")
    await set_fb(dut, 8, 4, 0, base=FB0)
    err = await fill(dut, FB_BASE, 0xFFFFFFFF, 0, 0, 9, 1)
    sb.check_int(err, ERR_OUT_OF_RANGE, "error code")
    await clear_error(dut)
    sb.check_int(int(dut.status.value), 0, "clear 后 status")
    sb.report()


@cocotb.test()
async def test_set_reg_bad_offset(dut):
    """保留寄存器偏移 -> BAD_REG; 写任意值到 2D_ERROR 后恢复。"""
    await fresh(dut)
    sb = Scoreboard("bad_reg")
    err = await set_reg(dut, 0x38, 0)
    sb.check_int(err, ERR_BAD_REG, "error code")
    await clear_error(dut)
    sb.check_int(int(dut.cmd_ready.value), 1, "clear 后 cmd_ready")
    sb.report()


@cocotb.test()
async def test_set_reg_reserved_upper_bits(dut):
    """reg_off[31:16] 是保留位: 非零必须 BAD_REG, 不能按低 16 位写入。"""
    await fresh(dut)
    sb = Scoreboard("bad_reg_upper")
    err = await set_reg(dut, 0x0001_0000, 0x1)
    sb.check_int(err, ERR_BAD_REG, "error code")
    await clear_error(dut)
    sb.check_int(int(dut.cmd_ready.value), 1, "clear 后 cmd_ready")
    sb.report()


@cocotb.test()
async def test_fill_blend_src_over(dut):
    """BLEND_MODE=1: 先读目标, 再做 SRC_OVER; ARGB 8 位分量逐通道混合。"""
    await fresh(dut)
    sb = Scoreboard("fill_src_over")
    await set_fb(dut, 8, 4, 0, blend=1, base=FB0)
    await host_write(dut, FB0, 0xFF000000)          # 目标: 不透明黑
    err = await fill(dut, FB0, 0x80FF0000, 0, 0, 1, 1)  # 源: 128 alpha 红
    sb.check_int(err, ERR_NONE, "fill error")
    sb.check_int(await host_read(dut, FB0), 0xBF800000, "SRC_OVER 像素")

    # ADD: 饱和相加, 包含 alpha。
    await set_fb(dut, 8, 4, 0, blend=2, base=FB0)
    await host_write(dut, FB0, 0x40404040)
    err = await fill(dut, FB0, 0x80FF0000, 0, 0, 1, 1)
    sb.check_int(err, ERR_NONE, "ADD fill error")
    sb.check_int(await host_read(dut, FB0), 0xC0FF4040, "ADD 像素")
    sb.report()


@cocotb.test()
async def test_fill_dst_outside_fb_window(dut):
    """dst_addr 必须在 CP 给的 FB_BASE 窗口内, 否则 OUT_OF_RANGE。"""
    await fresh(dut)
    sb = Scoreboard("fb_window")
    await set_fb(dut, 8, 4, 0, base=FB4)
    err = await fill(dut, FB4 + 0x1000, 0xFFFFFFFF, 0, 0, 2, 2)
    sb.check_int(err, ERR_OUT_OF_RANGE, "dst 窗口外")
    await clear_error(dut)
    err = await fill(dut, FB4, 0xFFFFFFFF, 0, 0, 2, 2)
    sb.check_int(err, ERR_NONE, "窗口内")
    sb.report()


@cocotb.test()
async def test_rop_eight_entries_resident(dut):
    """8 个不同 32B 行可同时驻留; 压住 AW 观察 max_used=8, 再放行完成。"""
    await fresh(dut)
    sb = Scoreboard("rop8")
    await set_fb(dut, 8, 8, 0, base=FB4)
    dut.hold_aw.value = 1
    # FILL 参数: x|y 在 word4, w|h 在 word5; 这里 x=0,y=0,w=8,h=8。
    await send_cmd(dut, OP_FILL, [FB4, 0x55667788, (0 << 16) | 0, (8 << 16) | 8])
    for _ in range(2000):
        if int(dut.rop_max_used.value) == 8:
            break
        await FallingEdge(dut.clk)
    else:
        raise AssertionError(f"ROP 未驻留 8 行: max_used={int(dut.rop_max_used.value)}")
    sb.check_int(int(dut.rop_max_used.value), 8, "ROP 最大驻留")
    dut.hold_aw.value = 0
    dut.hold_b.value = 0
    err = await wait_done(dut, cycles=4000)
    sb.check_int(err, ERR_NONE, "fill error")
    aw_exp = 8 if int(dut.DATA_W.value) == 32 else 4
    sb.check_int(int(dut.stat_aw_cnt.value), aw_exp, "8 行各一次 AW")
    sb.report()



@cocotb.test()
async def test_blit_argb_same_format(dut):
    """BLIT ARGB->ARGB: 逐像素拷贝, 源行只读一次。"""
    await fresh(dut)
    sb = Scoreboard("blit_argb")
    await set_fb(dut, 2, 2, 0, base=FB5)
    vals = [0x11223344, 0x55667788, 0x99AABBCC, 0xDDEEFF00]
    for i, v in enumerate(vals):
        await host_write(dut, SRC_BASE + 4 * i, v)
    err = await blit(dut, SRC_BASE, FB5, 0, 0, 2, 2)
    sb.check_int(err, ERR_NONE, "blit error")
    for i, v in enumerate(vals):
        sb.check(await host_read(dut, FB5 + 4 * i), v, f"dst word{i}")
    sb.check_int(int(dut.stat_ar_cnt.value), 1, "源行 AR 数")
    sb.check_int(int(dut.stat_aw_cnt.value), 1, "目标行 AW 数")
    sb.report()


@cocotb.test()
async def test_blit_multiline_argb(dut):
    """BLIT 8×2 ARGB: 源/目标各跨 2 个 32B 行, 每行只读一次。"""
    await fresh(dut)
    sb = Scoreboard("blit_multiline")
    await set_fb(dut, 8, 2, 0, base=FB7)
    src = SRC_BASE + 0x800
    vals = [0x01010101 * (i + 1) for i in range(16)]
    for i, v in enumerate(vals):
        await host_write(dut, src + 4 * i, v)
    err = await blit(dut, src, FB7, 0, 0, 8, 2)
    sb.check_int(err, ERR_NONE, "blit error")
    for i, v in enumerate(vals):
        sb.check(await host_read(dut, FB7 + 4 * i), v, f"word{i}")
    sb.check_int(int(dut.stat_ar_cnt.value), 2, "源行 AR 数")
    aw_exp = 2 if int(dut.DATA_W.value) == 32 else 1
    sb.check_int(int(dut.stat_aw_cnt.value), aw_exp, "目标行 AW 数")
    sb.report()


@cocotb.test()
async def test_blit_argb_to_rgb565(dut):
    """BLIT ARGB->RGB565: 每像素量化后按半字写入。"""
    await fresh(dut)
    sb = Scoreboard("blit_argb_to_rgb565")
    await set_fb(dut, 2, 2, 1, base=FB5)
    src = SRC_BASE + 0x100
    vals = [0xFF0000FF, 0xFF00FF00, 0xFFFF0000, 0xFFFFFFFF]
    for i, v in enumerate(vals):
        await host_write(dut, src + 4 * i, v)
    err = await blit(dut, src, FB5, 0, 0, 2, 2)
    sb.check_int(err, ERR_NONE, "blit error")
    sb.check(await host_read(dut, FB5 + 0), 0x07E0001F, "row0")
    sb.check(await host_read(dut, FB5 + 4), 0xFFFFF800, "row1")
    sb.check_int(int(dut.stat_ar_cnt.value), 1, "源行 AR 数")
    sb.check_int(int(dut.stat_aw_cnt.value), 1, "目标行 AW 数")
    sb.report()


@cocotb.test()
async def test_blit_rgb565_to_argb(dut):
    """BLIT RGB565->ARGB: 5/6/5 扩展到 8/8/8, alpha=255。"""
    await fresh(dut)
    sb = Scoreboard("blit_rgb565_to_argb")
    await set_fb(dut, 2, 2, 0, base=FB6)
    src = SRC_BASE + 0x200
    await host_write(dut, src + 0, 0x07E0F800)
    await host_write(dut, src + 4, 0xFFFF001F)
    err = await blit(dut, src, FB6, 0, 0, 2, 2, flags=0x8)
    sb.check_int(err, ERR_NONE, "blit error")
    sb.check(await host_read(dut, FB6 + 0), 0xFFFF0000, "red")
    sb.check(await host_read(dut, FB6 + 4), 0xFF00FF00, "green")
    sb.check(await host_read(dut, FB6 + 8), 0xFF0000FF, "blue")
    sb.check(await host_read(dut, FB6 + 12), 0xFFFFFFFF, "white")
    sb.check_int(int(dut.stat_ar_cnt.value), 1, "源行 AR 数")
    sb.report()


@cocotb.test()
async def test_blit_flip_xy(dut):
    """BLIT FLIP_X|FLIP_Y: 在目标坐标镜像。"""
    await fresh(dut)
    sb = Scoreboard("blit_flip_xy")
    await set_fb(dut, 2, 2, 0, base=FB5)
    src = SRC_BASE + 0x300
    vals = [0x11111111, 0x22222222, 0x33333333, 0x44444444]
    for i, v in enumerate(vals):
        await host_write(dut, src + 4 * i, v)
    err = await blit(dut, src, FB5, 0, 0, 2, 2, flags=0x6)
    sb.check_int(err, ERR_NONE, "blit error")
    for i, v in enumerate([0x44444444, 0x33333333, 0x22222222, 0x11111111]):
        sb.check(await host_read(dut, FB5 + 4 * i), v, f"word{i}")
    sb.check_int(int(dut.stat_ar_cnt.value), 1, "源行 AR 数")
    sb.report()


@cocotb.test()
async def test_blit_flip_y_line_path(dut):
    """VFlip 走整行快路径：16x2 红/蓝行上下交换。"""
    sb = Scoreboard("blit_flip_y_line")
    await fresh(dut)
    await set_fb(dut, 16, 2, 0, base=FB7)
    src = SRC_BASE + 0x1000
    for i in range(16):
        await host_write(dut, src + 4 * i, 0xFFFF0000)
    for i in range(16):
        await host_write(dut, src + 64 + 4 * i, 0xFF0000FF)
    err = await blit(dut, src, FB7, 0, 0, 16, 2, flags=0x4)
    sb.check(err, 0, "err")
    for i in range(16):
        sb.check(await host_read(dut, FB7 + 4 * i), 0xFF0000FF, f"row0 word{i}")
    for i in range(16):
        sb.check(await host_read(dut, FB7 + 64 + 4 * i), 0xFFFF0000, f"row1 word{i}")
    sb.report()

@cocotb.test()
async def test_blit_colkey_line_path(dut):
    """BLIT 颜色键仍走 32B 行快路径: 透明像素用 strobe 保留目标。"""
    await fresh(dut)
    sb = Scoreboard("blit_colkey_line")
    await set_fb(dut, 8, 1, 0, base=FB6)
    src = SRC_BASE + 0x440
    vals = [0x10203040 + i for i in range(8)]
    for i, v in enumerate(vals):
        await host_write(dut, src + 4 * i, v)
        await host_write(dut, FB6 + 4 * i, 0xDEADBEEF)
    key = vals[3]
    err = await blit(dut, src, FB6, 0, 0, 8, 1, flags=0x1, colkey=key)
    sb.check_int(err, ERR_NONE, "blit error")
    for i, v in enumerate(vals):
        sb.check(await host_read(dut, FB6 + 4 * i),
                 0xDEADBEEF if i == 3 else v, f"word{i}")
    sb.check_int(int(dut.stat_ar_cnt.value), 1, "源行 AR 数")
    sb.check_int(int(dut.stat_aw_cnt.value), 1, "目标行 AW 数")
    sb.report()

@cocotb.test()
async def test_fill_pair_4kb_boundary(dut):
    """64-bit ROP 不得把跨 4KB 的两行合并成一个 AW。"""
    await fresh(dut)
    sb = Scoreboard("fill_pair_4kb")
    base = FB5 + 0xFE0
    await set_fb(dut, 16, 1, 0, base=base)
    err = await fill(dut, base, 0x11223344, 0, 0, 16, 1)
    sb.check_int(err, ERR_NONE, "fill error")
    for i in range(16):
        sb.check(await host_read(dut, base + 4 * i), 0x11223344, f"word{i}")
    sb.check_int(int(dut.stat_aw_cnt.value), 2, "4KB 边界不得 pair")
    sb.report()


@cocotb.test()
async def test_rop_b_response_overlap(dut):
    """B 未返回时允许下一笔 AW 发出; 释放 B 后 flush 才完成。"""
    await fresh(dut)
    sb = Scoreboard("rop_b_overlap")
    await set_fb(dut, 16, 2, 0, base=FB5)
    dut.hold_b.value = 1
    await send_cmd(dut, OP_FILL,
                   [FB5, 0x11223344, 0, (2 << 16) | 16])
    for _ in range(400):
        if int(dut.rop_outstanding.value) >= 2:
            break
        await FallingEdge(dut.clk)
    sb.check_int(int(dut.rop_outstanding.value), 2, "B 未回时应有 2 笔在飞")
    sb.check_int(int(dut.status.value) & 0x1, 1, "命令仍在 busy")
    for _ in range(24):  # hold through both WLAST handshakes
        await FallingEdge(dut.clk)
    assert int(dut.rop_outstanding.value) == 2
    dut.hold_b.value = 0
    err = await wait_done(dut, cycles=20000)
    sb.check_int(err, ERR_NONE, "err")
    sb.check_int(int(dut.rop_outstanding.value), 0, "完成后 outstanding=0")
    for i in range(32):
        sb.check(await host_read(dut, FB5 + 4 * i), 0x11223344, f"word{i}")
    sb.report()


@cocotb.test()
async def test_blit_colkey_all_hits_no_write(dut):
    """整行都被 COLKEY 命中时不应分配 Entry, 也不能发空 WSTRB 的 AW。"""
    await fresh(dut)
    sb = Scoreboard("blit_colkey_all")
    await set_fb(dut, 8, 1, 0, base=FB6)
    src = SRC_BASE + 0x480
    key = 0x55AA55AA
    for i in range(8):
        await host_write(dut, src + 4 * i, key)
        await host_write(dut, FB6 + 4 * i, 0xDEADBEEF)
    err = await blit(dut, src, FB6, 0, 0, 8, 1, flags=0x1, colkey=key)
    sb.check_int(err, ERR_NONE, "blit error")
    for i in range(8):
        sb.check(await host_read(dut, FB6 + 4 * i), 0xDEADBEEF, f"word{i}")
    sb.check_int(int(dut.stat_aw_cnt.value), 0, "全命中不应有 AW")
    sb.report()


@cocotb.test()
async def test_blit_colkey(dut):
    """BLIT 颜色键: 命中像素不写目标, 其余照常。"""
    await fresh(dut)
    sb = Scoreboard("blit_colkey")
    await set_fb(dut, 3, 1, 0, base=FB6)
    src = SRC_BASE + 0x400
    vals = [0x11223344, 0x55667788, 0x99AABBCC]
    for i, v in enumerate(vals):
        await host_write(dut, src + 4 * i, v)
        await host_write(dut, FB6 + 4 * i, 0xDEADBEEF)
    err = await blit(dut, src, FB6, 0, 0, 3, 1, flags=0x1, colkey=vals[1])
    sb.check_int(err, ERR_NONE, "blit error")
    sb.check(await host_read(dut, FB6 + 0), vals[0], "copied0")
    sb.check(await host_read(dut, FB6 + 4), 0xDEADBEEF, "colkey kept")
    sb.check(await host_read(dut, FB6 + 8), vals[2], "copied2")
    sb.check_int(int(dut.stat_aw_cnt.value), 1, "目标行 AW 数")
    sb.report()


@cocotb.test()
async def test_blit_src_stride(dut):
    """BLIT 非紧凑源 stride: 每行起点按 stride 而不是 w*bpp。"""
    await fresh(dut)
    sb = Scoreboard("blit_src_stride")
    await set_fb(dut, 2, 2, 0, base=FB5)
    src = SRC_BASE + 0x500
    vals = [0xA0A0A0A0, 0xB1B1B1B1, 0xC2C2C2C2, 0xD3D3D3D3]
    await host_write(dut, src + 0, vals[0])
    await host_write(dut, src + 4, vals[1])
    await host_write(dut, src + 16, vals[2])
    await host_write(dut, src + 20, vals[3])
    err = await blit(dut, src, FB5, 0, 0, 2, 2, src_stride=16)
    sb.check_int(err, ERR_NONE, "blit error")
    for i, v in enumerate(vals):
        sb.check(await host_read(dut, FB5 + 4 * i), v, f"word{i}")
    sb.check_int(int(dut.stat_ar_cnt.value), 1, "源行 AR 数")
    sb.report()


@cocotb.test()
async def test_blit_scissor(dut):
    """BLIT scissor: 只拷贝裁剪区, 区外保持原值。"""
    await fresh(dut)
    sb = Scoreboard("blit_scissor")
    await set_fb(dut, 3, 1, 0, base=FB6, sx=1, sy=0, sw=1, sh=1)
    src = SRC_BASE + 0x600
    vals = [0x01020304, 0x05060708, 0x090A0B0C]
    for i, v in enumerate(vals):
        await host_write(dut, src + 4 * i, v)
        await host_write(dut, FB6 + 4 * i, 0xCAFEBABE)
    err = await blit(dut, src, FB6, 0, 0, 3, 1)
    sb.check_int(err, ERR_NONE, "blit error")
    sb.check(await host_read(dut, FB6 + 0), 0xCAFEBABE, "outside left")
    sb.check(await host_read(dut, FB6 + 4), vals[1], "inside")
    sb.check(await host_read(dut, FB6 + 8), 0xCAFEBABE, "outside right")
    sb.report()


@cocotb.test()
async def test_blit_errors(dut):
    """BLIT 错误路径: 对齐/stride/窗口/MMIO/保留位/blend。"""
    await fresh(dut)
    sb = Scoreboard("blit_errors")
    await set_fb(dut, 4, 4, 0, base=FB5)
    src = SRC_BASE + 0x700
    await host_write(dut, src, 0x12345678)

    async def expect_error(name, value, want, **kw):
        await clear_error(dut)
        got = await blit(dut, **kw)
        sb.check_int(got, want, name)
        sb.check_int(int(dut.status.value) & 0x4, 0x4, f"{name} ERROR bit")

    await expect_error("src unaligned", 0, ERR_BAD_ALIGN,
                       src=src + 2, dst=FB5, x=0, y=0, w=1, h=1)
    await expect_error("stride unaligned", 0, ERR_BAD_ALIGN,
                       src=src, dst=FB5, x=0, y=0, w=2, h=1, src_stride=6)
    await expect_error("stride too small", 0, ERR_BAD_PARAM,
                       src=src, dst=FB5, x=0, y=0, w=4, h=1, src_stride=4)
    await expect_error("dst outside fb", 0, ERR_OUT_OF_RANGE,
                       src=src, dst=FB5 + 0x1000, x=0, y=0, w=1, h=1)
    await expect_error("src in mmio", 0, ERR_OUT_OF_RANGE,
                       src=0x800, dst=FB5, x=0, y=0, w=1, h=1)
    await expect_error("rect oob", 0, ERR_OUT_OF_RANGE,
                       src=src, dst=FB5, x=3, y=0, w=2, h=1)
    await expect_error("flags reserved", 0, ERR_BAD_PARAM,
                       src=src, dst=FB5, x=0, y=0, w=1, h=1, flags=0x10)
    await expect_error("stride reserved", 0, ERR_BAD_PARAM,
                       src=src, dst=FB5, x=0, y=0, w=1, h=1,
                       src_stride=0x1_0000)

    await clear_error(dut)
    await set_fb(dut, 4, 4, 1, base=FB5, blend=1)
    await host_write(dut, src, 0x80FF0000)          # 源: 128 alpha 红
    await host_write(dut, FB5, 0x0000001F)          # 目标: RGB565 蓝
    got = await blit(dut, src, FB5, 0, 0, 1, 1)
    sb.check_int(got, ERR_NONE, "blend blit error")
    sb.check_int(await host_read(dut, FB5), 0x0000800F,
                 "ARGB 源按 128 alpha 混到 RGB565 蓝")
    sb.report()

@cocotb.test()
async def test_flush_empty(dut):
    """空 ROP 的 FLUSH 应快速完成, 不产生 AXI 事务。"""
    await fresh(dut)
    sb = Scoreboard("flush")
    await send_cmd(dut, OP_FLUSH, [])
    err = await wait_done(dut)
    sb.check_int(err, ERR_NONE, "flush error")
    sb.check_int(int(dut.stat_aw_cnt.value), 0, "AW 事务数")
    sb.report()


@cocotb.test()
async def test_draw_constant_triangle(dut):
    """2D_DRAW: 常量色三角形, 覆盖/边界/top-left 与常量色插值。"""
    await fresh(dut)
    sb = Scoreboard("draw_constant")
    await set_fb(dut, 16, 16, 0, base=FB8)
    assert await fill(dut, FB8, 0xFF000000, 0, 0, 16, 16) == 0

    verts = [
        (0.0, 0.0, 1.0, 1.0, 1.0, 1.0),
        (8.0, 0.0, 1.0, 1.0, 1.0, 1.0),
        (0.0, 8.0, 1.0, 1.0, 1.0, 1.0),
    ]
    await write_vertices(dut, VTX_BASE, verts)
    err = await draw(dut, VTX_BASE, 3)
    sb.check_int(err, ERR_NONE, "draw error")
    pix = lambda x, y: FB8 + y * 16 * 4 + x * 4
    sb.check_int(await host_read(dut, pix(1, 1)), 0xFFFFFFFF,
                 "inside pixel (1,1)")
    sb.check_int(await host_read(dut, pix(7, 6)), 0xFF000000,
                 "outside pixel (7,6)")
    sb.check_int(await host_read(dut, pix(15, 15)), 0xFF000000,
                 "outside pixel (15,15)")
    sb.report()


@cocotb.test()
async def test_draw_errors(dut):
    """2D_DRAW 参数校验: prim/count/fmt/align/MMIO/flags/word6/word7。"""
    await fresh(dut)
    sb = Scoreboard("draw_errors")
    await set_fb(dut, 16, 16, 0, base=FB8)
    await write_vertices(dut, VTX_BASE, [
        (0.0, 0.0, 1.0, 1.0, 1.0, 1.0),
        (8.0, 0.0, 1.0, 1.0, 1.0, 1.0),
        (0.0, 8.0, 1.0, 1.0, 1.0, 1.0),
    ])
    sb.check_int(await draw(dut, VTX_BASE, 4), ERR_BAD_PRIM, "count not multiple of 3")
    await clear_error(dut)
    sb.check_int(await draw(dut, VTX_BASE, 3, prim=1), ERR_BAD_PRIM, "prim != 0")
    await clear_error(dut)
    sb.check_int(await draw(dut, VTX_BASE, 3, fmt=1), ERR_BAD_FORMAT, "fmt != 0")
    await clear_error(dut)
    sb.check_int(await draw(dut, VTX_BASE + 2, 3), ERR_BAD_ALIGN, "vtx align")
    await clear_error(dut)
    sb.check_int(await draw(dut, 0x800, 3), ERR_OUT_OF_RANGE, "vtx in MMIO")
    await clear_error(dut)
    sb.check_int(await draw(dut, VTX_BASE, 3, flags=2), ERR_BAD_PARAM, "flags reserved")
    sb.report()


@cocotb.test()
async def test_draw_highlight_quad(dut):
    """高光四边形: 6 顶点、常量色、SRC_OVER、目标读。"""
    await fresh(dut)
    sb = Scoreboard("draw_highlight_quad")
    await set_fb(dut, 32, 16, 0, base=FB8, blend=1)
    assert await fill(dut, FB8, 0xFF000000, 0, 0, 32, 16) == 0

    # 几何: W=10,H=5,shear=0.5,原点(3,3) —— 覆盖一座斜平行四边形
    w, h, shear, cx, cy = 10.0, 5.0, 0.5, 3.0, 3.0
    col = (1.0, 1.0, 1.0, 200.0 / 255.0)
    pts = [(0.0, 0.0), (w, 0.0), (0.0, h),
           (w, 0.0), (w, h), (0.0, h)]
    verts = [(cx + x + shear * y, cy + y, *col) for (x, y) in pts]
    await write_vertices(dut, VTX_BASE, verts)
    err = await draw(dut, VTX_BASE, 6)
    sb.check_int(err, ERR_NONE, "draw error")
    pix = lambda x, y: FB8 + y * 32 * 4 + x * 4
    sb.check_int(await host_read(dut, pix(8, 5)), 0xD4C8C8C8,
                 "highlight pixel (8,5)")
    sb.check_int(await host_read(dut, pix(0, 0)), 0xFF000000,
                 "outside pixel (0,0)")
    sb.check_int(await host_read(dut, pix(20, 10)), 0xFF000000,
                 "outside pixel (20,10)")
    sb.report()


@cocotb.test()
async def test_blit_overlap_rejected(dut):
    """BLIT 源/目标重叠: 包围盒相交直接 BAD_PARAM, 不写半截数据。"""
    await fresh(dut)
    sb = Scoreboard("blit_overlap")
    await set_fb(dut, 8, 8, 0, base=FB8)
    for i in range(4):
        await host_write(dut, FB8 + 4 * i, 0x11111111 * (i + 1))
    err = await blit(dut, FB8, FB8 + 4, 0, 0, 4, 1)
    sb.check_int(err, ERR_BAD_PARAM, "overlap rejected")
    sb.report()


@cocotb.test()
async def test_draw_gradient_triangle(dut):
    """2D_DRAW 顶点颜色插值: RGB 三顶点, 中心附近逐通道精确对拍。"""
    await fresh(dut)
    sb = Scoreboard("draw_gradient")
    await set_fb(dut, 16, 16, 0, base=FB8)
    verts = [
        (0.0, 0.0, 1.0, 0.0, 0.0, 1.0),
        (8.0, 0.0, 0.0, 1.0, 0.0, 1.0),
        (0.0, 8.0, 0.0, 0.0, 1.0, 1.0),
    ]
    await write_vertices(dut, VTX_BASE, verts)
    sb.check_int(await draw(dut, VTX_BASE, 3), ERR_NONE, "draw error")
    got = await host_read(dut, FB8 + (1 * 16 + 1) * 4)
    sb.check_int(got, 0xFF9F3030, "gradient (1,1)")
    sb.report()


@cocotb.test()
async def test_reserved_opcodes(dut):
    """0x15..0x17 保留 opcode: 收完 payload 后统一 BAD_PARAM。"""
    await fresh(dut)
    sb = Scoreboard("reserved_opcodes")
    await set_fb(dut, 8, 8, 0, base=FB8)
    for op in (0x15, 0x16, 0x17):
        await send_cmd(dut, op, [0, 0])
        sb.check_int(await wait_done(dut), ERR_BAD_PARAM, f"opcode 0x{op:02x}")
        await clear_error(dut)
    sb.report()


@cocotb.test()
async def test_axi_bus_errors(dut):
    """AXI 读/写响应错误映射到 BUS_ERROR, 且不写半截数据。"""
    await fresh(dut)
    sb = Scoreboard("axi_bus_errors")
    await set_fb(dut, 8, 8, 0, base=FB8)
    for i in range(4):
        await host_write(dut, SRC_BASE + 4 * i, 0x11111111 * (i + 1))

    dut.inject_r_err.value = 1
    sb.check_int(await blit(dut, SRC_BASE, FB8, 0, 0, 2, 2), ERR_BUS_ERROR,
                 "read bus error")
    dut.inject_r_err.value = 0
    await clear_error(dut)

    dut.inject_b_err.value = 1
    await RisingEdge(dut.clk)
    sb.check_int(await fill(dut, FB8, 0x12345678, 0, 0, 1, 1), ERR_BUS_ERROR,
                 "write bus error")
    dut.inject_b_err.value = 0
    sb.report()


@cocotb.test()
async def test_fill_random_scissor(dut):
    """随机 FILL + scissor 与逐像素模型对拍。"""
    await fresh(dut)
    sb = Scoreboard("fill_random_scissor")
    rng = random.Random(0x2D2D)
    for case in range(8):
        for i in range(64):
            await host_write(dut, FB8 + 4 * i, 0)
        x = rng.randrange(8)
        y = rng.randrange(8)
        w = rng.randrange(1, 9 - x)
        h = rng.randrange(1, 9 - y)
        sx = rng.randrange(8)
        sy = rng.randrange(8)
        sw = rng.randrange(1, 9 - sx)
        sh = rng.randrange(1, 9 - sy)
        color = rng.getrandbits(32)
        await set_fb(dut, 8, 8, 0, sx=sx, sy=sy, sw=sw, sh=sh, base=FB8)
        dst = FB8 + y * 8 * 4 + x * 4
        sb.check_int(await fill(dut, dst, color, x, y, w, h), ERR_NONE,
                     f"case {case} fill error")
        for py in range(8):
            for px in range(8):
                inside = (x <= px < x + w and y <= py < y + h and
                          sx <= px < sx + sw and sy <= py < sy + sh)
                exp = color if inside else 0
                got = await host_read(dut, FB8 + (py * 8 + px) * 4)
                sb.check_int(got, exp, f"case {case} pixel ({px},{py})")
    sb.report()


@cocotb.test()
async def test_draw_shared_edge_top_left(dut):
    """共享对角线: top-left 规则保证每个像素只着色一次。"""
    await fresh(dut)
    sb = Scoreboard("draw_shared_edge")
    await set_fb(dut, 8, 8, 0, base=FB8, blend=1)
    assert await fill(dut, FB8, 0xFF000000, 0, 0, 8, 8) == 0
    col = (1.0, 1.0, 1.0, 128.0 / 255.0)
    verts = [
        (0.0, 0.0, *col), (8.0, 0.0, *col), (0.0, 8.0, *col),
        (0.0, 8.0, *col), (8.0, 8.0, *col), (8.0, 0.0, *col),
    ]
    await write_vertices(dut, VTX_BASE, verts)
    sb.check_int(await draw(dut, VTX_BASE, 6), ERR_NONE, "draw error")
    # 两个三角形拼成 8x8 方块; 共享边像素只允许混合一次。
    for py in range(8):
        for px in range(8):
            got = await host_read(dut, FB8 + (py * 8 + px) * 4)
            sb.check_int(got, 0xBF808080, f"pixel ({px},{py})")

    # Two layers within one DRAW. The second layer must see the first
    # through ROP forwarding or completed writes, even after eviction.
    assert await set_reg(dut, REG_BLEND_MODE, 0) == 0
    assert await fill(dut, FB8, 0xFF000000, 0, 0, 8, 8) == 0
    assert await set_reg(dut, REG_BLEND_MODE, 1) == 0
    await write_vertices(dut, VTX_BASE, verts * 2)
    assert await draw(dut, VTX_BASE, 12) == 0
    for i in range(64):
        sb.check_int(await host_read(dut, FB8 + i * 4), 0x9FC0C0C0, f"second layer {i}")
    sb.report()


@cocotb.test()
async def test_perf_2d(dut):
    """记录 32x32 FILL/BLIT 与 16x16 DRAW 的周期数(P5 基线)。"""
    await fresh(dut)
    sb = Scoreboard("perf_2d")

    def measure(name, cycles, reads, writes, limit64):
        r, w = int(dut.stat_read_bytes.value), int(dut.stat_write_bytes.value)
        stalls = int(dut.stat_rop_stalls.value)
        dut._log.info("PERF %s: %d cycles, R=%d B W=%d B, ROP stalled %d cycles, %.3f px/cycle",
                      name, cycles, r, w, stalls, w / (4 * cycles))
        assert (r, w) == (reads, writes), name
        if int(dut.DATA_W.value) == 64:
            assert cycles <= limit64, name

    await set_fb(dut, 32, 32, 0, base=FB8)
    t0 = get_sim_time("ns")
    sb.check_int(await fill(dut, FB8, 0x11223344, 0, 0, 32, 32), ERR_NONE,
                 "fill error")
    t1 = get_sim_time("ns")
    fill_cycles = (t1 - t0) // 10
    measure("fill 32x32", fill_cycles, 0, 32 * 32 * 4, 620)
    sb.check(fill_cycles <= 2000, True, f"fill cycles {fill_cycles} <= 2000")

    await set_fb(dut, 64, 48, 0, base=FB8)
    t0 = get_sim_time("ns")
    sb.check_int(await fill(dut, FB8 + 0xC00, 0xFF101820, 0, 12, 64, 36),
                 ERR_NONE, "fill 64x36 error")
    t1 = get_sim_time("ns")
    fill64_cycles = (t1 - t0) // 10
    measure("fill 64x36", fill64_cycles, 0, 64 * 36 * 4, 1350)
    sb.check(fill64_cycles <= 4000, True, f"fill64 cycles {fill64_cycles} <= 4000")

    for i in range(1024):
        await host_write(dut, SRC_BASE + 4 * i, 0x55667788)
    t0 = get_sim_time("ns")
    sb.check_int(await blit(dut, SRC_BASE, FB8, 0, 0, 32, 32), ERR_NONE,
                 "blit error")
    t1 = get_sim_time("ns")
    blit_cycles = (t1 - t0) // 10
    measure("blit 32x32", blit_cycles, 4096, 4096, 860)
    sb.check(blit_cycles <= 2500, True, f"blit cycles {blit_cycles} <= 2500")

    verts = [(0.0, 0.0, 1.0, 1.0, 1.0, 1.0),
             (16.0, 0.0, 1.0, 1.0, 1.0, 1.0),
             (0.0, 16.0, 1.0, 1.0, 1.0, 1.0)]
    await write_vertices(dut, VTX_BASE, verts)
    t0 = get_sim_time("ns")
    sb.check_int(await draw(dut, VTX_BASE, 3), ERR_NONE, "draw error")
    t1 = get_sim_time("ns")
    draw_cycles = (t1 - t0) // 10
    measure("draw 16x16", draw_cycles, 3 * 32, 136 * 4, 370)
    sb.check(draw_cycles <= 900, True, f"draw cycles {draw_cycles} <= 900")
    sb.report()


def pack565(r: int, g: int, b: int) -> int:
    return (((r * 31 + 127) // 255) << 11) | (((g * 63 + 127) // 255) << 5) | ((b * 31 + 127) // 255)


@cocotb.test()
async def test_blit_argb_to_565_line_path(dut):
    """ARGB8888 -> RGB565 走整行转换快路径, 每行两段 16B 目标."""
    await fresh(dut)
    sb = Scoreboard("blit_argb_to_565_line")
    await set_fb(dut, 16, 2, 1, base=FB6)
    src = SRC_BASE + 0x2000
    vals = {}
    for y in range(2):
        for x in range(16):
            r, g, b = (x * 16) & 0xFF, (y * 64) & 0xFF, (x * 8 + y) & 0xFF
            v = 0xFF000000 | (r << 16) | (g << 8) | b
            vals[(x, y)] = pack565(r, g, b)
            await host_write(dut, src + 4 * (y * 16 + x), v)
    sb.check_int(await blit(dut, src, FB6, 0, 0, 16, 2), ERR_NONE, "blit error")
    for y in range(2):
        for x in range(16):
            word = await host_read(dut, FB6 + y * 32 + (x // 2) * 4)
            got = (word >> (16 * (x % 2))) & 0xFFFF
            sb.check_int(got, vals[(x, y)], f"px ({x},{y})")
    sb.report()


def unpack565(v: int) -> int:
    r5 = (v >> 11) & 0x1F
    g6 = (v >> 5) & 0x3F
    b5 = v & 0x1F
    r8 = (r5 * 255 + 15) // 31
    g8 = (g6 * 255 + 31) // 63
    b8 = (b5 * 255 + 15) // 31
    return 0xFF000000 | (r8 << 16) | (g8 << 8) | b8


@cocotb.test()
async def test_blit_565_to_argb_line_path(dut):
    """RGB565 -> ARGB8888 整行转换: 每行两个 16B 源 chunk."""
    await fresh(dut)
    sb = Scoreboard("blit_565_to_argb_line")
    await set_fb(dut, 16, 2, 0, base=FB6)
    src = SRC_BASE + 0x2800
    vals = {}
    for y in range(2):
        for x in range(16):
            r, g, b = (x * 12) & 0xFF, (y * 80 + x) & 0xFF, (x * 5 + 17) & 0xFF
            v = pack565(r, g, b)
            vals[(x, y)] = v
    for y in range(2):
        for w in range(8):
            lo = vals[(2 * w, y)]
            hi = vals[(2 * w + 1, y)]
            await host_write(dut, src + y * 32 + w * 4, lo | (hi << 16))
    sb.check_int(await blit(dut, src, FB6, 0, 0, 16, 2, flags=0x8),
                 ERR_NONE, "blit error")
    for y in range(2):
        for x in range(16):
            got = await host_read(dut, FB6 + 4 * (y * 16 + x))
            sb.check_int(got, unpack565(vals[(x, y)]), f"px ({x},{y})")
    sb.report()


@cocotb.test()
async def test_blit_line_multichunk(dut):
    """16x2 ARGB: 每行两段 32B, 跨段/跨行预取必须正确。"""
    await fresh(dut)
    sb = Scoreboard("blit_line_multichunk")
    await set_fb(dut, 16, 2, 0, base=FB6)
    src = SRC_BASE + 0x800
    vals = {}
    for y in range(2):
        for x in range(16):
            v = 0x22000000 | (y << 8) | x
            vals[(x, y)] = v
            await host_write(dut, src + 4 * (y * 16 + x), v)
    sb.check_int(await blit(dut, src, FB6, 0, 0, 16, 2), ERR_NONE, "blit error")
    for y in range(2):
        for x in range(16):
            got = await host_read(dut, FB6 + 4 * (y * 16 + x))
            sb.check_int(got, vals[(x, y)], f"px ({x},{y})")
    aw_exp = 4 if int(dut.DATA_W.value) == 32 else 2
    sb.check_int(int(dut.stat_aw_cnt.value), aw_exp, "两行各一次 64B/32B AW")
    sb.report()


@cocotb.test()
async def test_blit_flip_x_multichunk(dut):
    """16x2 ARGB HFlip: 两段/两行都必须整行反转。"""
    await fresh(dut)
    sb = Scoreboard("blit_flip_x_multichunk")
    await set_fb(dut, 16, 2, 0, base=FB7)
    src = SRC_BASE + 0x1800
    vals = {}
    for y in range(2):
        for x in range(16):
            v = 0x33000000 | (y << 8) | x
            vals[(x, y)] = v
            await host_write(dut, src + 4 * (y * 16 + x), v)
    sb.check_int(await blit(dut, src, FB7, 0, 0, 16, 2, flags=0x2),
                 ERR_NONE, "blit error")
    for y in range(2):
        for x in range(16):
            got = await host_read(dut, FB7 + 4 * (y * 16 + x))
            sb.check_int(got, vals[(15 - x, y)], f"px ({x},{y})")
    sb.report()


@cocotb.test()
async def test_blit_flip_x_multiline(dut):
    """8x8 FLIP_X 跨行: 每行独立镜像。"""
    await fresh(dut)
    sb = Scoreboard("blit_flip_x_multi")
    await set_fb(dut, 8, 8, 0, base=FB8)
    src = SRC_BASE + 0x800
    vals = {}
    for y in range(8):
        for x in range(8):
            v = 0x01000000 | (y << 8) | x
            vals[(x, y)] = v
            await host_write(dut, src + 4 * (y * 8 + x), v)
    sb.check_int(await blit(dut, src, FB8, 0, 0, 8, 8, flags=0x2),
                 ERR_NONE, "blit error")
    for y in range(8):
        for x in range(8):
            got = await host_read(dut, FB8 + 4 * (y * 8 + x))
            sb.check_int(got, vals[(7 - x, y)], f"({x},{y})")
    sb.report()


@cocotb.test()
async def test_blit_flip_x_unaligned_dst(dut):
    """8x8 FLIP_X, 目标行起点非 32B 对齐: 每行跨两个 ROP 行。"""
    await fresh(dut)
    sb = Scoreboard("blit_flip_x_unaligned")
    await set_fb(dut, 16, 16, 0, base=FB8)
    src = SRC_BASE + 0xA00
    vals = {}
    for y in range(8):
        for x in range(8):
            v = 0x02000000 | (y << 8) | x
            vals[(x, y)] = v
            await host_write(dut, src + 4 * (y * 8 + x), v)
    dst = FB8 + 8
    sb.check_int(await blit(dut, src, dst, 2, 0, 8, 8, flags=0x2),
                 ERR_NONE, "blit error")
    for y in range(8):
        for x in range(8):
            got = await host_read(dut, dst + 4 * (y * 16 + x))
            sb.check_int(got, vals[(7 - x, y)], f"({x},{y})")
    sb.report()


@cocotb.test()
async def test_fill_unaligned_partial_lines(dut):
    """任意 x/y/w/h 的 FILL: 非 32B 对齐行首、跨 32B 行、窄矩形。"""
    await fresh(dut)
    sb = Scoreboard("fill_unaligned")
    base = FB_BASE + 0xB000
    await set_fb(dut, 16, 8, 0, base=base)
    sentinel = 0xDEADBEEF
    for i in range(16 * 8):
        await host_write(dut, base + 4 * i, sentinel)
    color = 0x11223344
    # 行首偏移 24B、6 像素(24B), 覆盖同一行的 24..31 与下一 32B 行的 0..15
    err = await fill(dut, base + 2 * 16 * 4 + 6 * 4, color, 6, 2, 6, 2)
    sb.check_int(err, ERR_NONE, "fill error")
    for y in range(8):
        for x in range(16):
            got = await host_read(dut, base + 4 * (y * 16 + x))
            want = color if (2 <= y < 4 and 6 <= x < 12) else sentinel
            sb.check_int(got, want, f"({x},{y})")
    sb.report()


@cocotb.test()
async def test_fill_single_pixel_unaligned(dut):
    """单像素 FILL: 行首非 32B 对齐、只写一个 4B word。"""
    await fresh(dut)
    sb = Scoreboard("fill_single")
    base = FB_BASE + 0xC000
    await set_fb(dut, 16, 8, 0, base=base)
    sentinel = 0xCAFEBABE
    for i in range(16 * 8):
        await host_write(dut, base + 4 * i, sentinel)
    color = 0x55667788
    err = await fill(dut, base + 3 * 16 * 4 + 5 * 4, color, 5, 3, 1, 1)
    sb.check_int(err, ERR_NONE, "fill error")
    for y in range(8):
        for x in range(16):
            got = await host_read(dut, base + 4 * (y * 16 + x))
            want = color if (x == 5 and y == 3) else sentinel
            sb.check_int(got, want, f"({x},{y})")
    sb.report()


def reference_argb(verts, x, y):
    """GFX §5.2–5.4. Evaluate at the sample point without incremental steps."""
    def edge(a, b, p):
        return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])

    # Coordinates and colors in these fixtures are exactly representable.
    v = [(int(x * 65536), int(y * 65536), *rgba) for x, y, *rgba in verts]
    area = edge(*v)
    if area == 0:
        return 0xFF000000
    if area < 0:
        v[1], v[2] = v[2], v[1]
        area = -area
    weights = []
    for a, b in zip((v[1], v[2], v[0]), (v[2], v[0], v[1])):
        e = edge(a, b, (x * 65536 + 32768, y * 65536 + 32768))
        top_left = b[1] > a[1] or (b[1] == a[1] and b[0] < a[0])
        if e < 0 or (e == 0 and not top_left):
            return 0xFF000000
        weights.append(e)
    argb = 0
    for k in (5, 2, 3, 4):
        n = sum(w * int(vertex[k] * 65536) for w, vertex in zip(weights, v))
        # As in the C++ model, round the normalized color to FP32 first.
        value = struct.unpack("<f", struct.pack("<f", n / (area * 65536)))[0]
        argb = (argb << 8) | int(255 * value + 0.5)
    return argb


def cpp_frame(verts, size):
    """Replay the same commands in the C++ model for make diff-2d."""
    sim = Path(os.environ["GFX2D_SIM"])
    with TemporaryDirectory() as tmp:
        script = Path(tmp) / "draw.txt"
        dump = Path(tmp) / "frame.txt"
        words = " ".join(f"0x{f32_bits(v):08x}" for vertex in verts for v in vertex)
        script.write_text(
            f"setreg 0x00 {size}\nsetreg 0x04 {size}\nsetreg 0x0c 0\n"
            f"fill 0x{FB_BASE:x} 0xff000000 0 0 {size} {size}\n"
            f"mem 0x80002000 {words}\ndraw 0x80002000 3 0\n"
        )
        result = subprocess.run(
            [sim, sim.with_name("clear.bin"), "--cp-script", script, "--quiet",
             "--no-check", "--dump", f"0x{FB_BASE:x},{size*size},{dump}"],
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        frame = [int(line.split()[1], 16) for line in dump.read_text().splitlines()]
        assert len(frame) == size * size
        return frame


async def check_triangle(dut, verts, size=16):
    cpp = cpp_frame(verts, size) if "GFX2D_SIM" in os.environ else None
    assert await fill(dut, FB8, 0xFF000000, 0, 0, size, size) == 0
    await write_vertices(dut, VTX_BASE, verts)
    assert await draw(dut, VTX_BASE, 3) == 0
    for y in range(size):
        for x in range(size):
            got = await host_read(dut, FB8 + (size * y + x) * 4)
            want = reference_argb(verts, x, y)
            assert got == want, f"{verts} ({x},{y}) got {got:08x}, want {want:08x}"
            if cpp is not None:
                ref = cpp[size * y + x]
                assert got == ref, f"{verts} ({x},{y}) RTL {got:08x}, C++ {ref:08x}"


@cocotb.test()
async def test_draw_large_constant(dut):
    await fresh(dut)
    await set_fb(dut, 16, 16, 0, base=FB8)
    for n in (8, 200, 256, 257, 512):
        await check_triangle(dut, [(0, 0, 1, 1, 1, 1), (n, 0, 1, 1, 1, 1),
                                   (0, n, 1, 1, 1, 1)])


@cocotb.test()
async def test_draw_permutations(dut):
    await fresh(dut)
    await set_fb(dut, 16, 16, 0, base=FB8)
    for verts in permutations([(0, 0, 1, 0, 0, 1), (8, 0, 0, 1, 0, 1), (0, 8, 0, 0, 1, 1)]):
        await check_triangle(dut, verts)


@cocotb.test()
async def test_draw_subpixel_gradient(dut):
    await fresh(dut)
    await set_fb(dut, 16, 16, 0, base=FB8)
    colors = [(0.5, 1, 0.25, 1), (1, 0, 0, 0.5), (0, 0.25, 1, 0)]
    for coords in [
        [(0, 0), (4, 4), (8, 8)],
        [(1.25, 1.25), (1.875, 1.5), (1.5, 1.875)],
        [(-2.25, 1.5), (4.5, 15.25), (17, -1)],
        [(-512, -256), (1024, 1), (-1, 768)],
        [(-30000, -30000), (30000, -30000), (0, 30000)],
    ]:
        await check_triangle(dut, [(*p, *c) for p, c in zip(coords, colors)])


@cocotb.test()
async def test_draw_rgb565(dut):
    await fresh(dut)
    await set_fb(dut, 8, 8, 1, base=FB8)
    assert await fill(dut, FB8, 0x1234, 0, 0, 8, 8) == 0
    verts = [(0, 0, 1, 0, 0, 1), (8, 0, 1, 0, 0, 1), (0, 8, 1, 0, 0, 1)]
    await write_vertices(dut, VTX_BASE, verts)
    assert await draw(dut, VTX_BASE, 3) == 0
    for y in range(8):
        for x in range(8):
            word = await host_read(dut, FB8 + 16 * y + 4 * (x // 2))
            assert (word >> (16 * (x % 2))) & 0xFFFF == (0xF800 if x + y < 8 else 0x1234)


@cocotb.test()
async def test_address_wrap(dut):
    """Reject wrapped byte ranges before issuing any AXI requests."""
    await fresh(dut)
    await set_fb(dut, 8, 8, 0, base=FB8)
    assert await draw(dut, 0xFFFFFFC0, 3) == ERR_OUT_OF_RANGE
    await clear_error(dut)
    assert await draw(dut, VTX_BASE, 0xFFFFFFFF) == ERR_OUT_OF_RANGE
    await clear_error(dut)
    assert await blit(dut, 0xFFFFFFE0, FB8, 0, 0, 8, 2) == ERR_OUT_OF_RANGE
    await clear_error(dut)
    base = 0xFFFFFFE0
    await set_fb(dut, 8, 2, 0, base=base)
    assert await fill(dut, base, 0, 0, 0, 8, 2) == ERR_OUT_OF_RANGE
    await clear_error(dut)
    assert await blit(dut, SRC_BASE, base, 0, 0, 8, 2) == ERR_OUT_OF_RANGE
    await clear_error(dut)
    assert int(dut.stat_aw_cnt.value) == int(dut.stat_ar_cnt.value) == 0
    assert await fill(dut, base, 0x12345678, 0, 0, 8, 1) == 0
    assert await host_read(dut, 0xFFFFFFFC) == 0x12345678


@cocotb.test()
async def test_blit_stalled_prefetch(dut):
    """Hold the converted chunk and next response through long AW stalls."""
    await fresh(dut)
    await set_fb(dut, 16, 8, 0, base=FB8)
    for i in range(128):
        await host_write(dut, SRC_BASE + 4 * i, 0xAB000000 + i)
    dut.hold_aw.value = 1
    await send_cmd(dut, OP_BLIT, [SRC_BASE, FB8, 64, 0, (8 << 16) | 16, 6, 0])
    for _ in range(180):
        await FallingEdge(dut.clk)
    assert int(dut.stat_rop_stalls.value) > 0
    assert int(dut.stat_aw_cnt.value) == 0
    dut.hold_aw.value = 0
    assert await wait_done(dut) == 0
    assert int(dut.stat_ar_cnt.value) == 16
    for i in range(128):
        assert await host_read(dut, FB8 + 4 * i) == 0xAB000000 + 127 - i


@cocotb.test()
async def test_blit_blend_source_bypass(dut):
    """Source cache hits must not be interpreted as target-read responses."""
    await fresh(dut)
    await set_fb(dut, 8, 1, 0, base=FB8, blend=2)
    for i in range(8):
        await host_write(dut, SRC_BASE + 4 * i, 0x00100000 + i)
        await host_write(dut, FB8 + 4 * i, 0xFF000040 + i)
    assert await blit(dut, SRC_BASE, FB8, 0, 0, 8, 1) == 0
    for i in range(8):
        assert await host_read(dut, FB8 + 4 * i) == 0xFF100040 + 2 * i


@cocotb.test()
async def test_draw_clip_stalled(dut):
    """Stall the pipeline mid-gradient, with scissor and non-tight stride."""
    await fresh(dut)
    await set_fb(dut, 16, 16, 0, base=FB8, stride=80, sx=1, sy=1, sw=14, sh=12)
    for i in range(320):
        await host_write(dut, FB8 + 4 * i, 0xFF000000)
    verts = [(0, 0, 1, 0, 0, 1), (0, 32, 0, 1, 0, 1), (32, 0, 0, 0, 1, 1)]
    await write_vertices(dut, VTX_BASE, verts)
    dut.hold_aw.value = 1
    await send_cmd(dut, OP_DRAW, [VTX_BASE, 3, 0, 1, 0, 0])
    for _ in range(200):
        await FallingEdge(dut.clk)
    assert int(dut.stat_rop_stalls.value) > 0
    dut.hold_aw.value = 0
    assert await wait_done(dut, 2000) == 0
    for y in range(16):
        for x in range(20):
            want = reference_argb(verts, x, y) if 1 <= x < 15 and 1 <= y < 13 else 0xFF000000
            assert await host_read(dut, FB8 + 80 * y + 4 * x) == want, (x, y)


@cocotb.test()
async def test_prefetch_error_recovery(dut):
    """Fail the second read and drain the accepted first write before retry."""
    await fresh(dut)
    await set_fb(dut, 16, 2, 0, base=FB8)
    await send_cmd(dut, OP_BLIT, [SRC_BASE, FB8, 64, 0, (2 << 16) | 16, 0, 0])
    for _ in range(100):
        await FallingEdge(dut.clk)
        if int(dut.stat_ar_cnt.value) == 2:
            break
    else:
        raise AssertionError("no prefetch issued")
    dut.inject_r_err.value = 1
    assert await wait_done(dut) == ERR_BUS_ERROR
    assert int(dut.rop_outstanding.value) == 0
    assert int(dut.stat_write_bytes.value) == 32
    dut.inject_r_err.value = 0
    await clear_error(dut)
    assert await fill(dut, FB8, 0x11223344, 0, 0, 16, 2) == 0
    assert await host_read(dut, FB8) == 0x11223344
