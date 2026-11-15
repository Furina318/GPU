#pragma once
// sim/simulator/src/sim_port.hpp —— 把 ISA 参考模型接到 sw/driver 的 CpPort 上
//
// 参考模型这一侧没有"周期"和"AxiLite 时序":
//   内存  = Machine::mem(ld_global/st_global)
//   寄存器 = CommandProcessor::read_reg/write_reg(按 MMIO 偏移)
//   时间  = 函数调用本身, tick() 保持基类的空实现
//
// 有了它,sw/driver/{mem_loader,doorbell,ring,gpu_api} 就能同时跑在
// 参考模型和 RTL 协同仿真两个后端上(见 sw/driver/README.md §2 的差异表)。

#include "cp.hpp"
#include "machine.hpp"

#include "driver/cp_port.h"

namespace simu {

class SimPort final : public gpu::driver::CpPort {
public:
    SimPort(Machine& gpu, CommandProcessor& cp) : gpu_(gpu), cp_(cp) {}

    void poke(uint32_t addr, uint32_t word) override { gpu_.mem.st_global(addr, word); }
    uint32_t peek(uint32_t addr) override { return gpu_.mem.ld_global(addr); }

    void mmio_write(uint32_t off, uint32_t v) override { cp_.write_reg(off, v); }
    uint32_t mmio_read(uint32_t off) override { return cp_.read_reg(off); }

private:
    Machine& gpu_;
    CommandProcessor& cp_;
};

}  // namespace simu
