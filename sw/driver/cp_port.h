// sw/driver/cp_port.h —— 驱动看到的"CP 平台"最小接口

#pragma once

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
    kStatusIdle  = 1u << 0,
    kStatusBusy  = 1u << 1,
    kStatusError = 1u << 2,
};

// CP 寄存器偏移(与 hw/rtl/defines.vh 一致, 只列驱动会用到的)
enum : uint32_t {
    kRegStatus        = 0x00,
    kRegError         = 0x04,
    kRegCmdHead       = 0x08,
    kRegCmdTail       = 0x0C,
    kRegDoorbell      = 0x10,
    kRegIrqStatus     = 0x14,
    kRegIrqEnable     = 0x18,
    kRegSmDone        = 0x1C,
    kRegSemBase       = 0x28,
    kRegQueueBase     = 0x2C,
    kRegQueueSize     = 0x30,
    kRegFbBase        = 0x38,
    kRegReset         = 0x40,
    kRegTimeoutCycles = 0x44,
    kRegSmKernelMask  = 0x48,
    kReg3dStatus      = 0x70,   // GFX.md §10.7: 与 2D_STATUS 同编码
    kReg3dError       = 0x74,
};

}  // namespace driver
}  // namespace gpu
