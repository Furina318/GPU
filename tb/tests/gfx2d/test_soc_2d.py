"""CP→2D→axi_arb→DDR 的真实 FILL smoke test。

与 test_gfx2d.py 的 DUT 直连不同, 本用例把真实 SoC 跑起来:
host 通过 CP 的 AXI4-Lite 配置 FB_BASE/IRQ, 通过 DDR 旁路写命令环,
敲门后由 CP 执行 SET_REG/FILL/FLUSH, gfx2d 作为第 4 个 AXI master 写帧缓冲,
最后从 DDR 旁路逐像素读回并检查 SEM/IRQ/2D_STATUS。
"""

from __future__ import annotations

import struct

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

from harness.lib.tb import Scoreboard
from tests.cp.cp_env import (
    CMD_2D_BLIT, CMD_2D_DRAW, CMD_2D_FILL, CMD_2D_FLUSH, CMD_2D_SET_REG,
    MMIO_2D_ERROR, MMIO_2D_STATUS, MMIO_CP_STATUS, MMIO_CP_ERROR,
    MMIO_CMD_TAIL, MMIO_DOORBELL, MMIO_FB_BASE, MMIO_IRQ_ENABLE,
    MMIO_IRQ_STATUS, MMIO_SEM_BASE,
    QUEUE_BASE, SEM_BASE, CPERR_NONE, make_cmd,
)

# CP 复位后的 FB_BASE 是 0x1000_0000; 故意换一个基址, 用来验证 CP→2D 侧带。
SOC_FB = 0x1000_2000
SOC_BLIT_SRC = 0x1000_4000
SOC_BLIT_DST = 0x1000_2400
SOC_DRAW_VTX = 0x1000_6000
COLOR = 0x11223344
IRQ_2D_DONE = 1 << 3
REG_FB_WIDTH, REG_FB_HEIGHT, REG_FB_FORMAT = 0x00, 0x04, 0x0C


async def fresh(dut):
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    dut.rst.value = 1
    for name in ("h_awvalid", "h_wvalid", "h_arvalid", "ram_we"):
        getattr(dut, name).value = 0
    for name in ("h_awaddr", "h_waddr", "h_araddr", "ram_addr", "ram_wdata"):
        if hasattr(dut, name):
            getattr(dut, name).value = 0
    dut.h_bready.value = 1
    dut.h_rready.value = 1
    dut.h_wstrb.value = 0xF
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst.value = 0
    await FallingEdge(dut.clk)


async def h_axil_write(dut, addr: int, data: int, timeout: int = 200):
    await FallingEdge(dut.clk)
    dut.h_awvalid.value = 1
    dut.h_awaddr.value = addr
    dut.h_wvalid.value = 1
    dut.h_wdata.value = data
    dut.h_wstrb.value = 0xF
    dut.h_bready.value = 1
    got = False
    for _ in range(timeout):
        if int(dut.h_awready.value) and int(dut.h_wready.value):
            got = True
            break
        await FallingEdge(dut.clk)
    assert got, f"AXI-Lite write 0x{addr:02x}: no AW/W ready"
    await RisingEdge(dut.clk)
    dut.h_awvalid.value = 0
    dut.h_wvalid.value = 0
    for _ in range(timeout):
        await FallingEdge(dut.clk)
        if int(dut.h_bvalid.value):
            await RisingEdge(dut.clk)
            dut.h_bready.value = 0
            return
    raise AssertionError(f"AXI-Lite write 0x{addr:02x}: no B response")


async def h_axil_read(dut, addr: int, timeout: int = 200) -> int:
    await FallingEdge(dut.clk)
    dut.h_arvalid.value = 1
    dut.h_araddr.value = addr
    dut.h_rready.value = 1
    got = False
    for _ in range(timeout):
        if int(dut.h_arready.value):
            got = True
            break
        await FallingEdge(dut.clk)
    assert got, f"AXI-Lite read 0x{addr:02x}: no AR ready"
    await RisingEdge(dut.clk)
    dut.h_arvalid.value = 0
    for _ in range(timeout):
        await FallingEdge(dut.clk)
        if int(dut.h_rvalid.value):
            v = int(dut.h_rdata.value)
            await RisingEdge(dut.clk)
            dut.h_rready.value = 0
            return v
    raise AssertionError(f"AXI-Lite read 0x{addr:02x}: no R response")


