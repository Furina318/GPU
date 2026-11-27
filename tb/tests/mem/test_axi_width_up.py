"""axi_width_up: 32-bit AXI -> 64-bit AXI 的读/写桥。"""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

from harness.lib.tb import Scoreboard


async def fresh(dut):
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    dut.rst.value = 1
    for n in ("s_arvalid", "s_rready", "s_awvalid", "s_wvalid", "s_bready"):
        getattr(dut, n).value = 0
    dut.s_araddr.value = 0
    dut.s_arlen.value = 0
    dut.s_awaddr.value = 0
    dut.s_awlen.value = 0
    dut.s_wdata.value = 0
    dut.s_wstrb.value = 0x0
    dut.s_wlast.value = 0
    dut.ram_we.value = 0
    dut.ram_addr.value = 0
    dut.ram_wdata.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst.value = 0
    await FallingEdge(dut.clk)


async def tick(dut):
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)


async def write_burst(dut, addr, words, max_cycles=200):
    dut.s_awaddr.value = addr
    dut.s_awlen.value = len(words) - 1
    dut.s_awvalid.value = 1
    await Timer(1, "ns")
    for _ in range(max_cycles):
        if int(dut.s_awready.value):
            break
        await RisingEdge(dut.clk)
        await FallingEdge(dut.clk)
        await Timer(1, "ns")
    else:
        raise AssertionError("AW 超时")
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.s_awvalid.value = 0

    for i, w in enumerate(words):
        await FallingEdge(dut.clk)
        dut.s_wdata.value = w
        dut.s_wstrb.value = 0xF
        dut.s_wlast.value = int(i == len(words) - 1)
        dut.s_wvalid.value = 1
        while not int(dut.s_wready.value):
            await RisingEdge(dut.clk)
            await FallingEdge(dut.clk)
        await RisingEdge(dut.clk)
    dut.s_wvalid.value = 0
    dut.s_wlast.value = 0

    dut.s_bready.value = 1
    for _ in range(max_cycles):
        await RisingEdge(dut.clk)
        if int(dut.s_bvalid.value):
            await FallingEdge(dut.clk)
            dut.s_bready.value = 0
            return
    raise AssertionError("B 超时")


async def read_burst(dut, addr, nwords, max_cycles=300):
    dut.s_araddr.value = addr
    dut.s_arlen.value = nwords - 1
    dut.s_arvalid.value = 1
    await Timer(1, "ns")
    for _ in range(max_cycles):
        if int(dut.s_arready.value):
            break
        await RisingEdge(dut.clk)
        await FallingEdge(dut.clk)
        await Timer(1, "ns")
    else:
        raise AssertionError("AR 超时")
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.s_arvalid.value = 0
    dut.s_rready.value = 1
    out = []
    for _ in range(max_cycles):
        await RisingEdge(dut.clk)
        if int(dut.s_rvalid.value):
            out.append(int(dut.s_rdata.value))
            if int(dut.s_rlast.value):
                await FallingEdge(dut.clk)
                dut.s_rready.value = 0
                return out
    raise AssertionError(f"读超时，已收 {out}")


@cocotb.test()
async def test_write_read_unaligned(dut):
    """8 个 word、起始 +4（64-bit 高半）：写后原样读回。"""
    await fresh(dut)
    sb = Scoreboard("unaligned")
    words = [0x11110000 + i for i in range(8)]
    await write_burst(dut, 0x1004, words)
    got = await read_burst(dut, 0x1004, 8)
    for i, w in enumerate(words):
        sb.check_int(got[i], w, f"word{i}")
    sb.check_int(int(dut.stat_aw_cnt.value), 1, "AW")
    sb.check_int(int(dut.stat_ar_cnt.value), 1, "AR")
    sb.report()


@cocotb.test()
async def test_single_word(dut):
    """单 word 读，验证 ARLEN=0。"""
    await fresh(dut)
    sb = Scoreboard("single")
    await write_burst(dut, 0x2000, [0xCAFEBABE])
    got = await read_burst(dut, 0x2000, 1)
    sb.check_int(got[0], 0xCAFEBABE, "word")
    sb.report()


@cocotb.test()
async def test_odd_tail(dut):
    """5 个 word、起始 +4，末拍高半无数据，读回不越界。"""
    await fresh(dut)
    sb = Scoreboard("odd_tail")
    words = [0xA0 + i for i in range(5)]
    await write_burst(dut, 0x3004, words)
    got = await read_burst(dut, 0x3004, 5)
    for i, w in enumerate(words):
        sb.check_int(got[i], w, f"word{i}")
    sb.report()
