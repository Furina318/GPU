"""core(SM 顶层)的端到端用例: 把内核镜像装进指令 SRAM, LAUNCH, 观察全局内存写入。"""

import sys
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

from harness.lib.tb import Scoreboard

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sw"))
from assembly import HW, assemble  # noqa: E402

LINE_WORDS = 8
WARPS = 4
LANES = 8


def fresh(dut):
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    dut.rst.value = 1
    dut.launch.value = 0
    dut.err_clr.value = 0
    dut.gmem_wr_err.value = 0
    dut.warp_base.value = 0
    dut.launch_pc.value = 0
    dut.launch_warps.value = 1
    dut.launch_flags.value = 0
    dut.sram_load_en.value = 0
    dut.sram_load_bank.value = 0
    dut.fetch_bank.value = 0
    dut.sram_load_addr.value = 0
    dut.sram_load_data.value = 0
    dut.sram_load_last.value = 0
    dut.gmem_rd_ready.value = 1
    dut.gmem_rsp_valid.value = 0
    dut.gmem_rsp_line.value = 0
    for w in range(LANES):
        dut.gmem_rsp_data[w].value = 0
    dut.gmem_rsp_err.value = 0
    dut.gmem_wr_ready.value = 1
    dut.flush_done.value = 0


async def tick(dut, n=1):
    for _ in range(n):
        await RisingEdge(dut.clk)
        await FallingEdge(dut.clk)


async def load_image(dut, img: bytes):
    words = [int.from_bytes(img[i:i + 4], "little") for i in range(0, len(img), 4)]
    for i, w in enumerate(words):
        dut.sram_load_en.value = 1
        dut.sram_load_addr.value = i
        dut.sram_load_data.value = w
        dut.sram_load_last.value = 1 if i == len(words) - 1 else 0
        await RisingEdge(dut.clk)
        await FallingEdge(dut.clk)
        if int(dut.sram_load_done.value):
            break
    dut.sram_load_en.value = 0
    dut.sram_load_last.value = 0


class GMem:
    """简易全局内存: 每 32B 一行, 读回按行, 写按 (line, wen) 落盘。"""

    def __init__(self):
        self.mem = {}
        self.reqs = []
        self.writes = []

    def poke(self, addr, val):
        self.mem[addr & 0xFFFF_FFFF] = val & 0xFFFF_FFFF

    def peek(self, addr):
        return self.mem.get(addr & 0xFFFF_FFFF, 0)

    async def serve(self, dut, max_cycles=20000):
        # 读延迟: 请求被接受的下一拍才回数据(与 global_mem/axi_ram_model 的时序一致;
        # 若在握手当拍就举 rsp_valid, 调度器的 gm_busy 还没置起, 响应会被丢掉)。
        pend = None
        hold = 0
        fl_cnt = None
        for _ in range(max_cycles):
            await FallingEdge(dut.clk)
            # --- 冲刷(WCB 排空): 2 拍后回 done ---
            if fl_cnt is None:
                dut.flush_done.value = 0
                if int(dut.flush_req.value):
                    fl_cnt = 2
            else:
                fl_cnt -= 1
                if fl_cnt == 0:
                    dut.flush_done.value = 1
                    fl_cnt = None
            # --- 先按状态驱动本拍输出 ---
            if pend is not None:
                line = pend
                base = line << 5
                for w in range(LINE_WORDS):
                    dut.gmem_rsp_data[w].value = self.peek(base + 4 * w)
                dut.gmem_rsp_line.value = line
                dut.gmem_rsp_valid.value = 1
                dut.gmem_rsp_err.value = 0
                hold = 1
                pend = None
            elif hold > 0:
                hold -= 1
                if hold == 0:
                    dut.gmem_rsp_valid.value = 0
            # --- 再用本拍主口信号更新状态 ---
            if int(dut.gmem_rd_valid.value) and int(dut.gmem_rd_ready.value):
                line = int(dut.gmem_rd_line.value)
                self.reqs.append(line)
                pend = line
            # 写: 收下即落盘
            if int(dut.gmem_wr_valid.value) and int(dut.gmem_wr_ready.value):
                line = int(dut.gmem_wr_line.value)
                wen = int(dut.gmem_wr_wen.value)
                for w in range(LINE_WORDS):
                    if (wen >> w) & 1:
                        self.mem[(line << 5) + 4 * w] = int(dut.gmem_wr_wdata[w].value)
                self.writes.append((line, wen))

            if int(dut.sm_done.value):
                dut.gmem_rsp_valid.value = 0
                return
        dummy = 0


#: 最近一次 run_kernel 的拍数(给性能用例用; 不改变既有调用签名)。
LAST_CYCLES = 0


async def run_kernel(dut, src, num_warps=1, max_cycles=20000, gmem=None):
    global LAST_CYCLES
    img = assemble(src).image()
    entry = int.from_bytes(img[4:8], "little")          # 头 word1 = 入口偏移
    await load_image(dut, img)
    await tick(dut, 2)
    server = cocotb.start_soon((gmem or GMem()).serve(dut, max_cycles))
    dut.launch_warps.value = num_warps
    dut.launch_pc.value = entry
    dut.launch.value = 1
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.launch.value = 0
    cycles = 0
    for _ in range(max_cycles):
        await RisingEdge(dut.clk)
        await FallingEdge(dut.clk)
        cycles += 1
        if int(dut.sm_done.value) or int(dut.sm_error.value) != 0:
            break
    LAST_CYCLES = cycles
    server.kill()
    dut.gmem_rsp_valid.value = 0
    await Timer(1, "ns")
    return int(dut.sm_done.value), int(dut.sm_error.value), int(dut.sm_fault_pc.value)


@cocotb.test()
async def test_warp_context_cycles(dut):
    """用相同指令测单 warp 和四 warp 的启动、轮转与写回开销。"""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    prefix = """
        wmov r1, wid
        slli r2, r1, 2
        lui r3, 0x10000
        add r2, r2, r3
    """
    suffix = """
        st.g 0(r2), r1
        exit
    """
    for warps in (1, 4):
        cycles = {}
        for count in (32, 288):
            src = prefix + "        addi r1, r1, 1\n" * count + suffix
            mem = GMem()
            done, err, pc = await run_kernel(dut, src, num_warps=warps, gmem=mem)
            assert (done, err) == (1, 0), pc
            assert [mem.peek(0x10000000 + 4*i) for i in range(warps)] == list(range(count, count+warps))
            cycles[count] = LAST_CYCLES
            dut._log.info("%d dependent ADDI, %d warp(s): %d cycles", count, warps, LAST_CYCLES)
        # Subtract launches with identical setup and output to isolate sustained issue.
        delta = cycles[288] - cycles[32]
        dut._log.info("%d warp(s): %d extra ADDI in %d cycles", warps, 256*warps, delta)


