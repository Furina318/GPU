"""Drive the packed arbiter ports directly, without an always-ready RAM."""
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, Timer


def pack(values, width):
    return sum(value << (i * width) for i, value in enumerate(values))


@cocotb.test()
async def test_independent_address_stalls(dut):
    rng = random.Random(0xA41)
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    ports = len(dut.s_arvalid)
    mask = (1 << ports) - 1
    dut.rst.value = 1
    dut.s_bready.value = dut.s_rready.value = mask
    dut.m_bvalid.value = dut.m_rvalid.value = dut.s_wvalid.value = 0
    dut.m_wready.value = dut.m_rlast.value = 1
    dut.m_rdata.value = 0xABCDEF01
    dut.m_rresp.value = dut.m_bresp.value = 2
    dut.s_wstrb.value = (1 << (4*ports)) - 1
    dut.s_wdata.value = pack([10, 11, 12, 13][:ports], 32)
    fields = {"addr": (32, [0x1000, 0x2000, 0x3000, 0x4000]), "len": (8, [0, 1, 2, 3]),
              "size": (3, [2, 1, 0, 2]), "burst": (2, [1, 0, 1, 1])}
    for ch in ("ar", "aw"):
        for field, (width, values) in fields.items():
            getattr(dut, f"s_{ch}{field}").value = pack(values[:ports], width)
    await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.rst.value = 0

    for trial in range(12):
        first = 1 + trial % (ports-1)
        pending = {"ar": 1 << first, "aw": 1 << first}
        delays = {"ar": 2 + rng.randrange(4), "aw": 6 + rng.randrange(4)}
        if trial % 2:
            delays["ar"], delays["aw"] = delays["aw"], delays["ar"]
        for owner in [first, 0] + [i for i in range(1, ports) if i != first]:
            for cycle in range(30):
                if owner == first and cycle == 1:
                    pending["ar"] = pending["aw"] = mask  # CP arrives during stall
                for ch in pending:
                    getattr(dut, f"s_{ch}valid").value = pending[ch]
                    ready = cycle >= delays[ch] if owner == first else rng.randrange(2)
                    getattr(dut, f"m_{ch}ready").value = ready
                await Timer(1, "ns")
                for ch in pending:
                    if not pending[ch] & (1 << owner):
                        continue
                    assert int(getattr(dut, f"m_{ch}valid").value)
                    for field, (_, values) in fields.items():
                        got = int(getattr(dut, f"m_{ch}{field}").value)
                        assert got == values[owner], (ch, cycle, field, hex(got), owner)
                    assert int(getattr(dut, f"m_{ch}id").value) == owner
                    ready = int(getattr(dut, f"m_{ch}ready").value)
                    assert int(getattr(dut, f"s_{ch}ready").value) == ready << owner
                    if ready:
                        pending[ch] ^= 1 << owner
                await FallingEdge(dut.clk)
                if not (pending["ar"] | pending["aw"]) & (1 << owner):
                    break
            else:
                raise AssertionError("address grant timed out")
            dut.m_arready.value = dut.m_awready.value = 0
            dut.s_arvalid.value, dut.s_awvalid.value = pending["ar"], pending["aw"]
            dut.s_wvalid.value = mask
            dut.m_rvalid.value = 1
            for beat in range(owner + 1):
                dut.s_wlast.value = mask if beat == owner else 0
                dut.m_rlast.value = int(beat == owner)
                await Timer(1, "ns")
                assert int(dut.s_wready.value) == int(dut.s_rvalid.value) == 1 << owner
                assert int(dut.m_wdata.value) == 10 + owner
                assert (int(dut.s_rresp.value) >> (owner * 2)) & 3 == 2
                assert int(dut.m_rready.value) and int(dut.m_wvalid.value)
                await FallingEdge(dut.clk)
            dut.m_rvalid.value = dut.s_wvalid.value = 0
            dut.m_bvalid.value = 1
            await Timer(1, "ns")
            assert int(dut.s_bvalid.value) == 1 << owner
            assert (int(dut.s_bresp.value) >> (owner * 2)) & 3 == 2
            assert int(dut.m_bready.value)
            await FallingEdge(dut.clk)
            dut.m_bvalid.value = 0
