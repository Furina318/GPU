"""Directed tests for the register file, shared stack and banked LSU."""
import cocotb
from tests.core.test_core import fresh, tick, GMem, run_kernel


@cocotb.test()
async def test_three_operand_banks(dut):
    """Each warp reads its own r31 on all three ports, including after relaunch."""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    for seed in (13, 0):
        mem = GMem()
        init = f"addi r31, r0, {seed}" if seed else ""
        done, err, _ = await run_kernel(dut, f"""
            tmov r1, tid
            wmov r2, wid
            slli r3, r2, 3
            add r3, r3, r1
            {init}
            imad r31, r3, r3, r31
            imad r31, r31, r31, r31
            addi r0, r31, 1
            add r31, r31, r0
            slli r3, r3, 2
            lui r4, 0x10000
            add r3, r3, r4
            st.g 0(r3), r31
            exit
        """, num_warps=4, gmem=mem)
        assert (done, err) == (1, 0)
        for i in range(32):
            x = i*i + seed
            assert mem.mem[0x10000000 + 4*i] == x*x + x


@cocotb.test()
async def test_common_reconvergence_pc(dut):
    """Two frames with one join PC, all four warp contexts resident."""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    mem = GMem()
    done, err, _ = await run_kernel(dut, """
        tmov r1, tid
        wmov r2, wid
        slli r2, r2, 3
        add r3, r2, r1
        slli r3, r3, 2
        lui r4, 0x10000
        add r3, r3, r4
        addi r5, r0, 4
        setp.ltu p1, r1, r5
        @p1 br.simt low, join
        addi r6, r0, 10
        j join
low:
        addi r5, r0, 2
        setp.ltu p2, r1, r5
        @p2 br.simt first, join
        addi r6, r0, 20
        j join
first:
        addi r6, r0, 30
join:
        bar.sync
        st.g 0(r3), r6
        exit
    """, num_warps=4, gmem=mem)
    assert (done, err) == (1, 0)
    assert [mem.peek(0x10000000 + i*4) for i in range(32)] == [30, 30, 20, 20, 10, 10, 10, 10]*4


@cocotb.test()
async def test_shared_priority_and_reset(dut):
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    for write, expected in ((True, 17), (False, 17), (False, 0)):
        if not expected:
            dut.rst.value = 1
            await tick(dut, 3)
            dut.rst.value = 0
        mem = GMem()
        prefix = "tmov r2, tid\naddi r2, r2, 17\nst.s 0(r1), r2\n" if write else ""
        src = "lui r1, 4\naddi r1, r1, -4\n" + prefix + """
            ld.s r3, 0(r1)
            tmov r4, tid
            slli r4, r4, 2
            lui r5, 0x10000
            add r4, r4, r5
            st.g 0(r4), r3
            exit
        """
        assert (await run_kernel(dut, src, gmem=mem))[:2] == (1, 0)
        assert [mem.peek(0x10000000 + i*4) for i in range(8)] == [expected]*8


@cocotb.test()
async def test_no_partial_store_on_last_lane_fault(dut):
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    mem = GMem()
    done, err, _ = await run_kernel(dut, """
        tmov r1, tid
        lui r2, 0x10000
        addi r3, r0, 7
        setp.eq p1, r1, r3
        @p1 addi r2, r2, 1
        st.g 0(r2), r1
        exit
    """, gmem=mem)
    assert (done, err) == (0, 3)
    assert not mem.writes


@cocotb.test()
async def test_progress_during_divide(dut):
    """Warp 1 must reach its own store before warp 0 finishes dividing."""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    mem = GMem()
    done, err, _ = await run_kernel(dut, """
        wmov r1, wid
        setp.eq p1, r1, r0
        addi r2, r0, 99
        addi r3, r0, 3
        @p1 divu r2, r2, r3
        slli r4, r1, 5
        lui r5, 0x10000
        add r4, r4, r5
        st.g 0(r4), r2
        exit
    """, num_warps=2, gmem=mem)
    assert (done, err) == (1, 0)
    assert mem.writes == [(0x10000020 >> 5, 1), (0x10000000 >> 5, 1)]
    assert mem.peek(0x10000020) == 99 and mem.peek(0x10000000) == 33


@cocotb.test()
async def test_shared_bank_conflict(dut):
    """All eight lanes address distinct rows in one bank, then read in reverse."""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    mem = GMem()
    done, err, _ = await run_kernel(dut, """
        tmov r1, tid
        slli r2, r1, 5
        addi r3, r1, 100
        st.s 0(r2), r3
        addi r4, r0, 224
        sub r4, r4, r2
        ld.s r5, 0(r4)
        lui r6, 0x10000
        slli r1, r1, 2
        add r6, r6, r1
        st.g 0(r6), r5
        exit
    """, gmem=mem)
    assert (done, err) == (1, 0)
    assert [mem.peek(0x10000000 + 4*i) for i in range(8)] == list(range(107, 99, -1))


@cocotb.test()
async def test_warp_writeback_collisions(dut):
    """A stalled global read overlaps multiply, FP and dependent ALU traffic."""
    from cocotb.triggers import FallingEdge, RisingEdge

    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    mem = GMem()
    base = 0x10000000
    for i in range(8):
        mem.poke(base + 4*i, 1000+i)

    async def delay_read():
        dut.gmem_rd_ready.value = 0
        while not dut.gmem_rd_valid.value:
            await FallingEdge(dut.clk)
        for _ in range(100):
            assert dut.gmem_rd_valid.value
            assert int(dut.gmem_rd_line.value) == base >> 5
            await FallingEdge(dut.clk)
        # Only warp 0 loads. Another warp must have completed arithmetic
        # and queued its store while that read was blocked.
        assert int(dut.u_lsu.queued.value) == 0xe
        await RisingEdge(dut.clk)
        dut.gmem_rd_ready.value = 1

    delayed = cocotb.start_soon(delay_read())
    done, err, _ = await run_kernel(dut, """
        tmov r1, tid
        wmov r2, wid
        slli r3, r1, 2
        lui r4, 0x10000
        add r3, r3, r4
        addi r5, r1, 1
        addi r6, r0, 1
        addi r7, r0, 2
        setp.eq p1, r2, r0
        setp.eq p2, r2, r6
        setp.eq p3, r2, r7
        @!p1 br.simt compute, compute
        ld.g r5, 0(r3)
compute:
        @p2 i2f r5, r5
        @p3 mul r5, r5, r5
        @p2 fadd r5, r5, r5
        @p2 f2i r5, r5
        slli r8, r2, 5
        add r3, r3, r8
        addi r5, r5, 7
        st.g 128(r3), r5
        exit
    """, num_warps=4, gmem=mem)
    assert (done, err) == (1, 0)
    assert delayed.done()
    await delayed
    for i in range(32):
        warp, lane = divmod(i, 8)
        x = lane+1
        assert mem.peek(base+128+4*i) == [1000+lane, 2*x, x*x, x][warp] + 7
