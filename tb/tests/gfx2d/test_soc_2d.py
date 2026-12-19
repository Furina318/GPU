"""真实 SoC 上的 CP、2D、SM 和 DDR 集成测试。

与 test_gfx2d.py 的 DUT 直连不同, 本用例把真实 SoC 跑起来:
host 通过 CP 的 AXI4-Lite 配置 FB_BASE/IRQ, 通过 DDR 旁路写命令环,
敲门后由 CP 执行 SET_REG/FILL/FLUSH, gfx2d 通过独立的 64 位 B 口写帧缓冲,
最后从 DDR 旁路逐像素读回并检查 SEM/IRQ/2D_STATUS。
"""

from __future__ import annotations

import struct
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

from harness.lib.tb import Scoreboard
from tests.cp import cp_env as E
from tests.cp.cp_env import (
    CMD_2D_BLIT, CMD_2D_DRAW, CMD_2D_FILL, CMD_2D_FLUSH, CMD_2D_SET_REG,
    MMIO_2D_ERROR, MMIO_2D_STATUS, MMIO_CP_STATUS, MMIO_CP_ERROR,
    MMIO_CMD_TAIL, MMIO_DOORBELL, MMIO_FB_BASE, MMIO_IRQ_ENABLE,
    MMIO_IRQ_STATUS, MMIO_SEM_BASE,
    QUEUE_BASE, SEM_BASE, CPERR_NONE, make_cmd,
)

sys.path.insert(0, str(E.REPO / "sw"))
from assembly import HW, assemble  # noqa: E402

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
        status = await h_axil_read(dut, MMIO_CP_STATUS)
        if status & 1:
            return
        if status & 4:
            break
        await FallingEdge(dut.clk)
    regs = [await h_axil_read(dut, addr) for addr in
            (MMIO_CP_ERROR, E.MMIO_CMD_HEAD, MMIO_CMD_TAIL, E.MMIO_SM_KERNEL_MASK,
             E.MMIO_SM0_ERROR, E.MMIO_SM0_FAULT_PC, E.MMIO_SM1_ERROR, E.MMIO_SM1_FAULT_PC)]
    raise AssertionError(f"CP status={status:#x}, error/head/tail/mask/sm0/pc0/sm1/pc1={regs}")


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
    assert int(dut.ctr_b_wr_bytes.value) == 8 * 4 * 4
    assert int(dut.ctr_lines.value) == int(dut.ctr_ar.value) + int(dut.ctr_aw.value)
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


async def submit_commands(dut, words):
    base = await h_axil_read(dut, MMIO_CMD_TAIL)
    for i, word in enumerate(words):
        await ram_write(dut, base + 4 * i, word)
    await h_axil_write(dut, MMIO_CMD_TAIL, base + 4 * len(words))
    await h_axil_write(dut, MMIO_DOORBELL, 1)


async def submit_shader(dut, src, sem, warps=1):
    raw = assemble(src).image()
    info = E.image_fields(raw)
    for off in range(0, len(raw), 4):
        await ram_write(dut, E.IMG_BASE + off, int.from_bytes(raw[off:off+4], "little"))
    pad = make_cmd(E.CMD_NOP, [], length=11)
    load = make_cmd(E.CMD_LOAD_KERNEL, [E.IMG_BASE, len(raw), 3])
    launch = make_cmd(E.CMD_LAUNCH, [info["entry"], warps, info["flags"]], signal_id=sem)
    await submit_commands(dut, load + pad + launch + pad)


async def expect_fault(dut, code):
    for _ in range(500):
        if await h_axil_read(dut, MMIO_CP_STATUS) & 4:
            assert await h_axil_read(dut, MMIO_CP_ERROR) == code
            return
    regs = [await h_axil_read(dut, addr) for addr in
            (MMIO_CP_STATUS, E.MMIO_CMD_HEAD, MMIO_CMD_TAIL, E.MMIO_SM0_ERROR,
             E.MMIO_SM_DONE, E.MMIO_SM_KERNEL_MASK)]
    raise AssertionError(f"未收到 CP_ERROR={code}, status/head/tail/sm0/done/mask={regs}")


