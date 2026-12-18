"""直接控制 AXI 的停顿和错误回复，验证 WCB 到在途写的交接。"""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, Timer


async def tick(dut, n=1):
    for _ in range(n):
        await FallingEdge(dut.clk)


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    dut.rst.value = 1
    for name in ("rd_valid", "rd_line", "rd_wen", "wr_valid", "wr_line", "wr_wen",
                 "flush_req", "m_rvalid", "m_rdata", "m_rresp", "m_rlast", "m_rid",
                 "m_awready", "m_bvalid", "m_bresp"):
        getattr(dut, name).value = 0
    dut.m_arready.value = 1
    dut.m_wready.value = 1
    dut.m_bid.value = 1
    await tick(dut, 3)
    dut.rst.value = 0


async def store(dut, line, mask, base):
    dut.wr_valid.value = 1
    dut.wr_line.value = line
    dut.wr_wen.value = mask
    for i in range(8):
        dut.wr_wdata[i].value = base + i
    await Timer(1, "ns")
    assert dut.wr_ready.value
    await tick(dut)
    dut.wr_valid.value = 0


async def load(dut, line, mask):
    dut.rd_valid.value = 1
    dut.rd_line.value = line
    dut.rd_wen.value = mask
    assert dut.rd_ready.value
    await tick(dut)
    dut.rd_valid.value = 0
    dut.rd_line.value = 0


async def read_burst(dut, line, bad_beat=None, finish_write=False):
    for i in range(8):
        assert dut.m_rready.value
        dut.m_rvalid.value = 1
        dut.m_rdata.value = 0xDD00 + i
        dut.m_rresp.value = 2 if i == bad_beat else 0
        dut.m_rlast.value = int(i == 7)
        if i == 7 and finish_write:
            assert dut.m_bready.value
            dut.m_bvalid.value = 1
        await tick(dut)
        assert bool(dut.rsp_valid.value) == (i == 7)
    dut.m_rvalid.value = 0
    dut.m_bvalid.value = 0
    assert int(dut.rsp_line.value) == line
    assert bool(dut.rsp_err.value) == (bad_beat is not None)


async def drain_write(dut, error=False):
    assert dut.m_awvalid.value
    dut.m_awready.value = 1
    await tick(dut)
    dut.m_awready.value = 0
    for i in range(8):
        assert dut.m_wvalid.value and bool(dut.m_wlast.value) == (i == 7)
        await tick(dut)
    assert dut.m_bready.value
    dut.m_bvalid.value = 1
    dut.m_bresp.value = 2 if error else 0
    await tick(dut)
    dut.m_bvalid.value = 0
    assert bool(dut.wr_err.value) == error


@cocotb.test()
async def test_forward_across_drain(dut):
    """AW 阻塞时纯旁路。部分命中后让两笔写都完成，再返回旧 DDR 数据。"""
    await setup(dut)
    line = 0x125
    await store(dut, line, 0b0011, 42)
    await tick(dut)
    assert dut.m_awvalid.value
    await load(dut, line, 1)
    assert dut.rsp_valid.value and not dut.m_arvalid.value
    assert int(dut.rsp_line.value) == line and int(dut.rsp_data[0].value) == 42

    await store(dut, line, 0b0110, 100)
    await load(dut, line, 0b1111)
    assert dut.m_arvalid.value and not dut.rsp_valid.value
    assert int(dut.m_araddr.value) == line << 5
    await drain_write(dut)
    await tick(dut)
    await drain_write(dut)
    await read_burst(dut, line)
    assert [int(dut.rsp_data[i].value) for i in range(4)] == [42, 101, 102, 0xDD03]


@cocotb.test()
async def test_read_write_errors(dut):
    """每个 R 拍均可单独置错，下一次读不继承错误。B 错误只上报一拍。"""
    await setup(dut)
    for i in range(9):
        line = 0x240 + i
        await load(dut, line, 0xFF)
        assert dut.m_arvalid.value
        await tick(dut)
        await read_burst(dut, line, i if i < 8 else None)
    await store(dut, 0x260, 0xFF, 77)
    await tick(dut)
    await drain_write(dut, error=True)
    await tick(dut)
    assert not dut.wr_err.value


@cocotb.test()
async def test_read_on_dequeue_and_b_at_rlast(dut):
    """读请求与 WCB 出队同拍，写 B 与最后一个读拍同时返回。"""
    await setup(dut)
    line = 0x341
    await store(dut, line, 0x80, 0x5500)
    await load(dut, line, 0x81)
    assert dut.m_arvalid.value and dut.m_awvalid.value
    dut.m_awready.value = 1
    await tick(dut, 9)
    await read_burst(dut, line, finish_write=True)
    assert int(dut.rsp_data[0].value) == 0xDD00
    assert int(dut.rsp_data[7].value) == 0x5507
    assert not dut.busy.value
