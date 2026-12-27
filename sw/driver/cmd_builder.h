// sw/driver/cmd_builder.h —— CP 命令的**唯一编码点**(host 侧)
//
// 只做一件事: 把"想做什么"打包成命令环里的一串 32bit 字。
// 纯函数，只依赖标准库和共享配置, 因此可以被三个前端共用:
//   · sim/simulator/src/cp.cpp     ISA 模拟器的 CP 参考模型(经 CommandProcessor::submit 写进命令环)
//   · sim/run-sim/tb_main.cpp      RTL 协同仿真(Verilator)的命令装载器(经 Queue::push 写进 DDR 模型)
//   · sw/demo/*.cpp、sw/api/*      上层驱动
// 第四个消费者是 RTL 自己(hw/rtl/cp/cmd_decode.sv)与 cocotb(tb/tests/cp/cp_env.py 的 make_cmd)——
// RTL 和这里共享 defines.vh 的编码，cocotb 独立校验。
//
// 格式(CMDS §2.2 / cp.md §2):
//   word0 = {length_words[31:16], cmd_flags[15:8], opcode[7:0]}
//   word1 = {signal_id[31:16], wait_id[15:0]}          0xFFFF = 无
//   word2.. = 各命令的操作数
//
// 约定: **words.size() 就是 length_words**, 不另外存一份 len —— 两份数据迟早对不上。
// `Cmd::length()` 从 word0 读回来, 保证"打包出去的"和"CP 看到的"是同一个数。

#pragma once

#include "generated/gpu_config.h"

#include <cstddef>
#include <cstdint>
#include <vector>

namespace gpu {
namespace cmd {

// CP 语义常量(与 hw/rtl/cp/cp_pkg.sv、sim/simulator/include/cp.hpp 的取值一致)
inline constexpr uint16_t SEM_NONE      = gpu::cfg::SEM_NONE;   // signal_id / wait_id 的"无"
inline constexpr uint32_t QUEUE_BASE    = gpu::cfg::CMD_QUEUE_BASE;
inline constexpr uint32_t QUEUE_SIZE    = gpu::cfg::CMD_QUEUE_SIZE;
inline constexpr uint32_t SEM_BASE      = gpu::cfg::SEM_BASE;
inline constexpr uint32_t CONST_BASE    = gpu::cfg::CONST_BASE;   // 常量区(参数)基址
inline constexpr uint32_t IMG_BASE      = gpu::cfg::KERNEL_IMG_BASE;   // 内核镜像落地地址(LOAD_KERNEL 的 src)
inline constexpr uint32_t IMG_HDR_BYTES = gpu::cfg::IMG_HDR_BYTES;
inline constexpr uint32_t QUEUE_PAD     = 64u;            // 每次写环补到 64B 边界
inline constexpr uint32_t IMG_MAGIC     = gpu::cfg::IMG_MAGIC;    // 镜像头 w0 = "SGK1"

// opcode(CMDS §3)
enum Op : uint8_t {
    kOpNop        = gpu::cfg::CMD_NOP,
    kOpWriteReg   = gpu::cfg::CMD_WRITE_REG,
    kOpReadReg    = gpu::cfg::CMD_READ_REG,
    kOpLoadKernel = gpu::cfg::CMD_LOAD_KERNEL,
    kOpLaunch     = gpu::cfg::CMD_LAUNCH,
    kOpFence      = gpu::cfg::CMD_FENCE,
    kOpSignal     = gpu::cfg::CMD_SIGNAL,
    kOpWait       = gpu::cfg::CMD_WAIT,
    kOpIrq        = gpu::cfg::CMD_IRQ,
    kOpParams     = gpu::cfg::CMD_PARAMS,
    kOp2dFill     = gpu::cfg::CMD_2D_FILL,
    kOp2dBlit     = gpu::cfg::CMD_2D_BLIT,
    kOp2dDraw     = gpu::cfg::CMD_2D_DRAW,
    kOp2dSetReg   = gpu::cfg::CMD_2D_SET_REG,
    kOp2dFlush    = gpu::cfg::CMD_2D_FLUSH,
    kOpGemm       = gpu::cfg::CMD_GEMM,
    kOp3dSetReg   = gpu::cfg::CMD_3D_SET_REG,   // GFX.md §10.4.1
    kOp3dClear    = gpu::cfg::CMD_3D_CLEAR,   // GFX.md §10.4.2
    kOp3dDraw     = gpu::cfg::CMD_3D_DRAW,   // GFX.md §10.4.3
};

// cmd_flags 位(cp_pkg.sv / CMDS §2.3)
enum Flags : uint8_t {
    kFlagSync       = 1u << gpu::cfg::CFLAG_SYNC,   // CFLAG_SYNC
    kFlagIrqOnDone  = 1u << gpu::cfg::CFLAG_IRQ_ON_DONE,   // CFLAG_IRQ_ON_DONE: 完成时自动置 IRQ_STATUS[CMD_DONE]
    kFlagAsyncLaunch = 1u << gpu::cfg::CFLAG_ASYNC_LAUNCH,
    kFlagAsync2d    = 1u << gpu::cfg::CFLAG_ASYNC_2D,   // CFLAG_ASYNC_2D: 2D 命令异步提交; FLUSH 不可用
};

// 一条命令 = 它的字。构造后即可直接交给环序列化器。
struct Cmd {
    std::vector<uint32_t> words;