@cocotb.test()
async def test_store_constant(dut):
    """一条 store: 8 lane 同址 ⇒ 只写一个字。"""
    sb = Scoreboard("core-store")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    g = GMem()
    done, err, pc = await run_kernel(dut, """
        lui   r10, 0x10000
        addi  r12, r0, 42
        st.g  0(r10), r12
        exit
    """, gmem=g)
    sb.check_int(err, 0, "sm_error")
    sb.check_int(done, 1, "sm_done")
    sb.check_int(g.peek(0x1000_0000), 42, "写回的值")
    sb.report()


@cocotb.test()
async def test_load_add_store(dut):
    """读常量 → 加 → 写回: 覆盖 ld.g / 行读 / ALU。"""
    sb = Scoreboard("core-ldst")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    g = GMem()
    g.poke(0x1000_0000, 5)
    g.poke(0x1000_0004, 7)
    done, err, pc = await run_kernel(dut, """
        lui   r10, 0x10000
        ld.g  r11, 0(r10)
        ld.g  r12, 4(r10)
        add   r13, r11, r12
        st.g  64(r10), r13
        exit
    """, gmem=g)
    sb.check_int(err, 0, "sm_error")
    sb.check_int(done, 1, "sm_done")
    sb.check_int(g.peek(0x1000_0040), 12, "和")
    sb.report()


@cocotb.test()
async def test_four_warps_tid(dut):
    """4 个 warp 各自用 tid 写不同地址, 验证 launch_warps 与 wmov/tmov。"""
    sb = Scoreboard("core-warp")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    g = GMem()
    done, err, pc = await run_kernel(dut, """
        lui   r10, 0x10000
        tmov  r11, tid
        wmov  r12, wid
        slli  r12, r12, 3
        add   r11, r11, r12
        slli  r11, r11, 2
        add   r10, r10, r11
        st.g  0(r10), r11
        exit
    """, num_warps=4, gmem=g)
    sb.check_int(err, 0, "sm_error")
    sb.check_int(done, 1, "sm_done")
    for i in range(32):
        sb.check_int(g.peek(0x1000_0000 + 4 * i), 4 * i, f"lane{i} 写的值")
    sb.report()


@cocotb.test()
async def test_shared_and_barrier(dut):
    """2 个 warp 走共享内存 + bar.sync: 每个 lane 读邻居 lane 的值写回全局。

    覆盖: st.s / ld.s / 共享内存 bank 广播 / bar.sync 的"等所有 warp 到齐 +
    冲刷 WCB"路径。
    """
    sb = Scoreboard("core-shared")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    g = GMem()
    done, err, pc = await run_kernel(dut, """
        tmov  r11, tid           # idx = tid
        wmov  r12, wid           #      + wid*8
        slli  r12, r12, 3
        add   r11, r11, r12
        slli  r13, r11, 2        # addr = idx*4
        st.s  0(r13), r11
        bar.sync
        addi  r14, r11, 1
        andi  r14, r14, 15       # 邻居 lane(环形)
        slli  r15, r14, 2
        ld.s  r16, 0(r15)
        lui   r17, 0x10000
        slli  r18, r11, 2
        add   r17, r17, r18
        st.g  0(r17), r16
        exit
    """, num_warps=2, gmem=g, max_cycles=4000)
    sb.check_int(err, 0, "sm_error")
    sb.check_int(done, 1, "sm_done")
    for i in range(16):
        sb.check_int(g.peek(0x1000_0000 + 4 * i), (i + 1) & 15, f"lane{i} 读到的邻居")
    sb.report()

@cocotb.test()
async def test_predicated_write(dut):
    """谓词写回: setp.ltu 之后 @p2 mov 只让谓词为真的 lane 改寄存器。

    回归 core 曾经没有实例化 wbu —— 每 lane 的写使能只看 SIMT 活跃掩码, 不看指令谓词,
    于是 @p2 mov 会把 p2 为假的 lane 也写掉(anim 的菱形块因此铺满整幅画面)。"""
    sb = Scoreboard("core-pred-write")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    src = """
        lui   r9, 0x10000
        tmov  r1, tid
        addi  r2, r0, 4
        setp.ltu p2, r1, r2
        addi  r3, r0, 0
        addi  r4, r0, 1
        @p2   mov r3, r4
        slli  r5, r1, 2
        add   r5, r5, r9
        st.g  0(r5), r3
        exit
    """
    g = GMem()
    server = cocotb.start_soon(g.serve(dut, 40000))
    done, err, pc = await run_kernel(dut, src, num_warps=1, max_cycles=40000, gmem=g)
    server.kill()
    dut.gmem_rsp_valid.value = 0
    sb.check_int(err, 0, "sm_error")
    for i in range(8):
        sb.check_int(g.peek(0x1000_0000 + 4 * i), 1 if i < 4 else 0, f"lane{i} 谓词写回")
    sb.report()


