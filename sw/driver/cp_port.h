// sw/driver/cp_port.h —— 驱动看到的"CP 平台"最小接口

#pragma once

#include "generated/gpu_config.h"

#include <cstdint>

namespace gpu {
namespace driver {

class CpPort {
public:
    virtual ~CpPort() = default;

    // GPU 地址空间(不可缓存的主存)-------------------------------
    virtual void     poke(uint32_t addr, uint32_t word) = 0;
    virtual uint32_t peek(uint32_t addr) = 0;

    // CP 的 MMIO 窗口(偏移量, 不是绝对地址)---------------------
    virtual void     mmio_write(uint32_t off, uint32_t value) = 0;
    virtual uint32_t mmio_read(uint32_t off) = 0;

    // 推进 cycles 个周期; 事务级模型可以不实现
    virtual void tick(uint32_t cycles) { (void)cycles; }
};

// CP_STATUS 的位(与 cp_regs.sv read_reg 的 CP_STATUS 一致)
enum : uint32_t {
    kStatusIdle  = 1u << gpu::cfg::CP_STATUS_BIT_IDLE,
    kStatusBusy  = 1u << gpu::cfg::CP_STATUS_BIT_BUSY,
    kStatusError = 1u << gpu::cfg::CP_STATUS_BIT_ERROR,
};

// CP 寄存器偏移(与 hw/rtl/defines.vh 一致, 只列驱动会用到的)
enum : uint32_t {
    kRegStatus        = gpu::cfg::MMIO_CP_STATUS,
    kRegError         = gpu::cfg::MMIO_CP_ERROR,
    kRegCmdHead       = gpu::cfg::MMIO_CMD_HEAD,
    kRegCmdTail       = gpu::cfg::MMIO_CMD_TAIL,
    kRegDoorbell      = gpu::cfg::MMIO_DOORBELL,
    kRegIrqStatus     = gpu::cfg::MMIO_IRQ_STATUS,
    kRegIrqEnable     = gpu::cfg::MMIO_IRQ_ENABLE,
    kRegSmDone        = gpu::cfg::MMIO_SM_DONE,
    kRegSemBase       = gpu::cfg::MMIO_SEM_BASE,
    kRegQueueBase     = gpu::cfg::MMIO_CMD_QUEUE_BASE,
    kRegQueueSize     = gpu::cfg::MMIO_CMD_QUEUE_SIZE,
    kRegFbBase        = gpu::cfg::MMIO_FB_BASE,
    kRegReset         = gpu::cfg::MMIO_CP_RESET,
    kRegTimeoutCycles = gpu::cfg::MMIO_TIMEOUT_CYCLES,
    kRegSmKernelMask  = gpu::cfg::MMIO_SM_KERNEL_MASK,
    kReg3dStatus      = gpu::cfg::MMIO_3D_STATUS,   // GFX.md §10.7: 与 2D_STATUS 同编码
    kReg3dError       = gpu::cfg::MMIO_3D_ERROR,
};

}  // namespace driver
}  // namespace gpu
