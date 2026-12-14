"""Byte scoreboard for accepted writes vs AXI W transfers, including stalls."""
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, Timer


def merge(mem, addr, data, strobe):
    for i in range(strobe.bit_length()):
        if strobe & (1 << i):
            mem[addr + i] = (data >> (8 * i)) & 255


async def exercise(dut, pair, inject_error=False):
    rng = random.Random(0xBEEF + pair)
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    dut.rst.value = 1
    dut.err_clr.value = dut.flush_req.value = 0
    dut.wr_valid.value = dut.line_wr_valid.value = 0
    dut.m_awready.value = dut.m_wready.value = dut.m_bvalid.value = 0
    await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.rst.value = 0

    step = 32 if pair else 64
    writes = [(0x1000 + step * i, i + 1, 15, False) for i in range(8)]
    target = 0x1020 if pair else 0x1000
    writes.append((target, 0xDEADBEEF, 15, pair))
    for _ in range(160):
        line = rng.randrange(5) == 0
        addr = 0x1000 + 32 * rng.randrange(12)
        if line:
            writes.append((addr, rng.getrandbits(256), rng.getrandbits(32), True))
        else:
            writes.append((addr + 4 * rng.randrange(8), rng.getrandbits(32),
                           rng.choice([3, 12, 15]), False))

    expected, actual = {}, {}
    index = responses = completed = 0
    beats = 0
    dut.rd_addr.value = target >> 2
    stalled = None
    for cycle in range(8000):
        active = index < len(writes) and cycle != 8
        dut.flush_req.value = int(index == len(writes))
        if active:
            addr, data, be, line = writes[index]
            if line:
                dut.line_wr_line.value = addr >> 5
                dut.line_wr_data.value = data
                dut.line_wr_strb.value = be
            else:
                dut.wr_addr.value = addr >> 2
                dut.wr_data.value = data
                dut.wr_strb.value = be
        dut.wr_valid.value = int(active and not line)
        dut.line_wr_valid.value = int(active and line)
        dut.m_awready.value = int(cycle >= 14 and rng.randrange(3) != 0)
        dut.m_wready.value = rng.randrange(2)
        dut.m_bvalid.value = int(responses > 0 and rng.randrange(5) == 0)
        dut.m_bresp.value = 2 if inject_error and completed == 0 else 0
        await Timer(1, "ns")

        if 9 <= cycle < 14:
            assert int(dut.m_awvalid.value) and int(dut.m_awaddr.value) == 0x1000
            assert int(dut.m_awlen.value) == (7 if pair else 3)
            assert not int((dut.line_wr_ready if pair else dut.wr_ready).value), "snapshot accepted a conflicting write"
        if cycle >= 9 and not completed:
            assert int(dut.rd_hit.value) and int(dut.rd_be.value) == 15
            assert int(dut.rd_data.value) == (2 if pair else 1)
        if active and int((dut.line_wr_ready if line else dut.wr_ready).value):
            merge(expected, addr, data, be)
            index += 1

        if int(dut.m_awvalid.value) and int(dut.m_awready.value):
            assert beats == 0
            dst = int(dut.m_awaddr.value)
            beats = 1 + int(dut.m_awlen.value)
            assert beats in (4, 8) and (dst & 4095) + beats * 8 <= 4096
        payload = tuple(int(s.value) for s in (dut.m_wdata, dut.m_wstrb, dut.m_wlast))
        if stalled is not None:
            assert int(dut.m_wvalid.value) and payload == stalled
        stalled = None
        if int(dut.m_wvalid.value):
            assert beats and payload[2] == (beats == 1)
            if int(dut.m_wready.value):
                merge(actual, dst, *payload[:2])
                beats -= 1
                dst += 8
                responses += int(beats == 0)
            else:
                stalled = payload
        if int(dut.m_bvalid.value):
            assert int(dut.m_bready.value)
            responses -= 1
            completed += 1
        if int(dut.flush_done.value):
            assert not (responses or beats or int(dut.busy.value))
            assert actual == expected
            assert int(dut.wr_err.value) == inject_error
            dut.err_clr.value = 1
            await FallingEdge(dut.clk)
            assert not int(dut.wr_err.value)
            return
        await FallingEdge(dut.clk)
    raise AssertionError(f"timeout after {index} writes and {completed} B responses")


@cocotb.test()
async def test_snapshot_single(dut):
    await exercise(dut, False)


@cocotb.test()
async def test_snapshot_pair(dut):
    await exercise(dut, True)


@cocotb.test()
async def test_sticky_b_error(dut):
    await exercise(dut, True, inject_error=True)
