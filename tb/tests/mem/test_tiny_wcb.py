"""Exercise the sparse-store policy on the actual Tiny global memory path."""
import cocotb
from cocotb.triggers import Timer
from tests.mem.test_global_mem_axi import setup, tick, store, load, read_burst, drain_write


@cocotb.test()
async def test_sparse_merge_and_flush(dut):
    await setup(dut)
    line = 0x245
    for offset in range(4):
        await store(dut, line, 1 << offset, 10 * offset)
        assert dut.busy.value and not dut.m_awvalid.value
    await store(dut, line, 2, 100)
    await load(dut, line, 0x0f)
    assert dut.rsp_valid.value and not dut.m_arvalid.value
    expected = [0, 101, 22, 33]
    assert [int(dut.rsp_data[i].value) for i in range(4)] == expected
    dut.flush_req.value = 1
    await tick(dut)
    assert dut.m_awvalid.value and int(dut.m_awaddr.value) == line << 5
    dut.m_awready.value = 1
    await tick(dut)
    for i in range(8):
        assert not dut.flush_done.value
        assert dut.m_wvalid.value and bool(dut.m_wlast.value) == (i == 7)
        assert int(dut.m_wstrb.value) == (15 if i < 4 else 0)
        if i < 4:
            assert int(dut.m_wdata.value) == expected[i]
        await tick(dut)
    await tick(dut, 10)
    assert not dut.flush_done.value and dut.m_bready.value
    dut.m_bvalid.value = 1
    await tick(dut)
    assert dut.flush_done.value and not dut.busy.value


@cocotb.test()
async def test_full_and_forward(dut):
    """Fill all eight slots behind stalled AW, then overlay two generations."""
    await setup(dut)
    line = 0x200
    await store(dut, line, 1, 42)
    for _ in range(18):
        if dut.m_awvalid.value:
            break
        await tick(dut)
    assert dut.m_awvalid.value
    for offset in range(8):
        await store(dut, line + offset, 2, 100 + offset)
    dut.wr_line.value = line + 8
    await Timer(1, "ns")
    assert not dut.wr_ready.value
    await store(dut, line, 4, 200)
    await load(dut, line, 7)
    assert dut.rsp_valid.value and not dut.m_arvalid.value
    assert [int(dut.rsp_data[i].value) for i in range(3)] == [42, 101, 202]
    await load(dut, line, 15)
    assert dut.m_arvalid.value
    dut.flush_req.value = 1
    for _ in range(9):
        assert not dut.flush_done.value
        await drain_write(dut)
        if not dut.flush_done.value:
            await tick(dut)
    assert dut.flush_done.value
    await read_burst(dut, line)
    assert [int(dut.rsp_data[i].value) for i in range(4)] == [42, 101, 202, 0xdd03]


@cocotb.test()
async def test_gather_deadline(dut):
    """Updates cannot extend the deadline or overwrite a departing line."""
    await setup(dut)
    line = 0x550
    await store(dut, line, 0x01, 0)
    for value in range(1, 16):
        await store(dut, line, 0x01, value)
        assert not dut.m_awvalid.value
    # The old line departs on this edge. The same-address store needs
    # a fresh entry and takes priority over the older AXI value on read.
    await store(dut, line, 0xff, 16)
    assert dut.m_awvalid.value and int(dut.m_awaddr.value) == line << 5
    await load(dut, line, 0xff)
    assert dut.rsp_valid.value and not dut.m_arvalid.value
    assert [int(dut.rsp_data[i].value) for i in range(8)] == list(range(16, 24))
    await drain_write(dut)
    # A full line bypasses the timer even without an explicit flush.
    await tick(dut)
    assert dut.m_awvalid.value and int(dut.m_awaddr.value) == line << 5
    await drain_write(dut)
    assert not dut.busy.value


@cocotb.test()
async def test_ordered_read_queue(dut):
    """A partial snapshot survives later ARs. No hit can pass an older miss."""
    await setup(dut)
    line = 0x800
    await store(dut, line, 0x09, 0x1230)
    for i in range(4):
        dut.m_arready.value = 0
        dut.rd_line.value = line + i
        dut.rd_wen.value = 0xff
        await Timer(1, "ns")
        await load(dut, line+i, 0xff)
        for _ in range(3):
            assert dut.m_arvalid.value and int(dut.m_araddr.value) == (line + i) << 5
            assert not dut.rd_ready.value
            await tick(dut)
        dut.m_arready.value = 1
        await tick(dut)
    assert not dut.rd_ready.value
    dut.rd_valid.value = 1
    dut.rd_line.value = line
    dut.rd_wen.value = 9
    for i in range(4):
        assert not dut.rd_ready.value
        await read_burst(dut, line+i, bad_beat=2 if i == 1 else None)
        expected = [0xdd00 + j for j in range(8)]
        if i == 0:
            expected[0], expected[3] = 0x1230, 0x1233
        assert [int(dut.rsp_data[j].value) for j in range(8)] == expected
    assert dut.rd_ready.value
    await tick(dut)
    dut.rd_valid.value = 0
    assert dut.rsp_valid.value and not dut.rsp_err.value and not dut.m_arvalid.value
    assert int(dut.rsp_line.value) == line
    assert int(dut.rsp_data[3].value) == 0x1233
    await drain_write(dut)
    assert not dut.busy.value
