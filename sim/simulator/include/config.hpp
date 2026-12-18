#pragma once

#include <cstdint>
#include <cstring>
#include <vector>

#include "generated/gpu_config.h"
#include "generated/autoconf.h"

namespace simu {
using gpu::cfg::WARP_SIZE;
using gpu::cfg::NUM_SM;
using gpu::cfg::WARPS_PER_SM;
using gpu::cfg::MAX_WARPS;
using gpu::cfg::NUM_GPR;
using gpu::cfg::NUM_PRED;
using gpu::cfg::SIMT_STACK_DEPTH;
using gpu::cfg::INSTR_SRAM_SIZE;
using gpu::cfg::CONST_BASE;
using gpu::cfg::FB_BASE;
using gpu::cfg::MMIO_BASE;
using gpu::cfg::DDR_BASE;
inline constexpr int SHARED_SIZE = gpu::cfg::SHARED_MEM_SIZE;

#ifdef CONFIG_SIM_SHARED_CONFLICTS
inline constexpr bool DEFAULT_SHARED_CONFLICTS = true;
#else
inline constexpr bool DEFAULT_SHARED_CONFLICTS = false;
#endif
#ifdef CONFIG_SIM_STRICT_MEM
inline constexpr bool DEFAULT_STRICT_MEM = true;
#else
inline constexpr bool DEFAULT_STRICT_MEM = false;
#endif
}  // namespace simu

struct StackFrame {
    uint32_t recov_pc;
    uint32_t fall_pc;
    uint8_t  mask_full;
    uint8_t  mask_pending;
    bool     pending;
};

struct SimtStack {
    StackFrame frames[simu::SIMT_STACK_DEPTH];
    int top = 0;   // 0 = 空

    bool empty() const { return top == 0; }
    bool full()  const { return top >= simu::SIMT_STACK_DEPTH; }

    void push(const StackFrame& f) { frames[top++] = f; }
    StackFrame pop() { return frames[--top]; }
    StackFrame& peek() { return frames[top - 1]; }
};
