"""8x8 GEMM with byte-addressable RAM and independently stalled AXI channels."""
import random
import struct

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, Timer


@cocotb.test()
async def test_layout_stride_and_stalls(dut):
    rng = random.Random(42)
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    for name in ("cmd_valid", "cmd_wvalid", "cmd_wlast", "err_clr", "m_arready",
                 "m_rvalid", "m_awready", "m_wready", "m_bvalid", "m_rresp", "m_bresp"):
        getattr(dut, name).value = 0
    dut.m_rlast.value = 1
    dut.rst.value = 1
    await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.rst.value = 0
    # Row zero crosses a 4 KiB boundary for long K. Odd strides exercise
    # all lane offsets and both layout variants, across tile boundaries.
    a, c = 0xff0, 0xa000
    cases = [(3, 5, 7, f, 2) for f in range(4)] + [
        (9, 11, 13, 0, 2), (11, 9, 17, 3, 2), (8, 16, 32, 2, 0),
        (1, 16, 8, 2, 0), (1, 24, 128, 2, 0), (1, 16, 512, 2, 0),
        (1, 11, 24, 3, 0), (1, 8, 128, 2, 0), (1, 9, 520, 3, 0),
        (1, 8, 128, 2, 1), (1, 9, 17, 3, 1), (1, 7, 32, 3, 4),
        (1, 8, 8, 2, 0), (1, 8, 32, 0, 0), (8, 8, 124, 2, 0),
        (1, 16, 128, 3, 0), (1, 17, 512, 2, 0), (1, 8, 24, 2, 4),
        (9, 9, 520, 3, 0), (3, 7, 128, 2, 8), (3, 8, 128, 2, 4),
        (2, 8, 128, 2, 0), (3, 8, 124, 2, 4), (2, 3, 513, 1, 2), (2, 9, 517, 3, 3), (1, 1, 4096, 2, 0),
    ]
    for m, n, k, flags, padding in cases:
        # Split the first pair of beats of the streamed eighth row at 4 KiB.
        b = 0x4000 - 7*k - 4 if (m, n, k) == (1, 16, 128) else 0x3ff0
        if (m, n, k) == (2, 8, 128):
            b += 4
        transpose = bool(flags & 2)
        lda, ldb, ldc = k+padding, (k if transpose else n)+padding, n+1
        memory = bytearray([0xa5]*0xb000)
        x = [[rng.randint(-128, 127) for _ in range(k)] for _ in range(m)]
        w = [[rng.randint(-128, 127) for _ in range(k)] for _ in range(n)]
        x[0][0] = w[0][0] = -128
        for i in range(m):
            for j in range(k):
                memory[a+i*lda+j] = x[i][j] & 255
        for i in range(n):
            for j in range(k):
                memory[b+(i*ldb+j if transpose else j*ldb+i)] = w[i][j] & 255
        expected = memory.copy()
        for i in range(m):
            for j in range(n):
                offset = c + 4*(i*ldc+j)
                old = struct.unpack_from("<I", memory, offset)[0] if flags & 1 else 0
                dot = sum(u*v for u, v in zip(x[i], w[j]))
                struct.pack_into("<I", expected, offset, (old+dot) & 0xffffffff)

        assert dut.cmd_ready.value
        dut.cmd_valid.value = 1
        await FallingEdge(dut.clk)
        dut.cmd_valid.value = 0
        assert int(dut.status.value) == 1
        payload = [a, b, c, n << 16 | m, k, ldb << 16 | lda, ldc, flags << 8] + [0]*6
        for index, word in enumerate(payload):
            for _ in range(rng.randrange(3)):
                dut.cmd_wvalid.value = 0
                await FallingEdge(dut.clk)
            dut.cmd_wdata.value = word
            dut.cmd_wvalid.value = 1
            dut.cmd_wlast.value = index == 13
            assert dut.cmd_ready.value
            await FallingEdge(dut.clk)
        dut.cmd_wvalid.value = dut.cmd_wlast.value = 0

        rd = aw = data = None
        writes = b_delay = 0
        stalled = {}
        reads = beats = 0
        width = 4
        for _ in range(80000):
            assert int(dut.status.value) == 1 and not dut.cmd_ready.value
            for signal in ("m_arready", "m_awready", "m_wready"):
                getattr(dut, signal).value = rng.randrange(2)
            dut.m_rvalid.value = int(rd is not None and rng.randrange(2))
            if rd is not None:
                dut.m_rlast.value = int(beats == 1)
                dut.m_rdata.value = struct.unpack_from("<Q" if width == 8 else "<I", memory, rd)[0]
            responding = aw is not None and data is not None
            dut.m_bvalid.value = int(responding and b_delay == 0)
            if responding and b_delay:
                b_delay -= 1
            await Timer(1, "ns")
            for ch, payload_name in (("ar", "araddr"), ("aw", "awaddr"), ("w", "wdata")):
                valid = int(getattr(dut, f"m_{ch}valid").value)
                ready = int(getattr(dut, f"m_{ch}ready").value)
                value = int(getattr(dut, f"m_{payload_name}").value)
                if ch == "ar":
                    value = (value, int(dut.m_arlen.value), int(dut.m_arwide.value))
                if ch in stalled:
                    assert valid and stalled[ch] == value
                if valid and not ready:
                    stalled[ch] = value
                elif valid:
                    stalled.pop(ch, None)
                    if ch == "ar":
                        assert rd is None
                        rd, length, wide = value
                        width = 8 if wide else 4
                        beats = length + 1
                        assert rd % width == 0 and (rd % 4096) + width*beats <= 4096
                        weight = transpose and b <= rd < b+n*ldb
                        if weight and k <= 512:
                            assert wide == (b % 8 == ldb % 8 == k % 8 == 0)
                        if wide:
                            assert weight and ldb % 8 == 0
                        reads += beats * (width//4)
                    elif ch == "aw":
                        assert aw is None and value % 4 == 0
                        aw = value
                    else:
                        assert data is None
                        data = value
            if dut.m_rvalid.value and dut.m_rready.value:
                beats -= 1
                rd = rd + width if beats else None
            if not responding and aw is not None and data is not None:
                b_delay = 23 if writes == m*n-1 else rng.randrange(5)
            if dut.m_bvalid.value and dut.m_bready.value:
                struct.pack_into("<I", memory, aw, data)
                aw = data = None
                writes += 1
            await FallingEdge(dut.clk)
            if writes == m*n:
                break
        assert writes == m*n and int(dut.status.value) == 2 and not dut.error.value
        assert memory == expected, (m,n,k,flags)
        if transpose and not padding:
            # A is fetched once per row, B once per 8-row tile.
            expected_reads = k * (m * ((n+7)//8 if k>512 else 1) + n*((m+7)//8))//4
            if flags & 1:
                expected_reads += m*n  # C_ACCUM reads each output once.
            assert reads == expected_reads, (reads, expected_reads)
        dut.m_bvalid.value = 0

    # A response error in the middle must not release BUSY before RLAST.
    dut.cmd_valid.value = 1
    await FallingEdge(dut.clk)
    dut.cmd_valid.value = 0
    for index, word in enumerate([a, b, c, 0x10001, 16, 0, 0, 0x200] + [0]*6):
        dut.cmd_wvalid.value = 1
        dut.cmd_wdata.value = word
        dut.cmd_wlast.value = index == 13
        await FallingEdge(dut.clk)
    dut.cmd_wvalid.value = dut.cmd_wlast.value = 0
    dut.m_arready.value = 1
    for _ in range(12):
        if dut.m_arvalid.value:
            break
        await FallingEdge(dut.clk)
    assert dut.m_arvalid.value and int(dut.m_arlen.value) == 3
    await FallingEdge(dut.clk)
    for beat in range(4):
        assert int(dut.status.value) == 1 and dut.m_rready.value
        dut.m_rvalid.value = 1
        dut.m_rresp.value = 2 if beat == 1 else 0
        dut.m_rlast.value = beat == 3
        await FallingEdge(dut.clk)
    assert int(dut.status.value) == 4 and int(dut.error.value) == 2

    # Fail after the first vector has issued directly from the B burst.
    # Drain the outstanding response without exposing partial sums to C.
    dut.m_rvalid.value = 0
    dut.cmd_valid.value = 1
    await FallingEdge(dut.clk)
    dut.cmd_valid.value = 0
    for index, word in enumerate([0x1000, 0x2000, c, 0x80001, 16, 0, 0, 0x200] + [0]*6):
        dut.cmd_wvalid.value = 1
        dut.cmd_wdata.value = word
        dut.cmd_wlast.value = index == 13
        await FallingEdge(dut.clk)
    dut.cmd_wvalid.value = dut.cmd_wlast.value = 0
    for address, length in ((0x1000, 4), (0x2000, 16)):
        for _ in range(12):
            if dut.m_arvalid.value:
                break
            await FallingEdge(dut.clk)
        assert dut.m_arvalid.value and int(dut.m_araddr.value) == address
        assert int(dut.m_arlen.value) == length-1
        await FallingEdge(dut.clk)
        for beat in range(length):
            assert int(dut.status.value) == 1 and dut.m_rready.value
            assert not dut.m_awvalid.value and not dut.m_wvalid.value
            dut.m_rvalid.value = 1
            dut.m_rresp.value = 2 if beat == 14 else 0
            dut.m_rlast.value = beat == length-1
            await FallingEdge(dut.clk)
        dut.m_rvalid.value = 0
    assert int(dut.status.value) == 4 and int(dut.error.value) == 2
    assert not dut.m_awvalid.value and not dut.m_wvalid.value


@cocotb.test()
async def test_gemv_concurrent_faults(dut):
    """A failure on either port must retire the other outstanding transaction."""
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    for fail_write in (False, True):
        for name in ("cmd_valid", "cmd_wvalid", "cmd_wlast", "err_clr", "m_rvalid",
                     "m_rresp", "m_rlast", "m_bvalid", "m_bresp"):
            getattr(dut, name).value = 0
        dut.rst.value = 1
        dut.m_awready.value = dut.m_wready.value = dut.m_arready.value = 1
        dut.m_rdata.value = 0x0101010101010101
        await FallingEdge(dut.clk)
        await FallingEdge(dut.clk)
        dut.rst.value = 0
        dut.cmd_valid.value = 1
        await FallingEdge(dut.clk)
        dut.cmd_valid.value = 0
        payload = [0x1000, 0x2000, 0xa000, 0x100001, 128, 0, 0, 0x200] + [0]*6
        for i, word in enumerate(payload):
            dut.cmd_wdata.value = word
            dut.cmd_wvalid.value = 1
            dut.cmd_wlast.value = i == 13
            await FallingEdge(dut.clk)
        dut.cmd_wvalid.value = dut.cmd_wlast.value = 0
        beats = bursts = writes = 0
        pending = overlap = False
        for _ in range(800):
            dut.m_rvalid.value = int(beats > 0)
            dut.m_rlast.value = int(beats == 1)
            dut.m_rresp.value = 2 if not fail_write and bursts == 3 and beats == 8 else 0
            # In the read fault case hold the first write response past RLAST.
            release = bursts == 3 and (beats == 100 if fail_write else beats == 0)
            dut.m_bvalid.value = int(pending and release)
            dut.m_bresp.value = 2 if fail_write else 0
            await Timer(1, "ns")
            if dut.m_arvalid.value:
                assert not beats
                bursts += 1
                beats = int(dut.m_arlen.value)+1
                assert beats == (32 if bursts == 1 else 128)
            elif beats and dut.m_rready.value:
                overlap |= pending
                beats -= 1
            if dut.m_awvalid.value:
                assert dut.m_wvalid.value and not pending
                assert int(dut.m_awaddr.value) == 0xa000 + 4*writes
                assert int(dut.m_wdata.value) == 128
                pending = True
            if dut.m_bvalid.value and dut.m_bready.value:
                pending = False
                writes += 1
            await FallingEdge(dut.clk)
            if int(dut.status.value) != 1:
                break
        assert overlap and not pending and not beats and bursts == 3
        assert writes == (1 if fail_write else 8)
        assert int(dut.status.value) == 4 and int(dut.error.value) == (3 if fail_write else 2)