@cocotb.test()
async def test_sm_fault_reset_and_forward(dut):
    """分歧屏障报错后清错、软复位、重新装载，验证屏蔽访存与同一行部分写回。"""
    await fresh(dut)
    sem = 11
    await ram_write(dut, SEM_BASE + 4 * sem, 0)
    await submit_shader(dut, (E.KERNEL_DIR / "err_bar_div.S").read_text(), sem)
    await expect_fault(dut, E.CPERR_SM_FAULT)
    assert await h_axil_read(dut, E.MMIO_SM0_ERROR) == 4
    assert await h_axil_read(dut, E.MMIO_SM0_FAULT_PC) == 0x34
    assert await ram_read(dut, SEM_BASE + 4 * sem) == 0
    await h_axil_write(dut, E.MMIO_SM0_ERROR, 1)
    assert await h_axil_read(dut, E.MMIO_SM0_ERROR) == 0
    await h_axil_write(dut, E.MMIO_CP_RESET, 1)
    await wait_idle(dut)
    assert await h_axil_read(dut, MMIO_CP_ERROR) == CPERR_NONE
    assert await h_axil_read(dut, E.MMIO_SM_KERNEL_MASK) == 0
    await submit_shader(dut, """
        @!p0 ld.g r2, 0(r0)
        lui r1, 0x10000
        tmov r2, tid
        slli r3, r2, 5
        add r3, r3, r1
        addi r4, r0, 77
        addi r5, r0, 42
        setp.eq p1, r2, r0
        @p1 st.g 228(r1), r4
        bar.sync
        st.g 0(r3), r5
        @p1 ld.g r6, 228(r1)
        @p1 st.g 0(r1), r6
        exit
    """, sem)
    await wait_idle(dut)
    assert await h_axil_read(dut, MMIO_CP_ERROR) == CPERR_NONE
    assert await ram_read(dut, SEM_BASE + 4 * sem) == 1
    assert await ram_read(dut, E.FB_BASE + 224) == 42
    assert await ram_read(dut, E.FB_BASE + 228) == 77
    assert await ram_read(dut, E.FB_BASE) == 77
    assert int(dut.ctr_mmio.value) == 0
    assert int(dut.ctr_lines.value) == int(dut.ctr_ar.value) + int(dut.ctr_aw.value)


@cocotb.test()
async def test_2d_error_clear_isolation(dut):
    """GEMM 清错不能清除 2D 故障，2D 清错不能解除 CP 的错误停机。"""
    await fresh(dut)
    await submit_commands(dut, make_cmd(HW["CMD_2D_DRAW_INDEXED"], []))  # 保留命令
    await expect_fault(dut, E.CPERR_ENGINE_FAULT)
    assert await h_axil_read(dut, MMIO_2D_ERROR) == HW["GFXERR_BAD_PARAM"]
    await h_axil_write(dut, E.MMIO_GEMM_ERROR, 1)
    assert await h_axil_read(dut, MMIO_2D_ERROR) == HW["GFXERR_BAD_PARAM"]
    assert await h_axil_read(dut, MMIO_2D_STATUS) & 4
    await h_axil_write(dut, MMIO_2D_ERROR, 1)
    assert await h_axil_read(dut, MMIO_2D_ERROR) == 0
    assert not (await h_axil_read(dut, MMIO_2D_STATUS) & 4)
    assert await h_axil_read(dut, MMIO_CP_ERROR) == E.CPERR_ENGINE_FAULT
    await h_axil_write(dut, E.MMIO_CP_RESET, 1)
    await wait_idle(dut)
    await submit_commands(dut, make_cmd(CMD_2D_FLUSH, []))
    await wait_idle(dut)
    assert await h_axil_read(dut, MMIO_2D_STATUS) == 2


@cocotb.test()
async def test_full_bank_launch(dut):
    """两个 SM 跳到满容量镜像的尾部写回各 warp 的结果，在末字执行 exit。"""
    await fresh(dut)
    sem = 14
    await ram_write(dut, SEM_BASE + 4 * sem, 0)
    for wid in range(8):
        await ram_write(dut, E.FB_BASE + 128 + 4 * wid, 0)
    count = (HW["INSTR_SRAM_SIZE"] - HW["IMG_HDR_BYTES"]) // 4
    tail = """tail: lui r1, FB_BASE_HI
        wmov r2, wid
        slli r3, r2, 2
        add r1, r1, r3
        addi r2, r2, 81
        st.g 128(r1), r2
        exit
    """
    source = "j tail\n" + "nop\n" * (count - 1 - len(tail.strip().splitlines())) + tail
    assert len(assemble(source).image()) == HW["INSTR_SRAM_SIZE"]
    await submit_shader(dut, source, sem, warps=8)
    await wait_idle(dut, timeout=32000)
    assert await h_axil_read(dut, E.MMIO_SM_KERNEL_MASK) == 3
    assert await ram_read(dut, SEM_BASE + 4 * sem) == 1
    for wid in range(8):
        assert await ram_read(dut, E.FB_BASE + 128 + 4 * wid) == 81 + wid


