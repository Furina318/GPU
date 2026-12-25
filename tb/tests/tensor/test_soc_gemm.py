"""Exercise the actual CP, GEMM, AXI fabric and shared RAM, including recovery."""
import cocotb

from tests.cp import cp_env as E
from tests.gfx2d.test_soc_2d import (
    REG_FB_WIDTH, REG_FB_HEIGHT, REG_FB_FORMAT, SOC_BLIT_SRC, SOC_BLIT_DST,
    expect_fault, fresh, h_axil_read as read, h_axil_write as write,
    ram_read, ram_write, submit_commands, submit_shader, wait_idle,
)

A, B, C = 0x10000000, 0x10000010, 0x10000020
SEM = E.SEM_BASE + 4*7
IRQ_DONE = 1 << 4


def gemm(a=A, b=B, c=C, *, flags=0, wait=E.SEM_NONE, extra=None):
    args = [a, b, c, 0x10001, 1, 0, 0, flags << 8, 0, 0, 0, 0, 0, 0]
    if extra:
        index, value = extra
        args[index-2] = value
    return E.make_cmd(E.CMD_GEMM, args, signal_id=7, wait_id=wait)


async def init(dut):
    await fresh(dut)
    for addr, value in [(A, 3), (B, 5), (C, 0xdeadbeef), (SEM, 0)]:
        await ram_write(dut, addr, value)
    await write(dut, E.MMIO_IRQ_ENABLE, IRQ_DONE)


async def successful(dut):
    await submit_commands(dut, gemm())
    await wait_idle(dut)
    assert await ram_read(dut, C) == 15
    assert await ram_read(dut, SEM) == 1
    assert await read(dut, E.MMIO_GEMM_STATUS) == 2
    assert await read(dut, E.MMIO_GEMM_ERROR) == 0
    assert await read(dut, E.MMIO_IRQ_STATUS) & IRQ_DONE
    assert await read(dut, E.MMIO_2D_STATUS) == 0
    assert await read(dut, E.MMIO_2D_ERROR) == 0


@cocotb.test()
async def test_writeback_and_accumulate(dut):
    await init(dut)
    await successful(dut)
    assert int(dut.irq.value)
    await ram_write(dut, A, 0x80)
    await ram_write(dut, B, 0x7f)
    await submit_commands(dut, gemm(flags=3) + gemm(flags=1))
    await wait_idle(dut)
    assert await ram_read(dut, C) == (15 - 2*128*127) & 0xffffffff
    assert await ram_read(dut, SEM) == 3
    assert await read(dut, E.MMIO_GEMM_STATUS) == 2


@cocotb.test()
async def test_gemm_ring_wrap(dut):
    """Retire each line before advancing TAIL, as in joint TinyGPT generation."""
    await init(dut)
    count = E.QUEUE_SIZE // 64
    for index in range(count + 1):
        addr = E.QUEUE_BASE + (index % count) * 64
        tail = E.QUEUE_BASE + ((index+1) % count) * 64
        # On the next lap overwrite the first descriptor with a different op.
        for i, word in enumerate(gemm(flags=int(index != 0))):
            await ram_write(dut, addr + 4*i, word)
        await write(dut, E.MMIO_CMD_TAIL, tail)
        await write(dut, E.MMIO_DOORBELL, 1)
        await wait_idle(dut)
        assert await read(dut, E.MMIO_CMD_HEAD) == tail
        assert await ram_read(dut, SEM) == index+1
        assert await ram_read(dut, C) == (index+1)*15


@cocotb.test()
async def test_fault_isolation_and_retry(dut):
    await init(dut)
    # Local RAM covers 16 MiB above DDR_BASE. The next word returns DECERR.
    outside = E.DDR_BASE + 0x01000000
    for desc, error in [(gemm(a=outside), 2), (gemm(b=outside), 2),
                        (gemm(a=outside-16, flags=2, extra=(6, 32)), 2),
                        (gemm(b=outside, flags=2, extra=(6, 8)), 2),
                        (gemm(c=outside), 3), (gemm(extra=(10, 1)), 1),
                        (gemm(extra=(11, 1)), 1), (gemm(extra=(12, 1)), 1)]:
        await submit_commands(dut, desc)
        await expect_fault(dut, E.CPERR_ENGINE_FAULT)
        assert await read(dut, E.MMIO_GEMM_STATUS) == 4
        assert not await read(dut, E.MMIO_IRQ_STATUS) & IRQ_DONE
        assert await ram_read(dut, SEM) == 0
        assert await ram_read(dut, C) == 0xdeadbeef
        await write(dut, E.MMIO_2D_ERROR, 1)
        assert await read(dut, E.MMIO_GEMM_ERROR) == error
        await write(dut, E.MMIO_GEMM_ERROR, 1)
        assert await read(dut, E.MMIO_GEMM_STATUS) == 0
        assert await read(dut, E.MMIO_GEMM_ERROR) == 0
        assert await read(dut, E.MMIO_CP_ERROR) == E.CPERR_ENGINE_FAULT
        await write(dut, E.MMIO_CP_RESET, 1)
        await wait_idle(dut)
    await successful(dut)