    uint8_t  opcode()    const { return uint8_t(words[0] & 0xFFu); }
    uint8_t  flags()     const { return uint8_t((words[0] >> 8) & 0xFFu); }
    uint16_t length()    const { return uint16_t(words[0] >> 16); }       // 单位: 32bit 字
    uint16_t signal_id() const { return uint16_t(words[1] >> 16); }
    uint16_t wait_id()   const { return uint16_t(words[1] & 0xFFFFu); }
    uint32_t bytes()     const { return uint32_t(words.size() * 4); }
};

// Serialize adjacent commands as a single ring write when both fit in one
// cache line. CP still sees two independent headers. Four spare bytes cannot
// hold a NOP, so leave that case on the normal individually padded path.
inline bool pack_line(Cmd& first, const Cmd& next)
{
    const size_t bytes = first.bytes() + next.bytes();
    if (bytes > QUEUE_PAD || bytes == QUEUE_PAD-4) return false;
    first.words.insert(first.words.end(), next.words.begin(), next.words.end());
    return true;
}

// 通用头: 所有 build_* 都从这里出发, 保证 word0/word1 的位域只有一处定义。
inline Cmd make(uint8_t op, uint16_t len, uint8_t flags = 0,
                uint16_t signal_id = SEM_NONE, uint16_t wait_id = SEM_NONE)
{
    Cmd c;
    c.words.assign(len, 0u);
    c.words[0] = (uint32_t(len) << 16) | (uint32_t(flags) << 8) | op;
    c.words[1] = (uint32_t(signal_id) << 16) | wait_id;
    return c;
}

// ── 逐命令构造(参数顺序与 CMDS §6 的 word 编号一致) ─────────────────────────

inline Cmd nop(uint16_t len = 2) { return make(kOpNop, len < 2 ? 2 : len); }

// word2 = MMIO 偏移, word3 = 值。目标必须是 cmd_decode.sv 白名单里的寄存器。
inline Cmd write_reg(uint32_t off, uint32_t value, uint8_t flags = 0, uint16_t sig = SEM_NONE)
{
    Cmd c = make(kOpWriteReg, 4, flags, sig);
    c.words[2] = off;
    c.words[3] = value;
    return c;
}

// word2 = MMIO 偏移, word3 = 落盘地址(必须在 MMIO 之外)。
inline Cmd read_reg(uint32_t off, uint32_t dst_addr, uint8_t flags = 0, uint16_t sig = SEM_NONE)
{
    Cmd c = make(kOpReadReg, 4, flags, sig);
    c.words[2] = off;
    c.words[3] = dst_addr;
    return c;
}

// word2 = 镜像在全局内存的地址, word3 = 字节数, word4[1:0] = SM 掩码。
inline Cmd load_kernel(uint32_t src_addr, uint32_t size_bytes, uint8_t sm_mask,
                       uint8_t flags = 0, uint16_t sig = SEM_NONE, uint16_t wait = SEM_NONE)
{
    Cmd c = make(kOpLoadKernel, 5, flags, sig, wait);
    c.words[2] = src_addr;
    c.words[3] = size_bytes;
    c.words[4] = sm_mask;
    return c;
}

// word2 = 指令 SRAM 内的字节 PC, word3[7:0] = warp 数(1..8), word4[3:0] = 镜像头里的 launch_flags。
inline Cmd launch(uint32_t pc, uint32_t num_warps, uint32_t launch_flags,
                  uint16_t sig = SEM_NONE, uint16_t wait = SEM_NONE, uint8_t flags = 0)
{
    Cmd c = make(kOpLaunch, 5, flags, sig, wait);
    c.words[2] = pc;
    c.words[3] = num_warps & 0xFFu;
    c.words[4] = launch_flags;
    return c;
}

inline Cmd fence(uint8_t flags = 0, uint16_t sig = SEM_NONE, uint16_t wait = SEM_NONE)
{
    return make(kOpFence, 2, flags, sig, wait);
}

// word2 = 全局内存地址(必须 >= MMIO_END), word3 = 写入值。
inline Cmd signal(uint32_t addr, uint32_t value, uint8_t flags = 0, uint16_t sig = SEM_NONE)
{
    Cmd c = make(kOpSignal, 4, flags, sig);
    c.words[2] = addr;
    c.words[3] = value;
    return c;
}

// word2 = 地址, word3 = 达标值(判据 *addr >= value)。
inline Cmd wait_mem(uint32_t addr, uint32_t value, uint16_t wait = SEM_NONE, uint8_t flags = 0)
{
    Cmd c = make(kOpWait, 4, flags, SEM_NONE, wait);
    c.words[2] = addr;
    c.words[3] = value;
    return c;
}

// word2[7:0] = IRQ 位号(0..7), 置 IRQ_STATUS[bit]。
inline Cmd irq(uint8_t irq_id, uint8_t flags = 0, uint16_t sig = SEM_NONE)
{
    Cmd c = make(kOpIrq, 3, flags, sig);
    c.words[2] = irq_id;
    return c;
}

// word2[15:0] = 常量区字节偏移, word3[15:0] = N, 随后 N 个数据字。长度 = 4+N。
inline Cmd params(uint32_t dst_off, const std::vector<uint32_t>& data,
                  uint16_t sig = SEM_NONE, uint16_t wait = SEM_NONE, uint8_t flags = 0)
{
    Cmd c = make(kOpParams, uint16_t(4 + data.size()), flags, sig, wait);
    c.words[2] = dst_off;
    c.words[3] = uint32_t(data.size());
    for (size_t i = 0; i < data.size(); ++i) c.words[4 + i] = data[i];
    return c;
}

// 描述符按 CMDS §6.9 排: 16 字。注意 word0/word1 是**通用头**而不是描述符字段——
// RTL 侧 cmd_w[1] 一律当 {signal_id, wait_id} 解释(cp.sv 的 sig_q/wait_q),
// 所以 desc[0] 只保留 flags 字节、desc[1] 被 sig/wait 覆盖, 真正的描述符从 desc[2] 开始。
inline Cmd gemm(const uint32_t desc[16], uint16_t sig = SEM_NONE, uint16_t wait = SEM_NONE)
{
    Cmd c;
    c.words.assign(desc, desc + 16);
    c.words[0] = (16u << 16) | (c.words[0] & 0xFF00u) | kOpGemm;
    c.words[1] = (uint32_t(sig) << 16) | wait;
    return c;
}

// 2D 命令(GFX.md §4): 0x10..0x14 长度固定, 0x15..0x17 由参数个数决定。
inline Cmd two_d(uint8_t op, const std::vector<uint32_t>& args,
                 uint16_t sig = SEM_NONE, uint16_t wait = SEM_NONE, uint8_t flags = 0)
{
    static const int kFixedLen[5] = {6, 9, 8, 4, 2};      // FILL / BLIT / DRAW / SET_REG / FLUSH
    const size_t len = (op >= kOp2dFill && op <= kOp2dFlush) ? size_t(kFixedLen[op - kOp2dFill])
                                                             : 2 + args.size();
    Cmd c = make(op, uint16_t(len), flags, sig, wait);
    for (size_t i = 0; i < args.size() && 2 + i < len; ++i) c.words[2 + i] = args[i];
    return c;
}

// 3D 命令(GFX.md §10.4): 长度固定 4/6/8, 与 two_d 共用 word0/word1 头。
// vtx 布局是 8×f32 = 32B {x,y,z,w,r,g,b,a}, 格式/图元选择放在 word4 的低/高字节。
inline Cmd three_d(uint8_t op, const std::vector<uint32_t>& args,
                   uint16_t sig = SEM_NONE, uint16_t wait = SEM_NONE, uint8_t flags = 0)
{
    static const int kFixedLen[3] = {4, 6, 8};           // SET_REG / CLEAR / DRAW
    const size_t len = (op >= kOp3dSetReg && op <= kOp3dDraw) ? size_t(kFixedLen[op - kOp3dSetReg])
                                                              : 2 + args.size();
    Cmd c = make(op, uint16_t(len), flags, sig, wait);
    for (size_t i = 0; i < args.size() && 2 + i < len; ++i) c.words[2 + i] = args[i];
    return c;
}

// 3D_SET_REG: 引擎寄存器(偏移见 GFX.md §10.3)
inline Cmd three_d_set_reg(uint32_t off, uint32_t value, uint16_t sig = SEM_NONE, uint16_t wait = SEM_NONE)
{
    return three_d(kOp3dSetReg, {off, value}, sig, wait);
}

// 3D_CLEAR: 清颜色 + 深度(DEPTH_BASE=0 时只清颜色)
inline Cmd three_d_clear(uint32_t color, uint32_t depth_bits = 0, uint16_t sig = SEM_NONE,
                         uint16_t wait = SEM_NONE)
{
    return three_d(kOp3dClear, {color, depth_bits, 0, 0}, sig, wait);
}

// 3D_DRAW: 顶点缓冲是裁剪空间齐次顶点(GFX.md §10.2); flags bit0 = 裁剪框使能
inline Cmd three_d_draw(uint32_t vtx_addr, uint32_t vtx_count, uint8_t vtx_fmt = 0,
                        uint8_t prim = 0, bool clip_en = false, uint16_t sig = SEM_NONE,
                        uint16_t wait = SEM_NONE)
{
    return three_d(kOp3dDraw,
                   {vtx_addr, vtx_count, uint32_t(vtx_fmt) | (uint32_t(prim) << 8),
                    clip_en ? 1u : 0u, 0, 0},
                   sig, wait);
}

}  // namespace cmd
}  // namespace gpu
