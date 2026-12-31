"""The PS-facing top is tested through its public control and memory buses."""
import cocotb
from cocotb.triggers import FallingEdge

from tests.cp import cp_env as E
from tests.gfx2d.test_soc_2d import (
    REG_FB_WIDTH, REG_FB_HEIGHT, REG_FB_FORMAT, SOC_FB, expect_fault,
    fresh, h_axil_read, h_axil_write, ram_read, ram_write, submit_commands, submit_shader, wait_idle,
)


@cocotb.test()
async def test_cpu_nop(dut):
    """Minimal CPU bring-up sequence using the reset queue address."""
    await fresh(dut)
    await wait_idle(dut)
    base = await h_axil_read(dut, E.MMIO_CMD_HEAD)
    assert base == E.QUEUE_BASE
    await ram_write(dut, base, 0x00020000)
    await ram_write(dut, base + 4, 0xffffffff)
    await h_axil_write(dut, E.MMIO_CMD_TAIL, base + 8)
    await h_axil_write(dut, E.MMIO_DOORBELL, 1)
    await wait_idle(dut)
    assert await h_axil_read(dut, E.MMIO_CMD_HEAD) == base + 8
    assert await h_axil_read(dut, E.MMIO_CP_ERROR) == 0


@cocotb.test()
async def test_split_control_write(dut):
    await fresh(dut)
    for data_first, value, strobe in ((True, 1024, 15), (False, 4096, 15), (True, 0, 0)):
        await FallingEdge(dut.clk)
        dut.h_bready.value = 0
        for data in (data_first, not data_first):
            dut.h_awvalid.value = not data
            dut.h_wvalid.value = data
            dut.h_awaddr.value = E.MMIO_TIMEOUT_CYCLES
            dut.h_wdata.value = value
            dut.h_wstrb.value = strobe
            assert int(dut.h_wready.value if data else dut.h_awready.value)
            await FallingEdge(dut.clk)
            dut.h_awvalid.value = dut.h_wvalid.value = 0
            dut.h_wdata.value = dut.h_awaddr.value = dut.h_wstrb.value = 0
            await FallingEdge(dut.clk)
        for _ in range(3):
            assert dut.h_bvalid.value and not dut.h_bresp.value
            await FallingEdge(dut.clk)
        dut.h_bready.value = 1
        await FallingEdge(dut.clk)
        assert await h_axil_read(dut, E.MMIO_TIMEOUT_CYCLES) == (value if strobe else 4096)


@cocotb.test()
async def test_one_sm(dut):
    await fresh(dut)
    await submit_shader(dut, """
        wmov r1, wid
        slli r2, r1, 2
        lui r3, 0x10000
        add r2, r2, r3
        addi r1, r1, 11
        st.g 0(r2), r1
        exit
    """, 5, warps=4)
    await wait_idle(dut)
    for i in range(4):
        assert await ram_read(dut, 0x10000000 + 4*i) == 11 + i
    assert await h_axil_read(dut, E.MMIO_SM_KERNEL_MASK) & 3 == 1
    await submit_shader(dut, "exit", 6, warps=5)
    await expect_fault(dut, E.CPERR_CMD)


@cocotb.test()
async def test_unsupported_commands(dut):
    await fresh(dut)
    for cmd in (E.make_cmd(E.CMD_LOAD_KERNEL, [E.IMG_BASE, 32, 2]),
                E.make_cmd(E.CMD_2D_DRAW, [0]*6)):
        await submit_commands(dut, cmd)
        await expect_fault(dut, E.CPERR_CMD)
        assert not dut.ctr_b_wr_bytes.value
        await h_axil_write(dut, E.MMIO_CP_RESET, 1)
        await wait_idle(dut)


@cocotb.test()
async def test_fill_flush(dut):
    await fresh(dut)
    await h_axil_write(dut, E.MMIO_FB_BASE, SOC_FB)
    cmds = []
    for reg, val in ((REG_FB_WIDTH, 8), (REG_FB_HEIGHT, 4), (REG_FB_FORMAT, 0)):
        cmds += E.make_cmd(E.CMD_2D_SET_REG, [reg, val])
    cmds += E.make_cmd(E.CMD_2D_FILL, [SOC_FB, 0xaabbccdd, 0, 0x40008])
    cmds += E.make_cmd(E.CMD_2D_FLUSH, [])
    await submit_commands(dut, cmds)
    await wait_idle(dut)
    assert int(dut.ctr_b_wr_bytes.value) == 128
    for i in range(32):
        assert await ram_read(dut, SOC_FB+4*i) == 0xaabbccdd