@cocotb.test()
async def test_divu(dut):
    """divu 商与除零(全 1)是 clear.S 的循环次数来源。"""
    sb = Scoreboard("core-divu")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    gmem = GMem()
    src = """
        lui   r10, 0x10000
        addi  r1, r0, 95
        addi  r2, r0, 32
        divu  r3, r1, r2
        st.g  0(r10), r3
        addi  r4, r0, 7
        addi  r5, r0, 0
        divu  r6, r4, r5
        st.g  4(r10), r6
        addi  r7, r0, 6
        addi  r8, r0, 7
        mul   r9, r7, r8
        st.g  8(r10), r9
        exit
    """
    done, err, _pc = await run_kernel(dut, src, gmem=gmem)
    sb.check_int(done, 1, "sm_done")
    sb.check_int(err, 0, "sm_error")
    sb.check_int(gmem.peek(0x1000_0000), 95 // 32, "95/32")
    sb.check_int(gmem.peek(0x1000_0004), 0xFFFF_FFFF, "x/0 全 1")
    sb.check_int(gmem.peek(0x1000_0008), 42, "mul 6*7")
    sb.report()


def _fbits(x: float) -> int:
    import struct

    return struct.unpack("<I", struct.pack("<f", x))[0]


def _as_float(w: int) -> float:
    import struct

    return struct.unpack("<f", struct.pack("<I", w & 0xFFFF_FFFF))[0]


@cocotb.test()
async def test_fp_alu(dut):
    """fmul / fadd / fma.f32 走 SM 级共享 FPU(逐 lane 串行发起)。"""
    sb = Scoreboard("core-fp")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    gmem = GMem()
    base = 0x1000_0000
    gmem.poke(base + 0x00, _fbits(1.5))
    gmem.poke(base + 0x04, _fbits(2.0))
    gmem.poke(base + 0x08, _fbits(0.25))
    src = """
        lui   r10, 0x10000
        ld.g  r1, 0(r10)
        ld.g  r2, 4(r10)
        ld.g  r3, 8(r10)
        fmul  r4, r1, r2
        st.g  0x40(r10), r4
        fadd  r5, r1, r2
        st.g  0x44(r10), r5
        fma.f32 r6, r1, r2, r3
        st.g  0x48(r10), r6
        imad  r7, r1, r2, r3
        st.g  0x4c(r10), r7
        exit
    """
    done, err, _pc = await run_kernel(dut, src, gmem=gmem)
    sb.check_int(done, 1, "sm_done")
    sb.check_int(err, 0, "sm_error")
    sb.check_int(gmem.peek(base + 0x40), _fbits(3.0), "fmul 1.5*2.0")
    sb.check_int(gmem.peek(base + 0x44), _fbits(3.5), "fadd 1.5+2.0")
    sb.check_int(gmem.peek(base + 0x48), _fbits(3.25), "fma 1.5*2.0+0.25")
    # imad 是整数乘加: 1.5 的位模式 0x3FC00000 当整数用
    a = 0x3FC00000
    b = 0x40000000
    c = 0x3E800000
    sb.check_int(gmem.peek(base + 0x4C), (a * b + c) & 0xFFFF_FFFF, "imad 整数乘加")
    sb.report()


@cocotb.test()
async def test_fdiv_fsqrt(dut):
    """fdiv/fsqrt 走核心译码 → FPU,检查有限值、除零和负数开方。"""
    sb = Scoreboard("core-fdiv-fsqrt")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    gmem = GMem()
    base = 0x1000_0000
    gmem.poke(base + 0x00, _fbits(10.0))
    gmem.poke(base + 0x04, _fbits(4.0))
    gmem.poke(base + 0x08, _fbits(2.0))
    gmem.poke(base + 0x0C, _fbits(-1.0))
    src = """
        lui   r10, 0x10000
        ld.g  r1, 0(r10)
        ld.g  r2, 4(r10)
        ld.g  r3, 8(r10)
        ld.g  r4, 12(r10)
        fdiv  r5, r1, r2
        st.g  0x40(r10), r5
        fsqrt r6, r2
        st.g  0x44(r10), r6
        fdiv  r7, r1, r0
        st.g  0x48(r10), r7
        fsqrt r8, r4
        st.g  0x4c(r10), r8
        exit
    """
    done, err, _pc = await run_kernel(dut, src, gmem=gmem)
    sb.check_int(done, 1, "sm_done")
    sb.check_int(err, 0, "sm_error")
    sb.check_int(gmem.peek(base + 0x40), _fbits(2.5), "fdiv 10/4")
    sb.check_int(gmem.peek(base + 0x44), _fbits(2.0), "fsqrt 4")
    sb.check_int(gmem.peek(base + 0x48), 0x7F80_0000, "fdiv 10/+0 = +inf")
    sb.check_int(gmem.peek(base + 0x4C), 0x7FC0_0000, "fsqrt -1 = canonical NaN")
    sb.report()


@cocotb.test()
async def test_fp_per_lane(dut):
    """每 lane 用不同输入做 FP:验证 SM 级共享 FPU 的逐 lane 串行发起与结果回填。"""
    sb = Scoreboard("core-fp-lane")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    gmem = GMem()
    base = 0x1000_0000
    src = """
        lui   r10, 0x10000
        tmov  r1, tid
        slli  r11, r1, 2
        add   r12, r10, r11
        i2f   r2, r1
        addi  r3, r1, 1
        i2f   r3, r3
        fmul  r4, r2, r3
        st.g  0x40(r12), r4
        fmul  r5, r2, r2
        st.g  0x80(r12), r5
        fma.f32 r6, r2, r2, r3
        st.g  0xC0(r12), r6
        exit
    """
    done, err, _pc = await run_kernel(dut, src, gmem=gmem)
    sb.check_int(done, 1, "sm_done")
    sb.check_int(err, 0, "sm_error")
    for lane in range(8):
        t = float(lane)
        sb.check_int(gmem.peek(base + 0x40 + 4 * lane), _fbits(t * (t + 1)), f"x*y lane{lane}")
        sb.check_int(gmem.peek(base + 0x80 + 4 * lane), _fbits(t * t), f"x*x lane{lane}")
        sb.check_int(gmem.peek(base + 0xC0 + 4 * lane), _fbits(t * t + (t + 1)), f"fma lane{lane}")
    sb.report()


@cocotb.test()
async def test_strided_load_across_lines(dut):
    """8 lane 以 24B 步长读一列(gouraud 顶点布局): 跨 6 条 32B 行, 每行 lane 数不等。"""
    sb = Scoreboard("core-stride24")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    gmem = GMem()
    base = 0x1000_0000
    for i in range(8):
        gmem.poke(base + i * 24, 0x100 + i)
        gmem.poke(base + i * 24 + 4, 0x200 + i)
    src = """
        lui   r10, 0x10000
        lui   r18, 0x10001
        tmov  r14, tid
        addi  r13, r0, 24
        imad  r16, r14, r13, r10
        slli  r11, r14, 2
        add   r12, r18, r11
        ld.g  r30, 0(r16)
        st.g  0(r12), r30
        ld.g  r31, 4(r16)
        st.g  0x20(r12), r31
        exit
    """
    done, err, _pc = await run_kernel(dut, src, gmem=gmem)
    sb.check_int(done, 1, "sm_done")
    sb.check_int(err, 0, "sm_error")
    for lane in range(8):
        sb.check_int(gmem.peek(base + 0x1000 + 4 * lane), 0x100 + lane, f"x lane{lane}")
    for lane in range(8):
        sb.check_int(gmem.peek(base + 0x1020 + 4 * lane), 0x200 + lane, f"y lane{lane}")
    sb.report()


@cocotb.test()
async def test_kernel_gouraud(dut):
    """直接跑 ``sw/kernels/gouraud.S``(单 warp, N=8): 仿射变换 + 颜色透传逐位校验。

    8 个 24B 顶点经过 warp 私有共享区，完整的顶点组只读写 6 个 32B 行。
    """
    sb = Scoreboard("core-gouraud")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    gmem = GMem()
    gmem.poke(0x0200_0000, 0x1000_0000)          # [0]  in_base
    gmem.poke(0x0200_0004, 0x1000_1000)          # [4]  out_base
    gmem.poke(0x0200_0008, 8)                    # [8]  N
    gmem.poke(0x0200_000c, _fbits(1.5))          # [12] m00
    gmem.poke(0x0200_0010, _fbits(0.25))         # [16] m01
    gmem.poke(0x0200_0014, _fbits(-0.5))         # [20] m10
    gmem.poke(0x0200_0018, _fbits(2.0))          # [24] m11
    gmem.poke(0x0200_001c, _fbits(3.0))          # [28] tx
    gmem.poke(0x0200_0020, _fbits(-1.0))         # [32] ty
    gmem.poke(0x0200_0024, 24)                   # [36] stride_bytes
    for i in range(8):
        gmem.poke(0x1000_0000 + i * 24, _fbits(0.5 * i))
        gmem.poke(0x1000_0000 + i * 24 + 4, _fbits(0.25 * i))
        for c in range(4):
            gmem.poke(0x1000_0000 + i * 24 + 8 + 4 * c, _fbits(float(i + c)))
    src = (ROOT / "sw/kernels/gouraud.S").read_text(encoding="utf-8")
    done, err, _pc = await run_kernel(dut, src, gmem=gmem)
    sb.check_int(done, 1, "sm_done")
    sb.check_int(err, 0, "sm_error")
    sb.check_int(len(gmem.reqs), 3 + 6, "常量 3 笔，顶点 6 笔")
    sb.check_int(gmem.reqs.count(0x0200_0000 >> 5), 1, "首行 8 个常量只读一次")
    sb.check_int(gmem.reqs.count(0x0200_0020 >> 5), 2, "ty 和步长各读一次")
    sb.check_int(len(gmem.writes), 6, "合并写 6 笔")
    for i in range(8):
        # 这些取值在 f32 与 f64 下都精确 ⇒ 直接用 double 算再取位模式即可
        x, y = 0.5 * i, 0.25 * i
        ex = 1.5 * x + 0.25 * y + 3.0
        ey = 2.0 * y - 0.5 * x - 1.0
        sb.check_int(gmem.peek(0x1000_1000 + i * 24), _fbits(ex), f"v{i}.x")
        sb.check_int(gmem.peek(0x1000_1000 + i * 24 + 4), _fbits(ey), f"v{i}.y")
        for c in range(4):
            sb.check_int(gmem.peek(0x1000_1000 + i * 24 + 8 + 4 * c), _fbits(float(i + c)),
                         f"v{i}.c{c}")
    # 尾部少一个顶点时不能触碰第 8 个顶点，且支持带填充的记录。
    for stride in (24, 32):
        gmem.poke(0x0200_0008, 7)
        gmem.poke(0x0200_0024, stride)
        gmem.writes.clear()
        for i in range(8):
            for j in range(6):
                gmem.poke(0x1000_0000 + i * stride + j * 4, _fbits(float(i+j)))
                gmem.poke(0x1000_1000 + i * stride + j * 4, 0xDEAD_BEEF)
        done, err, _ = await run_kernel(dut, src, gmem=gmem)
        assert (done, err) == (1, 0)
        for i in range(8):
            expected = [1.5*i + 0.25*(i+1) + 3.0, 2.0*(i+1) - 0.5*i - 1.0]
            expected += [float(i+j) for j in range(2, 6)]
            for j, val in enumerate(expected):
                sb.check_int(gmem.peek(0x1000_1000 + i * stride + j * 4),
                             _fbits(val) if i < 7 else 0xDEAD_BEEF, f"stride={stride} v{i}.{j}")
    sb.report()


@cocotb.test()
async def test_pred_p3_loop(dut):
    """p3 上的循环条件: setp 写 p3 必须真的写进 p3。

    回归: exu 曾把 setp_pdst(one-hot)直接截成 [1:0], p3 的 3'b100 变成 p0,
    于是"写 p3"实际写进了只读的 p0, 循环条件永远读到旧值 —— 循环只跑一轮。
    """
    sb = Scoreboard("core-p3loop")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    g = GMem()
    src = """
        lui   r10, 0x10000
        tmov  r16, tid
        slli  r18, r16, 2
        add   r18, r18, r10
        addi  r21, r0, 0
        addi  r20, r0, 8
loop:
        st.g  0(r18), r21
        addi  r18, r18, 32
        addi  r21, r21, 1
        setp.ne p3, r21, r20
        ipdom done
        @p3   br.simt loop, done
done:
        exit
    """
    done, err, pc = await run_kernel(dut, src, num_warps=1, max_cycles=20000, gmem=g)
    sb.check_int(done, 1, "kernel 正常结束")
    sb.check_int(err, 0, "无错误")
    for i in range(8):
        for lane in range(8):
            sb.check_int(g.peek(0x1000_0000 + i * 32 + lane * 4), i,
                         f"第 {i} 轮第 {lane} lane")
    sb.report()


@cocotb.test()
async def test_relaunch(dut):
    """同一个 SM 连跑两个内核。

    回归:`hw/rtl/core/core.sv` 里每 warp 的状态机在 launch 时不回 `W_IDLE`;
    不修的话上一轮停在 `W_EXIT` 的 warp 永远留在那儿,第二个内核根本不执行。
    """
    sb = Scoreboard("core-relaunch")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0

    prog_a = """
        lui  r10, 0x10000
        addi r1, r0, 7
        tmov r2, tid
        slli r3, r2, 2
        add  r3, r10, r3
        add  r4, r1, r2
        st.g 0(r3), r4
        exit
    """
    ga = GMem()
    done, err, pc = await run_kernel(dut, prog_a, num_warps=1, gmem=ga)
    sb.check_int(done, 1, "第一个内核应当完成")
    sb.check_int(err, 0, "第一个内核不该报错")
    for lane in range(8):
        sb.check_int(ga.peek(0x1000_0000 + 4 * lane), 7 + lane,
                     f"第一个内核 lane{lane} 写入 {7 + lane}")

    prog_b = """
        lui  r10, 0x10000
        addi r1, r0, 100
        st.g 0x10(r10), r1
        exit
    """
    gb = GMem()
    done, err, pc = await run_kernel(dut, prog_b, num_warps=1, gmem=gb)
    sb.check_int(done, 1, "第二个内核应当完成")
    sb.check_int(err, 0, "第二个内核不该报错")
    sb.check_int(gb.peek(0x1000_0010), 100, "第二个内核真的执行了")

    sb.report()


@cocotb.test()
async def test_instruction_bank_end(dut):
    """末字 exit 正常退休。换成 nop 后顺序取指越界，FAULT_PC 必须指向第一个越界字。"""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    size = HW["INSTR_SRAM_SIZE"]
    count = (size - HW["IMG_HDR_BYTES"]) // 4
    prefix = "j tail\n" + "nop\n" * (count - 2) + "tail: "
    assert (await run_kernel(dut, prefix + "exit"))[:2] == (1, 0)
    _, err, pc = await run_kernel(dut, prefix + "nop")
    assert (err, pc) == (HW["SMERR_ILLEGAL_INSTR"], size)


@cocotb.test()
async def test_relaunch_fewer_warps(dut):
    """4 → 1 warp 时，未重启的 warp 不应把上一次 exit 后的预取交给译码。"""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    # 在第一段程序末尾预置一条非法指令，确保误执行能被观察到。
    first = "addi r1, r0, 5\nexit\n"
    await load_image(dut, assemble(first).image() + b"\xff" * 4)
    for src, warps in ((first, 4), ("addi r1, r0, 6\nexit\n", 1)):
        done, err, pc = await run_kernel(dut, src, num_warps=warps)
        assert done and not err, f"warps={warps} done={done} err={err} pc={pc:#x}"


# ---------------------------------------------------------------------------
#  多 warp 同时发散的归一化(abs 的形态)
# ---------------------------------------------------------------------------
DIVERGE_ABS_SRC = """
        lui   r10, 0x10000
        tmov  r11, tid
        wmov  r12, wid
        slli  r12, r12, 3
        add   r11, r11, r12        # idx = tid + wid*8
        addi  r14, r0, 3
        sub   r13, r11, r14        # x = idx - 3(前 3 个 lane 为负 ⇒ 必然发散)
        slli  r15, r11, 2
        add   r10, r10, r15        # 输出地址
        setp.lt p2, r13, r0        # p2 = (x < 0)
        ipdom join
        @p2   br.simt neg, join
        j     join
neg:
        sub   r13, r0, r13
join:
        st.g  0(r10), r13
        exit
"""


@cocotb.test()
async def test_divergent_abs_warps(dut):
    """N 个 warp 同时走 ipdom/br.simt: 每个 warp 都有 lane 为真、lane 为假。

    回归: 发散后的 taken 子集若不包含 lane0(如 |x| 里只有负 lane 取负),
    exu 的 FPU/MDU 逐 lane 扫描会跳过它而死等(见 test_masked_lane0_fpu_mdu)。
    """
    sb = Scoreboard("core-divergence")
    for num_warps in (1, 2, 3, 4):
        fresh(dut)
        await tick(dut, 3)
        dut.rst.value = 0
        g = GMem()
        done, err, pc = await run_kernel(dut, DIVERGE_ABS_SRC, num_warps=num_warps,
                                         max_cycles=20000, gmem=g)
        sb.check_int(err, 0, f"{num_warps} warp: sm_error")
        sb.check_int(done, 1, f"{num_warps} warp: sm_done")
        for i in range(num_warps * 8):
            sb.check_int(g.peek(0x1000_0000 + 4 * i), abs(i - 3),
                         f"{num_warps} warp: lane{i} = |{i - 3}|")
    sb.report()


ABS_LIKE_SRC = """
        lui   r10, 0x10000
        addi  r11, r0, 32
        tmov  r12, tid
        wmov  r13, wid
        slli  r13, r13, 3
        add   r12, r12, r13
        setp.ltu p1, r12, r11
        slli  r13, r12, 2
        add   r13, r13, r10
        @p1   ld.g  r14, 0(r13)
        setp.flt p2, r14, r0
        ipdom join
        @p2   br.simt neg, join
        j     join
neg:
        fsub  r14, r0, r14
join:
        @p1   st.g 0(r13), r14
        exit
"""


def abs_data(i):
    """与 sim/simulator 的 init_buffers 同一套数据: 含 -0.0/+0.0/NaN 与正负交替。"""
    import struct
    if i == 0:
        v = -0.0
    elif i == 1:
        v = 0.0
    elif i == 2:
        v = float("nan")
    else:
        v = float(int(i % 7) - 3) * (-1.0 if (i & 1) else 1.0) + 0.25
    return struct.unpack("<I", struct.pack("<f", v))[0]


@cocotb.test()
async def test_abs_like_four_warps(dut):
    """abs 内核的形态(fb 载入 + FP 比较 + fsub)在 4 个 warp 下能否收敛。"""
    sb = Scoreboard("core-abs-like")
    for num_warps in (1, 2, 3, 4):
        fresh(dut)
        await tick(dut, 3)
        dut.rst.value = 0
        g = GMem()
        for i in range(32):
            g.poke(0x1000_0000 + 4 * i, abs_data(i))
        done, err, pc = await run_kernel(dut, ABS_LIKE_SRC, num_warps=num_warps,
                                         max_cycles=20000, gmem=g)
        sb.check_int(err, 0, f"{num_warps} warp: sm_error")
        sb.check_int(done, 1, f"{num_warps} warp: sm_done")
        for i in range(num_warps * 8):
            want = abs_data(i) & 0x7FFF_FFFF if (abs_data(i) >> 31) else abs_data(i)
            # NaN 取负仍是 NaN(符号位翻转), 与 fsub r0, x 一致
            sb.check_int(g.peek(0x1000_0000 + 4 * i), want, f"{num_warps} warp: lane{i}")
    sb.report()



MASK_LANE0_SRC = """
        lui   r10, 0x10001
        tmov  r12, tid
        wmov  r13, wid
        slli  r13, r13, 3
        add   r12, r12, r13
        tmov  r13, tid
        setp.lt p1, r0, r13
        slli  r13, r12, 2
        add   r13, r13, r10
        @p1   mul  r14, r12, r12
        @p1   fadd r15, r14, r14
        @p1   st.g 0(r13), r14
        exit
"""


@cocotb.test()
async def test_masked_lane0_fpu_mdu(dut):
    """掩码不含 lane0 时 FPU / MDU 的逐 lane 扫描必须跳过它。

    回归: exu 的 lane_q 从 0 开始, 只在"某 lane 完成后"才前进; 若进入 E_FPU /
    E_MDU 时 mask[0]==0, 就永远发不出一条 op ⇒ warp 卡在 W_EXEC, 不打任何
    错误标志(CP 侧表现为 TIMEOUT)。abs 内核在 4 warp 时 taken 子集恰好
    不含 lane0, 才把这个潜伏缺陷暴露出来。
    """
    sb = Scoreboard("core-masked-lane0")
    # 用一块别的用例不碰的地址(0x1000_1000 起): 仿真内存是同一个 RAM 模型,
    # 前面用例写过的行会被别的路径带出来, 用私有窗口才能稳定断言"没被写"。
    base = 0x1000_1000
    for num_warps in (1, 2, 4):
        fresh(dut)
        await tick(dut, 3)
        dut.rst.value = 0
        g = GMem()
        # 用哨兵而不是 0: 内存在用例之间不清零, 前一个用例可能已经写过这些地址
        sentinel = 0xDEAD_BEEF
        for i in range(num_warps * 8):
            g.poke(base + 4 * i, sentinel)
        done, err, pc = await run_kernel(dut, MASK_LANE0_SRC, num_warps=num_warps,
                                         max_cycles=20000, gmem=g)
        sb.check_int(err, 0, f"{num_warps} warp: sm_error")
        sb.check_int(done, 1, f"{num_warps} warp: sm_done")
        for i in range(num_warps * 8):
            want = i * i if (i % 8) != 0 else sentinel
            sb.check_int(g.peek(base + 4 * i), want,
                         f"{num_warps} warp: lane{i}")
    sb.report()


@cocotb.test()
async def test_mdu_per_lane_tags(dut):
    """MDU 连续发射: 8 lane 的 divu/mul/imad 必须各回各的 lane。

    这组除数的迭代次数不同(1 是 2 的幂, 7 要走满 32 级), 完成顺序与发射顺序
    不一致; 结果靠 tag 回填, 不能假设"第 N 个回来的就是第 N 个 lane"。
    """
    sb = Scoreboard("core-mdu-tags")
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    g = GMem()
    base = 0x1000_2000
    src = """
        lui   r10, 0x10002
        tmov  r1, tid
        addi  r2, r1, 1
        addi  r3, r0, 250
        slli  r3, r3, 2
        divu  r4, r3, r2
        mul   r5, r2, r2
        imad  r6, r2, r2, r1
        slli  r7, r1, 2
        add   r8, r10, r7
        st.g  0x00(r8), r4
        st.g  0x20(r8), r5
        st.g  0x40(r8), r6
        exit
    """
    done, err, _pc = await run_kernel(dut, src, num_warps=1, gmem=g,
                                     max_cycles=20000)
    sb.check_int(done, 1, "sm_done")
    sb.check_int(err, 0, "sm_error")
    for lane in range(LANES):
        d = lane + 1
        sb.check_int(g.peek(base + 0x00 + 4 * lane), 1000 // d, f"divu lane{lane}")
        sb.check_int(g.peek(base + 0x20 + 4 * lane), d * d, f"mul lane{lane}")
        sb.check_int(g.peek(base + 0x40 + 4 * lane), d * d + lane, f"imad lane{lane}")
    sb.report()


@cocotb.test()
async def test_predicated_issue_mask(dut):
    """Empty, one-lane and inverted predicates must affect issue as well as writeback."""
    fresh(dut)
    for op, init, active in (("fadd", "lui r3, 0x3f800", 0x43800000),
                             ("mul", "addi r3, r0, 1", 256)):
        cycles = []
        for pred, selected in (("@p2", set()), ("@p1", {3}),
                               ("@!p1", set(range(8)) - {3}), ("@!p2", set(range(8)))):
            dut.rst.value = 1
            await tick(dut, 3)
            dut.rst.value = 0
            g = GMem()
            src = f"""
                tmov r1, tid
                addi r2, r0, 3
                setp.eq p1, r1, r2
                setp.ne p2, r0, r0
                {init}
                addi r4, r0, 2
            """
            rhs = "r3" if op == "fadd" else "r4"
            src += f"    {pred} {op} r3, r3, {rhs}\n" * 8
            src += """
                lui r5, 0x10000
                slli r1, r1, 2
                add r5, r5, r1
                st.g 0(r5), r3
                exit
            """
            assert (await run_kernel(dut, src, gmem=g))[:2] == (1, 0)
            cycles.append(LAST_CYCLES)
            for lane in range(LANES):
                initial = 0x3f800000 if op == "fadd" else 1
                assert g.peek(0x10000000+4*lane) == (active if lane in selected else initial)
        dut._log.info("%s cycles with 0/1/7/8 enabled lanes: %s", op, cycles)
        assert cycles[0] < cycles[1] < cycles[2] <= cycles[3]


@cocotb.test()
async def test_fp_issue_cycle_budget(dut):
    """P0-1 性能守卫: FP 指令的边际拍数 < 50。

    度量 8 条 vs 32 条 fadd 的斜率, 扣掉固定启动开销。逐 lane 等结果的旧实现
    约 78 拍/条; 8 lane 连续发射后约 38 拍/条。这个上界是通用的: 它只约束
    "不要把 FPU 改回逐 lane 串行", 不绑定某个具体内核。
    """
    sb = Scoreboard("core-fp-cycle")

    def fp_src(n: int) -> str:
        return "        fadd r1, r1, r1\n" * n + "        exit\n"

    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    done, err, _pc = await run_kernel(dut, fp_src(8), num_warps=1,
                                     max_cycles=20000)
    c8 = LAST_CYCLES
    sb.check_int(done, 1, "8 条: sm_done")
    sb.check_int(err, 0, "8 条: sm_error")

    # 第二次测量只复位, 不再启动第二个时钟(fresh() 会再起一个 Clock)。
    dut.rst.value = 1
    await tick(dut, 3)
    dut.rst.value = 0
    done, err, _pc = await run_kernel(dut, fp_src(32), num_warps=1,
                                     max_cycles=20000)
    c32 = LAST_CYCLES
    sb.check_int(done, 1, "32 条: sm_done")
    sb.check_int(err, 0, "32 条: sm_error")

    per = (c32 - c8) / 24.0
    dut._log.info(f"FP 边际拍数: {per:.1f} 拍/条 (8 条={c8}, 32 条={c32})")
    sb.check_int(int(per < 50), 1, f"FP 边际拍数 {per:.1f}/条 应 < 50")
    sb.report()


@cocotb.test()
async def test_registers_at_launch(dut):
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    assert (await run_kernel(dut, "addi r7, r0, 42\nsetp.eq p1, r0, r0\nexit"))[:2] == (1, 0)
    g = GMem()
    done, err, _ = await run_kernel(dut, """
        lui r10, 0x10000
        addi r6, r0, 0
        @p1 addi r6, r0, 1
        st.g 0(r10), r7
        st.g 4(r10), r6
        exit
    """, gmem=g)
    assert (done, err) == (1, 0)
    assert len(g.writes) == 2
    assert [g.peek(0x10000000 + 4*i) for i in range(2)] == [0, 0]


@cocotb.test()
async def test_divergent_barrier(dut):
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    dut.launch_flags.value = 1
    src = (ROOT / "sim/simulator/tests/err_bar_div.S").read_text()
    assert await run_kernel(dut, src, max_cycles=200) == (0, 4, 0x34)
    dut.rst.value = 1
    await tick(dut, 3)
    dut.rst.value = 0
    dut.launch_flags.value = 0
    assert await run_kernel(dut, src.replace("bar.sync", "bar.sm"), max_cycles=200) == (0, 4, 0x34)


@cocotb.test()
async def test_delayed_write_error(dut):
    """B 错误与出口 flush 完成同拍，必须阻止成功退休。"""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0

    async def inject():
        await RisingEdge(dut.flush_done)
        dut.gmem_wr_err.value = 1
        await RisingEdge(dut.clk)
        dut.gmem_wr_err.value = 0

    inj = cocotb.start_soon(inject())
    result = await run_kernel(dut, """
        lui r1, 0x10000
        st.g 0(r1), r0
        exit
    """, max_cycles=200)
    assert result == (0, 9, 0xFFFFFFFF)
    assert inj.done()
    await tick(dut, 5)
    assert not dut.sm_done.value and int(dut.sm_error.value) == 9
    dut.err_clr.value = 1
    await tick(dut)
    dut.err_clr.value = 0
    await tick(dut, 2)
    assert not dut.sm_done.value and int(dut.sm_error.value) == 0
    assert int(dut.sm_fault_pc.value) == 0
    # 清状态寄存器不解除停机。SoC 的 CP_RESET 会同步复位 SM 及其取指单元。
    dut.rst.value = 1
    await tick(dut, 2)
    dut.rst.value = 0
    assert (await run_kernel(dut, "exit", max_cycles=200))[:2] == (1, 0)


@cocotb.test()
async def test_barrier_waits_for_flush(dut):
    """外部写通路阻塞期间，屏障后的读请求不能发到全局内存。"""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    img = assemble("""
        lui r1, 0x10000
        st.g 0(r1), r0
        bar.sync
        ld.g r2, 32(r1)
        exit
    """).image()
    await load_image(dut, img)
    await tick(dut, 2)
    dut.launch_pc.value = int.from_bytes(img[4:8], "little")
    dut.launch.value = 1
    await tick(dut)
    dut.launch.value = 0
    for _ in range(100):
        if dut.flush_req.value:
            break
        await tick(dut)
    assert dut.flush_req.value
    for _ in range(40):
        assert not dut.gmem_rd_valid.value and not dut.sm_done.value
        await tick(dut)
    dut.flush_done.value = 1
    await tick(dut)
    dut.flush_done.value = 0
    for _ in range(100):
        if dut.gmem_rd_valid.value:
            break
        await tick(dut)
    assert dut.gmem_rd_valid.value


@cocotb.test()
async def test_local_jump_then_predicated_branch(dut):
    """取指端已处理的 j 不能给下一次条件分支留下旧的目标地址或谓词。"""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    mem = GMem()
    done, err, pc = await run_kernel(dut, """
        lui r1, 0x10000
        j check
        exit
check:
        addi r2, r0, 42
        setp.eq p1, r2, r0
        ipdom done
        @p1 br.simt done, done
        st.g 0(r1), r2
done:
        exit
    """, gmem=mem, max_cycles=250)
    assert (done, err) == (1, 0), f"FAULT_PC={pc:#x}"
    assert mem.peek(0x10000000) == 42


@cocotb.test()
async def test_warp_collectives(dut):
    """Four warps contend for one FPU. Check seed, predicate, aliases and source validity."""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    g = GMem()
    src = """
        lui r10, 0x10000
        tmov r1, tid
        wmov r2, wid
        slli r3, r2, 8
        add r10, r10, r3
        slli r3, r1, 2
        add r10, r10, r3
        andi r3, r1, 1
        setp.eq p1, r3, r0
        add r3, r1, r2
        i2f r4, r3
        i2f r5, r1
        @!p1 reduce.add.f32 r4, r5, r4
        @!p0 reduce.add.f32 r4, r4, r0
        st.g 0(r10), r4
        lui r6, -2048
        fsub r7, r0, r5
        @!p1 reduce.max.f32 r7, r7, r6
        st.g 32(r10), r7
        addi r8, r0, 3
        shfl.xor r3, r3, r8
        st.g 64(r10), r3
        shfl.down r9, r1, r8
        st.g 96(r10), r9
        mov r9, r1
        @p1 shfl.idx r9, r3, r8
        st.g 128(r10), r9
        addi r8, r0, -1
        shfl.down r8, r1, r8
        st.g 160(r10), r8
        @p1 br.simt even, join
        reduce.add.f32 r5, r5, r0
        j join
    even:
        reduce.max.f32 r5, r5, r0
    join:
        st.g 192(r10), r5
        exit
    """
    assert (await run_kernel(dut, src, num_warps=WARPS, gmem=g))[:2] == (1, 0)
    for warp in range(WARPS):
        for lane in range(LANES):
            odd = lane % 2
            expected = [_fbits(17 + warp if odd else lane + warp), _fbits(-1 if odd else -lane),
                        (lane ^ 3) + warp, lane + 3 if lane < 5 else lane,
                        lane if odd else (lane ^ 3) + warp, lane, _fbits(16 if odd else 6)]
            for i, want in enumerate(expected):
                addr = 0x10000000 + 256*warp + 32*i + 4*lane
                assert g.peek(addr) == want, (warp, lane, i, hex(g.peek(addr)), hex(want))


@cocotb.test()
async def test_warp_fold_order(dut):
    """Rounding after every addition, NaNs, signed zero and a singleton mask."""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    g = GMem()
    # (2^25 + 1) - 2^25 + 1 rounds to 1. A pairwise tree produces 0.
    for i, x in enumerate([2**25, 1, -2**25, 1, 0, 0, 0, 0]):
        g.poke(0x10000000 + 4*i, _fbits(x))
        g.poke(0x10000020 + 4*i, [0x7fc12345, 0, 0x80000000][min(i, 2)])
    src = """
        lui r10, 0x10000
        tmov r1, tid
        slli r2, r1, 2
        add r10, r10, r2
        ld.g r3, 0(r10)
        ld.g r4, 32(r10)
        lui r5, -524288
        reduce.add.f32 r3, r3, r0
        st.g 64(r10), r3
        reduce.max.f32 r5, r4, r5
        st.g 96(r10), r5
        reduce.add.f32 r4, r4, r0
        st.g 128(r10), r4
        addi r2, r0, 6
        setp.eq p1, r1, r2
        @p1 reduce.add.f32 r3, r3, r3
        st.g 160(r10), r3
        exit
    """
    assert (await run_kernel(dut, src, gmem=g))[:2] == (1, 0)
    for lane in range(LANES):
        for i, want in enumerate([_fbits(1), 0, 0x7fc00000, _fbits(2 if lane == 6 else 1)]):
            assert g.peek(0x10000040 + 32*i + 4*lane) == want, (lane, i)


@cocotb.test()
async def test_ordered_sum_cycles(dut):
    """Compare the same eight ordered folds with and without shared scratch."""
    fresh(dut)
    reference = (ROOT / "sw/ai/sm/sum8.inc").read_text()
    cycles = []
    for shared in (True, False):
        dut.rst.value = 1
        await tick(dut, 3)
        dut.rst.value = 0
        g = GMem()
        src = """
            tmov r1, tid
            setp.eq p3, r1, r0
            i2f r13, r1
            slli r9, r1, 2
            mov r20, r0
            mov r21, r0
        """
        if shared:
            src += ("st.s 0(r9), r13\n" + reference + "\n") * 8
            src += "@p3 st.s 0(r21), r20\nld.s r20, 0(r21)\n"
        else:
            src += "reduce.add.f32 r20, r13, r20\n" * 8
        src += """
            lui r10, 0x10000
            add r10, r10, r9
            st.g 0(r10), r20
            exit
        """
        assert (await run_kernel(dut, src, gmem=g))[:2] == (1, 0)
        assert all(g.peek(0x10000000 + 4*i) == _fbits(224) for i in range(LANES))
        cycles.append(LAST_CYCLES)
    dut._log.info("8 ordered sums, shared=%d cycles, reduce=%d cycles", *cycles)
    assert cycles[1] < cycles[0]


@cocotb.test()
async def test_sm_barrier_and_fp_ports(dut):
    """Two barrier generations, interleaved ports, nonuniform lane tags."""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    g = GMem()
    src = """
        tmov r1, tid
        wmov r2, wid
        slli r3, r2, 3
        add r3, r3, r1
        slli r4, r3, 2
        addi r5, r4, 32
        andi r5, r5, 127
        i2f r6, r3
        st.s 0(r4), r6
        bar.sm
        ld.s r7, 0(r5)
        fadd r8, r7, r6
        fmul r9, r8, r6
        fsub r9, r9, r7
        setp.ne p1, r1, r0
        @p1 fadd r9, r9, r6
        bar.sm
        reduce.add.f32 r10, r9, r0
        lui r11, 0x10000
        add r11, r11, r4
        st.g 0(r11), r9
        st.g 128(r11), r10
        exit
    """
    assert assemble(src).flags() == assemble("st.g 0(r0), r0").flags()
    assert assemble(src.replace("bar.sm", "bar.sync")).flags() != assemble(src).flags()
    assert (await run_kernel(dut, src, num_warps=4, gmem=g))[:2] == (1, 0)
    def expected(i):
        neighbor = (i + LANES) % 32
        return (neighbor+i)*i - neighbor + (i if i % LANES else 0)
    for i in range(32):
        start = i // LANES * LANES
        assert g.peek(0x10000000 + 4*i) == _fbits(expected(i))
        assert g.peek(0x10000080 + 4*i) == _fbits(sum(map(expected, range(start, start+LANES))))


@cocotb.test()
async def test_interleaved_workload(dut):
    """Check lane tags, ALU dependencies, barrier and store visibility across warps."""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    src = """
        tmov r1, tid
        wmov r2, wid
        slli r2, r2, 3
        add r1, r1, r2
        slli r2, r1, 2
        lui r3, 0x10000
        add r3, r3, r2
        addi r4, r1, 1
        i2f r5, r4
        st.g 0(r3), r4
        bar.sync
        ld.g r6, 0(r3)
        mul r7, r6, r4
        fadd r8, r5, r5
        f2i r8, r8
        add r9, r7, r8
        st.g 128(r3), r9
        exit
    """
    mem = GMem()
    assert (await run_kernel(dut, src, num_warps=4, gmem=mem))[:2] == (1, 0)
    for i in range(32):
        x = i + 1
        assert mem.mem[0x10000080 + 4*i] == x*x + 2*x
    dut._log.info("4 warp mixed kernel: %d cycles", LAST_CYCLES)


@cocotb.test()
async def test_four_warp_math_rate(dut):
    """Measure marginal issue cost with four independent dependent chains."""
    fresh(dut)
    await tick(dut, 3)
    dut.rst.value = 0
    prefix = """
        tmov r1, tid
        wmov r2, wid
        slli r2, r2, 3
        add r1, r1, r2
        slli r2, r1, 2
        lui r3, 0x10000
        add r2, r2, r3
        addi r4, r0, 1
        addi r5, r1, 1
    """
    for op, setup, step, finish in (
        ("mul", "addi r6, r0, 1", "mul r6, r6, r5", ""),
        ("imad", "addi r6, r0, 0", "imad r6, r6, r5, r4", ""),
        ("fma", "i2f r4, r4\ni2f r5, r5\ni2f r6, r0",
         "fma.f32 r6, r6, r4, r5", "f2i r6, r6"),
    ):
        cycles = []
        for length in (8, 40):
            mem = GMem()
            src = prefix + setup + "\n" + (step + "\n") * length + finish + "\nst.g 0(r2), r6\nexit"
            done, err, pc = await run_kernel(dut, src, num_warps=4, gmem=mem)
            assert (done, err) == (1, 0), pc
            for i in range(32):
                x = i + 1
                expected = x**length if op == "mul" else length*x
                if op == "imad":
                    expected = sum(x**j for j in range(length))
                assert mem.peek(0x10000000 + 4*i) == expected & 0xffffffff, (op, i)
            cycles.append(LAST_CYCLES)
        dut._log.info("%s: 128 extra warp instructions in %d cycles (%s)", op,
                      cycles[1] - cycles[0], cycles)