async def ram_write(dut, addr: int, data: int):
    await FallingEdge(dut.clk)
    dut.ram_we.value = 1
    dut.ram_addr.value = addr
    dut.ram_wdata.value = data
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.ram_we.value = 0


async def ram_read(dut, addr: int) -> int:
    await FallingEdge(dut.clk)
    dut.ram_addr.value = addr
    await Timer(1, "ns")
    return int(dut.ram_rdata.value)


async def wait_idle(dut, timeout: int = 8000) -> None:
    for _ in range(max(4, timeout // 8)):
        if (await h_axil_read(dut, MMIO_CP_STATUS)) & 1:
            return
        await FallingEdge(dut.clk)
    raise AssertionError("CP did not return to IDLE")


@cocotb.test()
async def test_cp_2d_fill_smoke(dut):
    """host → CP 命令环 → gfx2d → axi_arb → DDR; 检查像素/SEM/IRQ/状态。"""
    sb = Scoreboard("soc_2d_fill")
    await fresh(dut)

    words: list[int] = []
    words += make_cmd(CMD_2D_SET_REG, [REG_FB_WIDTH, 8])
    words += make_cmd(CMD_2D_SET_REG, [REG_FB_HEIGHT, 4])
    words += make_cmd(CMD_2D_SET_REG, [REG_FB_FORMAT, 0])
    words += make_cmd(CMD_2D_FILL, [SOC_FB, COLOR, (0 << 16) | 0, (4 << 16) | 8],
                      signal_id=1)
    words += make_cmd(CMD_2D_FLUSH, [])
    for i, w in enumerate(words):
        await ram_write(dut, QUEUE_BASE + 4 * i, w)

    await h_axil_write(dut, MMIO_FB_BASE, SOC_FB)
    await h_axil_write(dut, MMIO_IRQ_ENABLE, IRQ_2D_DONE)
    await h_axil_write(dut, MMIO_CMD_TAIL, QUEUE_BASE + 4 * len(words))
    await h_axil_write(dut, MMIO_DOORBELL, 1)
    await wait_idle(dut)

    sb.check_int(await h_axil_read(dut, MMIO_CP_ERROR), CPERR_NONE, "CP_ERROR")
    sb.check_int(await h_axil_read(dut, MMIO_2D_ERROR), 0, "2D_ERROR")
    st2 = await h_axil_read(dut, MMIO_2D_STATUS)
    sb.check_int((st2 >> 1) & 1, 1, "2D_STATUS.DONE")
    sb.check_int((await h_axil_read(dut, MMIO_IRQ_STATUS)) & IRQ_2D_DONE,
                 IRQ_2D_DONE, "IRQ_STATUS.IRQ_2D_DONE")
    sb.check_int(await ram_read(dut, SEM_BASE + 4), 1, "SEM[1]")
    sb.check_int(await h_axil_read(dut, MMIO_CMD_TAIL), QUEUE_BASE + 4 * len(words),
                 "CMD_TAIL")
    for i in range(8 * 4):
        sb.check(await ram_read(dut, SOC_FB + 4 * i), COLOR, f"px{i}")
    sb.report()


@cocotb.test()
async def test_cp_2d_blit_smoke(dut):
    """host → CP → gfx2d 读源 → axi_arb → DDR; 验证第 4 master 的读通路。"""
    sb = Scoreboard("soc_2d_blit")
    await fresh(dut)

    src_vals = [0x01020304, 0x11121314, 0x21222324, 0x31323334]
    for i, v in enumerate(src_vals):
        await ram_write(dut, SOC_BLIT_SRC + 4 * i, v)

    words: list[int] = []
    words += make_cmd(CMD_2D_SET_REG, [REG_FB_WIDTH, 2])
    words += make_cmd(CMD_2D_SET_REG, [REG_FB_HEIGHT, 2])
    words += make_cmd(CMD_2D_SET_REG, [REG_FB_FORMAT, 0])
    words += make_cmd(CMD_2D_BLIT,
                      [SOC_BLIT_SRC, SOC_BLIT_DST, 0, 0, (2 << 16) | 2, 0, 0],
                      signal_id=2)
    words += make_cmd(CMD_2D_FLUSH, [])
    for i, w in enumerate(words):
        await ram_write(dut, QUEUE_BASE + 4 * i, w)

    await h_axil_write(dut, MMIO_FB_BASE, SOC_BLIT_DST)
    await h_axil_write(dut, MMIO_IRQ_ENABLE, IRQ_2D_DONE)
    await h_axil_write(dut, MMIO_CMD_TAIL, QUEUE_BASE + 4 * len(words))
    await h_axil_write(dut, MMIO_DOORBELL, 1)
    await wait_idle(dut)

    sb.check_int(await h_axil_read(dut, MMIO_CP_ERROR), CPERR_NONE, "CP_ERROR")
    sb.check_int(await h_axil_read(dut, MMIO_2D_ERROR), 0, "2D_ERROR")
    st2 = await h_axil_read(dut, MMIO_2D_STATUS)
    sb.check_int((st2 >> 1) & 1, 1, "2D_STATUS.DONE")
    sb.check_int((await h_axil_read(dut, MMIO_IRQ_STATUS)) & IRQ_2D_DONE,
                 IRQ_2D_DONE, "IRQ_STATUS.IRQ_2D_DONE")
    sb.check_int(await ram_read(dut, SEM_BASE + 8), 1, "SEM[2]")
    for i, v in enumerate(src_vals):
        sb.check(await ram_read(dut, SOC_BLIT_DST + 4 * i), v, f"px{i}")
    sb.report()


@cocotb.test()
async def test_cp_2d_draw_smoke(dut):
    """host → CP → 2D_DRAW 读顶点 → 光栅化 → DDR; 验证 DRAW 路径。"""
    sb = Scoreboard("soc_2d_draw")
    await fresh(dut)

    verts = [
        (0.0, 0.0, 1.0, 1.0, 1.0, 1.0),
        (8.0, 0.0, 1.0, 1.0, 1.0, 1.0),
        (0.0, 8.0, 1.0, 1.0, 1.0, 1.0),
    ]
    for i, v in enumerate(verts):
        for j, f in enumerate(v):
            await ram_write(dut, SOC_DRAW_VTX + (i * 6 + j) * 4,
                            struct.unpack("<I", struct.pack("<f", f))[0])

    words: list[int] = []
    words += make_cmd(CMD_2D_SET_REG, [REG_FB_WIDTH, 16])
    words += make_cmd(CMD_2D_SET_REG, [REG_FB_HEIGHT, 16])
    words += make_cmd(CMD_2D_SET_REG, [REG_FB_FORMAT, 0])
    words += make_cmd(CMD_2D_DRAW,
                      [SOC_DRAW_VTX, 3, 0, 0, 0, 0], signal_id=3)
    words += make_cmd(CMD_2D_FLUSH, [])
    for i, w in enumerate(words):
        await ram_write(dut, QUEUE_BASE + 4 * i, w)

    await h_axil_write(dut, MMIO_FB_BASE, SOC_FB)
    await h_axil_write(dut, MMIO_IRQ_ENABLE, IRQ_2D_DONE)
    await h_axil_write(dut, MMIO_CMD_TAIL, QUEUE_BASE + 4 * len(words))
    await h_axil_write(dut, MMIO_DOORBELL, 1)
    await wait_idle(dut)

    sb.check_int(await h_axil_read(dut, MMIO_CP_ERROR), CPERR_NONE, "CP_ERROR")
    sb.check_int(await h_axil_read(dut, MMIO_2D_ERROR), 0, "2D_ERROR")
    st2 = await h_axil_read(dut, MMIO_2D_STATUS)
    sb.check_int((st2 >> 1) & 1, 1, "2D_STATUS.DONE")
    sb.check_int((await h_axil_read(dut, MMIO_IRQ_STATUS)) & IRQ_2D_DONE,
                 IRQ_2D_DONE, "IRQ_STATUS.IRQ_2D_DONE")
    sb.check_int(await ram_read(dut, SEM_BASE + 12), 1, "SEM[3]")
    # 16x16 ARGB: 像素 (1,1) 在三角形内, (15,15) 在外。
    sb.check_int(await ram_read(dut, SOC_FB + (1 * 16 + 1) * 4), 0xFFFFFFFF,
                 "inside pixel")
    sb.check_int(await ram_read(dut, SOC_FB + (15 * 16 + 15) * 4), 0,
                 "outside pixel")
    sb.report()
