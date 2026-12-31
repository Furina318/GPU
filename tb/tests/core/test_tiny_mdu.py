"""Check all eight integer M operations and stalled writeback."""
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge

MASK = 0xffffffff


def expected(op, a, b):
    if op in (0, 1, 2, 4, 6) and a >> 31:
        a -= 1 << 32
    if op in (0, 1, 4, 6) and b >> 31:
        b -= 1 << 32
    if op < 4:
        return (a * b >> (32 if op else 0)) & MASK
    q = abs(a) // abs(b) if b else -1
    if b and (a < 0) != (b < 0):
        q = -q
    return (q if op < 6 else a - b*q) & MASK


@cocotb.test()
async def test_operations(dut):
    rng = random.Random(45)
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    dut.rst.value = 1
    dut.mdu_done_ack.value = dut.mdu_en.value = 0
    await FallingEdge(dut.clk)
    dut.rst.value = 0
    edges = (0, 1, 3, 0x7fffffff, 0x80000000, MASK-1, MASK)
    pairs = [(a, b) for a in edges for b in edges]
    pairs += [(rng.getrandbits(32), rng.getrandbits(32)) for _ in range(64)]
    for op in range(8):
        for a, b in pairs:
            assert dut.mdu_ready.value and not dut.mdu_done.value
            dut.mdu_en.value = 1
            dut.mdu_op.value = 1 << op
            dut.mdu_src1.value = a
            dut.mdu_src2.value = b
            meta = dict(rd=17, tag=rng.randrange(8), pc=a, inst=b, gpr_we=1)
            for key, value in meta.items():
                getattr(dut, "mdu_"+key).value = value
            await FallingEdge(dut.clk)
            dut.mdu_en.value = 0
            dut.mdu_src1.value = dut.mdu_src2.value = 0
            dut.mdu_op.value = 0
            for key in meta:
                getattr(dut, "mdu_"+key).value = 0
            for _ in range(32):
                if dut.mdu_done.value:
                    break
                assert not dut.mdu_ready.value
                await FallingEdge(dut.clk)
            for _ in range(3):
                assert dut.mdu_done.value and not dut.mdu_ready.value
                assert int(dut.mdu_result.value) == expected(op, a, b), (op, a, b)
                for key, value in meta.items():
                    assert int(getattr(dut, "mdu_done_"+key).value) == value
                await FallingEdge(dut.clk)
            dut.mdu_done_ack.value = 1
            await FallingEdge(dut.clk)
            dut.mdu_done_ack.value = 0


@cocotb.test()
async def test_back_to_back_products(dut):
    """Every acknowledged result can be replaced at the same clock edge."""
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    dut.rst.value = 1
    dut.mdu_en.value = dut.mdu_done_ack.value = 0
    await FallingEdge(dut.clk)
    dut.rst.value = 0
    dut.mdu_done_ack.value = dut.mdu_en.value = 1
    for i in range(32):
        a, b = (0xfffffff1 - i), (0x80000000 + i)
        dut.mdu_op.value = 1 << (i % 4)
        dut.mdu_tag.value = i % 8
        dut.mdu_src1.value = a
        dut.mdu_src2.value = b
        await FallingEdge(dut.clk)
        assert dut.mdu_ready.value and dut.mdu_done.value
        assert int(dut.mdu_done_tag.value) == i % 8
        assert int(dut.mdu_result.value) == expected(i % 4, a, b)
    dut.mdu_en.value = 0
    await FallingEdge(dut.clk)
    assert not dut.mdu_done.value