@cocotb.test()
async def test_odd_blit(dut):
    """Nonmatching pixel alignment, explicit strides and untouched neighbors."""
    await fresh(dut)
    src = SOC_FB + 0x1000
    await h_axil_write(dut, E.MMIO_FB_BASE, SOC_FB)
    for i in range(12):
        await ram_write(dut, SOC_FB + 4*i, 0xdeadbeef)
        await ram_write(dut, src + 4*i, 0x1100+i)
    commands = []
    for reg, value in ((REG_FB_WIDTH, 5), (REG_FB_HEIGHT, 2), (8, 24)):
        commands += E.make_cmd(E.CMD_2D_SET_REG, [reg, value])
    commands += E.make_cmd(E.CMD_2D_BLIT, [src, SOC_FB + 4, 20, 1, 0x20003, 0, 0])
    await submit_commands(dut, commands)
    await wait_idle(dut)
    for row in range(2):
        for i in range(6):
            expected = 0x1100 + row*5 + i-1 if 1 <= i <= 3 else 0xdeadbeef
            assert await ram_read(dut, SOC_FB + 24*row + 4*i) == expected


@cocotb.test()
async def test_four_warp_merge(dut):
    """Four disjoint stores to one line retire as one masked AXI burst."""
    await fresh(dut)
    for i in range(8):
        await ram_write(dut, SOC_FB + 4*i, 0xdeadbeef)
    await submit_shader(dut, """
        wmov r1, wid
        slli r2, r1, 2
        lui r3, 0x10002
        add r2, r2, r3
        addi r1, r1, 11
        st.g 0(r2), r1
        bar.sync
        exit
    """, 5, warps=4)
    await wait_idle(dut)
    assert int(dut.ctr_a_line_writes.value) == 1
    for i in range(8):
        assert await ram_read(dut, SOC_FB + 4*i) == (11+i if i < 4 else 0xdeadbeef)


@cocotb.test()
async def test_four_warp_reads(dut):
    """Four ARs precede the first RLAST, including through the PS window."""
    await fresh(dut)
    base = 0x1000a000
    for i in range(32):
        await ram_write(dut, base + 4*i, i*71+123)
    await submit_shader(dut, """
        wmov r1, wid
        tmov r2, tid
        slli r1, r1, 5
        slli r2, r2, 2
        lui r3, 0x1000a
        add r1, r1, r3
        add r1, r1, r2
        xori r4, r1, 28
        ld.g r5, 0(r4)
        addi r5, r5, 1
        st.g 128(r1), r5
        bar.sync
        exit
    """, 6, warps=4)
    await wait_idle(dut)
    for i in range(32):
        assert await ram_read(dut, base + 128 + 4*i) == (i ^ 7)*71 + 124
    dut._log.info("four line reads: peak %d, first AR to last RLAST %d cycles",
                  int(dut.peak_a_reads.value), int(dut.ctr_a_read_span.value))
    assert int(dut.peak_a_reads.value) == 4


@cocotb.test()
async def test_read_queue_wrap(dut):
    """Recycle the four tags, then gather a split load behind older reads."""
    await fresh(dut)
    base = 0x1000a000
    for i in range(128):
        await ram_write(dut, base + 4*i, i+100)
    await submit_shader(dut, """
        wmov r1, wid
        tmov r2, tid
        slli r3, r1, 5
        slli r4, r2, 2
        lui r5, 0x1000a
        add r3, r3, r5
        add r3, r3, r4
        addi r4, r0, 3
        setp.eq p1, r1, r4
        ld.g r6, 0(r3)
        ld.g r7, 128(r3)
        add r6, r6, r7
        addi r8, r3, 128
        @p1 addi r8, r8, 16
        ld.g r7, 128(r8)
        add r6, r6, r7
        st.g 0(r3), r6
        bar.sync
        exit
    """, 4, warps=4)
    await wait_idle(dut)
    for i in range(32):
        assert await ram_read(dut, base+4*i) == 396 + 3*i + (4 if i >= 24 else 0)