@cocotb.test()
async def test_unsupported_gemm(dut):
    """合法 GEMM 描述符在无 GEMM 的顶层应报 CMD_ERROR，且不影响 2D。"""
    await fresh(dut)
    args = [E.DDR_BASE, E.DDR_BASE + 256, E.DDR_BASE + 512, (2 << 16) | 2, 2]
    await submit_commands(dut, make_cmd(E.CMD_GEMM, args, length=16))
    await expect_fault(dut, E.CPERR_CMD)
    assert await h_axil_read(dut, MMIO_2D_ERROR) == 0
    assert await h_axil_read(dut, MMIO_2D_STATUS) == 0


@cocotb.test()
async def test_partial_second_sm(dut):
    """分配 5..7 个 warp 时，SM1 的空槽不能写内存。"""
    await fresh(dut)
    base = E.FB_BASE + 0x5000
    for warps in (5, 6, 7):
        for wid in range(8):
            await ram_write(dut, base + wid * 32, 0xFFFFFFFF)
        await submit_shader(dut, """
            lui r1, 0x10005
            wmov r2, wid
            slli r3, r2, 5
            add r3, r3, r1
            st.g 0(r3), r2
            exit
        """, E.SEM_NONE, warps=warps)
        await wait_idle(dut)
        for wid in range(8):
            assert await ram_read(dut, base + wid * 32) == (wid if wid < warps else 0xFFFFFFFF)

    # 只让 wid=4 访问 MMIO，SM0 不应记录 SM1 的故障。
    await submit_shader(dut, """
        wmov r1, wid
        addi r2, r0, 4
        setp.eq p1, r1, r2
        @p1 ld.g r3, 0(r0)
        exit
    """, E.SEM_NONE, warps=5)
    await expect_fault(dut, E.CPERR_SM_FAULT)
    assert await h_axil_read(dut, E.MMIO_SM0_ERROR) == 0
    assert await h_axil_read(dut, E.MMIO_SM1_ERROR) == 6
    assert await h_axil_read(dut, E.MMIO_SM1_FAULT_PC) == 0x2C
    assert int(dut.ctr_mmio.value) == 1


@cocotb.test()
async def test_reset_busy_2d(dut):
    """2D 正在写 DDR 时软复位，已完成的数据保留，旧完成事件不能污染后续队列。"""
    await fresh(dut)
    sem = 13
    await ram_write(dut, SEM_BASE + 4 * sem, 0)
    await ram_write(dut, SOC_FB, 0)
    words = make_cmd(CMD_2D_SET_REG, [REG_FB_WIDTH, 64])
    words += make_cmd(CMD_2D_SET_REG, [REG_FB_HEIGHT, 64])
    words += make_cmd(CMD_2D_FILL, [SOC_FB, COLOR, 0, (64 << 16) | 64], signal_id=sem)
    await submit_commands(dut, words)
    for _ in range(1000):
        await FallingEdge(dut.clk)
        if int(dut.ctr_b_wr_bytes.value) >= 32:
            break
    assert int(dut.ctr_b_wr_bytes.value) >= 32
    assert (await h_axil_read(dut, MMIO_2D_STATUS)) & 1
    await h_axil_write(dut, E.MMIO_CP_RESET, 1)
    await wait_idle(dut)
    assert await h_axil_read(dut, MMIO_2D_STATUS) == 0
    assert await ram_read(dut, SOC_FB) == COLOR
    await submit_commands(dut, make_cmd(E.CMD_SIGNAL, [SEM_BASE + 4 * (sem+1), 123]))
    await wait_idle(dut)
    assert await ram_read(dut, SEM_BASE + 4 * (sem+1)) == 123
    assert await ram_read(dut, SEM_BASE + 4 * sem) == 0
    assert int(dut.ctr_b_wr_bytes.value) == 0
