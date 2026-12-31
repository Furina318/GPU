"""Ordered single-ID responses for concurrent CP, SM and GEMM reads."""
from collections import deque
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, Timer

from tests.mem.test_axi_arb_stall import pack


@cocotb.test()
async def test_mixed_owners(dut):
    rng = random.Random(2048)
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    dut.rst.value = 1
    dut.s_arvalid.value = dut.s_awvalid.value = dut.s_wvalid.value = 0
    dut.m_rvalid.value = dut.m_bvalid.value = 0
    dut.s_arsize.value = pack([2]*3, 3)
    dut.s_arburst.value = pack([1]*3, 2)
    for _ in range(3):
        await FallingEdge(dut.clk)
    dut.rst.value = 0

    queue = deque()
    sent = [0]*3
    live = 0
    peak = 0
    held = False
    both = False
    for cycle in range(4000):
        for port in range(3):
            if sent[port] < 24 and rng.randrange(3) == 0:
                live |= 1 << port
        addresses = [0x10000*p + 64*n for p, n in enumerate(sent)]
        lengths = [n % 5 for n in sent]
        dut.s_araddr.value = pack(addresses, 32)
        dut.s_arlen.value = pack(lengths, 8)
        dut.s_arvalid.value = live
        dut.m_arready.value = rng.randrange(2)
        dut.s_rready.value = rng.randrange(8)
        valid = bool(queue) and (held or rng.randrange(4) != 0)
        dut.m_rvalid.value = valid
        dut.m_rlast.value = int(bool(queue) and queue[0][1] == 0)
        dut.m_rdata.value = queue[0][2] if queue else 0
        dut.m_rresp.value = 2 if queue and queue[0][2] & 4 else 0
        await Timer(1, "ns")
        fire = int(dut.s_arready.value) & live
        assert bool(fire) == bool(dut.m_arvalid.value and dut.m_arready.value)
        if len(queue) == 4:
            assert not dut.m_arvalid.value
        owner = queue[0][0] if queue else 0
        assert int(dut.s_rvalid.value) == (1 << owner if valid else 0)
        held = False
        if valid:
            assert int(dut.m_rready.value) == (int(dut.s_rready.value) >> owner) & 1
            assert (int(dut.s_rdata.value) >> (32*owner)) & 0xffffffff == queue[0][2]
            assert (int(dut.s_rresp.value) >> (2*owner)) & 3 == int(dut.m_rresp.value)
            assert (int(dut.s_rlast.value) >> owner) & 1 == int(dut.m_rlast.value)
            if not dut.m_rready.value:
                held = True
            elif dut.m_rlast.value:
                queue.popleft()
                both |= bool(fire)
            else:
                queue[0][1] -= 1
                queue[0][2] += 4
        if fire:
            port = fire.bit_length()-1
            assert fire == 1 << port and not dut.m_arid.value
            assert int(dut.m_araddr.value) == addresses[port]
            assert int(dut.m_arlen.value) == lengths[port]
            queue.append([port, lengths[port], addresses[port]])
            peak = max(peak, len(queue))
            live ^= fire
            sent[port] += 1
        await FallingEdge(dut.clk)
        if sent == [24]*3 and not queue:
            break
    assert sent == [24]*3 and not queue and both and peak == 4
