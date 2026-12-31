"""The PS address filters must retire rejected requests, including WLAST."""
import cocotb
from tests.cp import cp_env as E
from tests.gfx2d.test_soc_2d import (
    fresh, h_axil_read, h_axil_write, expect_fault, submit_commands, submit_shader,
    ram_write, ram_read, wait_idle,
)


@cocotb.test()
async def test_rejected_bursts(dut):
    await fresh(dut)
    for op in ("ld.g r2, 0(r1)", "st.g 0(r1), r2"):
        # This physical model window must be reached via GPU addresses at 0x80000000.
        await submit_shader(dut, f"lui r1, 0x18000\n{op}\nexit", 3)
        await expect_fault(dut, E.CPERR_SM_FAULT)
        assert await h_axil_read(dut, E.MMIO_SM0_ERROR) == 9
        await h_axil_write(dut, E.MMIO_CP_RESET, 1)
        await wait_idle(dut)


@cocotb.test()
async def test_hp_ddr_window(dut):
    """Use PS addresses for host traffic and GPU addresses in the descriptor."""
    await fresh(dut)
    physical = 0x18000000
    # Cross a 4 KiB boundary on both the 32-bit A and 64-bit B channels.
    for i in range(0, 32, 4):
        await ram_write(dut, physical + 0xff0 + i, 0x02020202)
        await ram_write(dut, physical + 0x2ff0 + i, 0x03030303)
    await ram_write(dut, physical + 0x4000, 0xdeadbeef)

    def dispatch(b):
        words = [E.DDR_BASE + 0xff0, b, E.DDR_BASE + 0x4000,
                 0x10001, 32, 0, 0, 0x200] + [0]*6
        return submit_commands(dut, E.make_cmd(E.CMD_GEMM, words))

    # A PS physical address must not alias the GPU view. The window
    # completes both beats of the rejected read without touching HP1.
    await dispatch(physical + 0x2ff0)
    await expect_fault(dut, E.CPERR_ENGINE_FAULT)
    assert await h_axil_read(dut, E.MMIO_GEMM_ERROR) == 2
    assert int(dut.ctr_b_rd_bytes.value) == 0
    assert await ram_read(dut, physical + 0x4000) == 0xdeadbeef
    await h_axil_write(dut, E.MMIO_CP_RESET, 1)
    await wait_idle(dut)

    await dispatch(E.DDR_BASE + 0x2ff0)
    await wait_idle(dut)
    assert int(dut.ctr_b_rd_bytes.value) == 32
    assert await ram_read(dut, physical + 0x4000) == 32 * 2 * 3


@cocotb.test()
async def test_reject_after_legal_reads(dut):
    """A locally generated DECERR must wait behind earlier legal PS reads."""
    await fresh(dut)
    await submit_shader(dut, """
        wmov r1, wid
        slli r2, r1, 5
        lui r3, 0x1000a
        add r2, r2, r3
        addi r4, r0, 3
        setp.eq p1, r1, r4
        lui r4, 0x08000
        @p1 add r2, r2, r4
        ld.g r5, 0(r2)
        exit
    """, 4, warps=4)
    await expect_fault(dut, E.CPERR_SM_FAULT)
    assert await h_axil_read(dut, E.MMIO_SM0_ERROR) == 9
    assert int(dut.peak_a_reads.value) == 3


@cocotb.test()
async def test_gelu_row(dut):
    """Run TinyGPT's standalone FP32 GELU on one 512-element FFN row."""
    import math
    from pathlib import Path
    import struct
    import subprocess
    from cocotb.triggers import FallingEdge

    def bits(x):
        return struct.unpack("<I", struct.pack("<f", x))[0]

    source = Path(__file__).resolve().parents[3] / "sw/ai/sm/gelu.inc"
    kernel = subprocess.check_output(["cpp", "-P", "-x", "assembler-with-cpp", str(source)], text=True)
    await fresh(dut)
    base = 0x1000c000
    # Same arguments and constant layout as sw/ai/sm_forward.hpp.
    constants = [1, .5, 12582912, 1e-5, 127, .044715, .79788456,
                 1.4426950408889634, .693145751953125, 1.428606765330187e-6, -80,
                 1/5040, 1/720, 1/120, 1/24, 1/6]
    for i, arg in enumerate([base, 512, 4]):
        await ram_write(dut, E.CONST_BASE+4*i, arg)
    for i, value in enumerate(constants):
        await ram_write(dut, E.CONST_BASE+64+4*i, bits(value))
    inputs = [((i*73) % 512 - 256)/64 for i in range(512)]
    for i, x in enumerate(inputs):
        await ram_write(dut, base+4*i, bits(x))
    await submit_shader(dut, kernel, 5, warps=4)
    gpu = dut.dut.gpu
    for _ in range(8000):
        await FallingEdge(dut.clk)
        if int(gpu.cp_launch_valid.value) & 1:
            break
    else:
        raise AssertionError("GELU launch timeout")
    for cycles in range(1, 100001):
        await FallingEdge(dut.clk)
        if int(gpu.cp_sm_done.value) & 1:
            break
    else:
        raise AssertionError("GELU execution timeout")
    await wait_idle(dut)
    errors = []
    for i, x in enumerate(inputs):
        raw = await ram_read(dut, base+4*i)
        actual = struct.unpack("<f", struct.pack("<I", raw))[0]
        expected = .5*x*(1+math.tanh(.79788456*(x+.044715*x**3)))
        assert abs(actual - expected) < 2e-6, (i, x, actual, expected)
        errors.append(abs(actual - expected))
    dut._log.info("GELU 512: %d launch-to-done cycles, max absolute error %g",
                  cycles, max(errors))
