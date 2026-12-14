"""All FP32-to-UNORM transitions, including ties and stalled output."""
import random
import struct

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, Timer


def fp32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def samples(scale):
    yield 0.0
    yield 1.0
    for k in range(1, scale + 1):
        t = (k - 0.5) / scale
        # Locate the two adjacent single-precision values straddling t.
        bits = struct.unpack("<I", struct.pack("<f", t))[0]
        high = bits + int(fp32(t) < t)
        lo, hi = struct.unpack("<ff", struct.pack("<II", high - 1, high))
        midpoint = (lo + hi) / 2
        yield from (midpoint - 2**-36, midpoint, midpoint + 2**-36)


@cocotb.test()
async def test_fp32_thresholds(dut):
    rng = random.Random(0xF032)
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    dut.rst.value = 1
    dut.covered.value = 0
    await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.rst.value = 0
    dut.area.value = 1 << 63
    for rgb565 in (False, True):
        dut.pack565.value = int(rgb565)
        values = list(samples(31)) + list(samples(63)) if rgb565 else list(samples(255))
        sent = received = 0
        stalled = None
        for _ in range(3000):
            dut.ready.value = int(rng.randrange(4) != 0)
            dut.covered.value = int(sent < len(values))
            dut.addr.value = 4 * sent
            if sent < len(values):
                n = int(values[sent] * (1 << 95))
                dut.weighted.value = sum(n << (97 * i) for i in range(4))
            await Timer(1, "ns")
            if stalled is not None:
                assert int(dut.valid.value) and int(dut.pixel.value) == stalled
            stalled = None
            if int(dut.valid.value):
                assert int(dut.pixel_addr.value) == received * 4
                f = fp32(values[received])
                if rgb565:
                    expected = int(31*f + 0.5) * 0x801 + int(63*f + 0.5) * 32
                else:
                    expected = int(255*f + 0.5) * 0x01010101
                assert int(dut.pixel.value) == expected, (received, values[received], f)
                if int(dut.ready.value):
                    received += 1
                else:
                    stalled = expected
            if int(dut.advance.value) and sent < len(values):
                sent += 1
            await FallingEdge(dut.clk)
            if received == len(values):
                assert int(dut.empty.value)
                break
        else:
            raise AssertionError("pipeline did not drain")
