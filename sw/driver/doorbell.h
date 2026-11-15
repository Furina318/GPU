// sw/driver/doorbell.h —— "提交 → 敲门 → 等 CP 空闲" 的标准动作
//
// 这里的三个函数就是全部协议面:
//   ring_sync_tail(port, tail)   CMD_TAIL := 环内绝对地址(注意不是偏移!)
//   ring_kick(port)              DOORBELL := 1
//   wait_idle(port, max_cycles)  轮询 CP_STATUS, 0=IDLE 1=ERROR -1=读失败 -2=超时

#pragma once

#include <cstdint>

#include "driver/cp_port.h"

namespace gpu {
namespace driver {

inline void ring_sync_tail(CpPort& port, uint32_t tail_addr)
{
    port.mmio_write(kRegCmdTail, tail_addr);
}

inline void ring_kick(CpPort& port)
{
    port.mmio_write(kRegDoorbell, 1u);
}

// 返回值: 0 = CP 回到 IDLE, 1 = CP 报错(CP_ERROR != 0), -1 = MMIO 读失败, -2 = 超时
inline int wait_idle(CpPort& port, uint64_t max_cycles, uint32_t* status_out = nullptr)
{
    uint32_t seen = 0;
    for (uint64_t i = 0; i < max_cycles; ++i) {
        const uint32_t st = port.mmio_read(kRegStatus);
        seen = st;
        if (st & kStatusError) break;
        if (st & kStatusIdle) { if (status_out) *status_out = st; return 0; }
        port.tick(4);
    }
    if (status_out) *status_out = seen;
    return (seen & kStatusError) ? 1 : -2;
}

// 把环的当前 tail 交给 CP 并等它跑完(一次敲门)
inline int flush(CpPort& port, uint32_t tail_addr, uint64_t max_cycles, uint32_t* status_out = nullptr)
{
    ring_sync_tail(port, tail_addr);
    ring_kick(port);
    return wait_idle(port, max_cycles, status_out);
}

}  // namespace driver
}  // namespace gpu