@cocotb.test()
async def test_descriptor_rejected_before_dispatch(dut):
    await init(dut)
    for index, value in [(2, A+4), (5, 0), (6, 4097), (9, 0x400),
                         (10, 0x10000), (12, 0x100), (13, 1), (14, 1), (15, 1)]:
        await submit_commands(dut, gemm(extra=(index, value)))
        await expect_fault(dut, E.CPERR_CMD)
        assert await read(dut, E.MMIO_GEMM_STATUS) == 0
        assert await ram_read(dut, SEM) == 0
        await write(dut, E.MMIO_CP_RESET, 1)
        await wait_idle(dut)


@cocotb.test()
async def test_reset_busy_gemm(dut):
    await init(dut)
    await submit_commands(dut, gemm(extra=(6, 4096)))
    for _ in range(100):
        if await read(dut, E.MMIO_GEMM_STATUS) == 1:
            break
    else:
        raise AssertionError("GEMM never busy")
    await write(dut, E.MMIO_CP_RESET, 1)
    await wait_idle(dut)
    assert await ram_read(dut, SEM) == 0
    assert await ram_read(dut, C) == 0xdeadbeef
    assert await read(dut, E.MMIO_GEMM_STATUS) == 0
    await successful(dut)


@cocotb.test()
async def test_sm_gemm_sm(dut):
    await init(dut)
    await submit_shader(dut, """
        lui r1, 0x10000
        addi r2, r0, -6
        st.g 0(r1), r2
        exit
    """, 6)
    fence = E.make_cmd(E.CMD_FENCE, []) + E.make_cmd(E.CMD_NOP, [], length=14)
    await submit_commands(dut, fence + gemm(wait=6) + fence)
    await wait_idle(dut)
    assert await ram_read(dut, SEM) == 1
    await submit_shader(dut, """
        lui r1, 0x10000
        ld.g r2, 32(r1)
        addi r2, r2, 1
        st.g 64(r1), r2
        exit
    """, 8)
    await wait_idle(dut)
    assert await ram_read(dut, A+64) == (-29 & 0xffffffff)


@cocotb.test()
async def test_gemv_weight_port_and_completion(dut):
    """Read two B tiles, overlap writes on A, publish the last C before SEM."""
    await init(dut)
    a, b, c = E.DDR_BASE, E.DDR_BASE + 0x1000, E.DDR_BASE + 0x4000
    for offset in range(0, 32, 4):
        await ram_write(dut, a+offset, 0x01010101)
        for j in range(16):
            await ram_write(dut, b+j*32+offset, (j+1)*0x01010101)
    before = int(dut.ctr_b_rd_bytes.value)
    payload = [a, b, c, 0x100001, 32, 0, 0, 0x200] + [0]*6
    await submit_commands(dut, E.make_cmd(E.CMD_GEMM, payload, signal_id=7))
    await wait_idle(dut)
    assert await ram_read(dut, SEM) == 1
    assert int(dut.ctr_b_rd_bytes.value)-before == 16*32
    for j in range(16):
        assert await ram_read(dut, c+4*j) == (j+1)*32

    # Repeat with a pending 2D copy. Both engines should make progress on
    # B without either one accepting a beat from the other reader.
    pixels = [0x13570000 + i for i in range(16*16)]
    for i, pixel in enumerate(pixels):
        await ram_write(dut, SOC_BLIT_SRC+4*i, pixel)
    for j in range(16):
        await ram_write(dut, c+4*j, 0)
    await write(dut, E.MMIO_FB_BASE, SOC_BLIT_DST)
    commands = []
    for reg, value in ((REG_FB_WIDTH, 16), (REG_FB_HEIGHT, 16), (REG_FB_FORMAT, 0)):
        commands += E.make_cmd(E.CMD_2D_SET_REG, [reg, value])
    commands += E.make_cmd(E.CMD_2D_BLIT,
                           [SOC_BLIT_SRC, SOC_BLIT_DST, 0, 0, 0x100010, 0, 0],
                           flags=E.CFLAG_ASYNC_2D, signal_id=2)
    commands += E.make_cmd(E.CMD_GEMM, payload, signal_id=7)
    before = int(dut.ctr_b_rd_bytes.value)
    await submit_commands(dut, commands)
    for _ in range(300):
        if await read(dut, E.MMIO_GEMM_STATUS) & 1:
            assert await read(dut, E.MMIO_2D_STATUS) & 1
            break
    else:
        raise AssertionError("GEMV did not start during BLIT")
    await wait_idle(dut)
    assert await ram_read(dut, SEM) == 2
    assert await ram_read(dut, E.SEM_BASE + 4*2) == 1
    assert int(dut.ctr_b_rd_bytes.value)-before == 16*32 + 4*len(pixels)
    for j in range(16):
        assert await ram_read(dut, c+4*j) == (j+1)*32
    for i, pixel in enumerate(pixels):
        assert await ram_read(dut, SOC_BLIT_DST+4*i) == pixel
