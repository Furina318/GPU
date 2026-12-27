#pragma once

// CP(命令处理器): 命令环 → 校验(CMDS §2.4)→ 执行 → 依赖/信号量 → 完成判定(§4.3)。
// shader 核在 machine.hpp(shader/);矩阵引擎的 v1 与 2D 引擎(2D-engine/)由本类驱动。

#include "config.hpp"
#include "gfx2d.hpp"
#include "gfx3d.hpp"
#include "machine.hpp"

#include <cstdint>
#include <functional>
#include <string>
#include <vector>

namespace simu {

constexpr uint32_t CMD_QUEUE_BASE_DEFAULT = gpu::cfg::CMD_QUEUE_BASE;
constexpr uint32_t CMD_QUEUE_SIZE_DEFAULT = gpu::cfg::CMD_QUEUE_SIZE;
constexpr uint32_t SEM_BASE_DEFAULT = gpu::cfg::SEM_BASE;
constexpr uint16_t SEM_NONE = gpu::cfg::SEM_NONE;

// CMDS §8.1
enum class CpErr : uint32_t {
    NO_ERROR = gpu::cfg::CPERR_NONE,
    CMD_ERROR = gpu::cfg::CPERR_CMD,
    LAUNCH_REJECT = gpu::cfg::CPERR_LAUNCH_REJECT,
    BUS_ERROR = gpu::cfg::CPERR_BUS,
    TIMEOUT = gpu::cfg::CPERR_TIMEOUT,
    ILLEGAL_STATE = gpu::cfg::CPERR_ILLEGAL_STATE,
    STALE_SM_ERROR = gpu::cfg::CPERR_STALE_SM_ERROR,
    // 7..15 是文档保留区, 这里占 7 与 8 并在 CMDS §8.1 表里登记:
    // SM 架构错误本身没有 CP 错误码(权威信息在 SM*_ERROR/FAULT_PC, §8.3), 但 §4.3 要求
    // "任一 SM 出错 ⇒ 置 CP_ERROR", 所以需要一个取值把 CP 标成错误态。
    SM_FAULT = gpu::cfg::CPERR_SM_FAULT,
    // 引擎(2D)命令失败: 细节在引擎自己的错误寄存器(2D_ERROR), CP 只标记"有引擎失败过"
    // —— 与 SM_FAULT 对称, 见 GFX.md §7.3。
    ENGINE_FAULT = gpu::cfg::CPERR_ENGINE_FAULT,
};
const char* cp_err_name(CpErr e);
const char* cmd_opcode_name(uint8_t opcode);

// 命令 opcode(CMDS §3)
using gpu::cfg::CMD_NOP;
using gpu::cfg::CMD_WRITE_REG;
using gpu::cfg::CMD_READ_REG;
using gpu::cfg::CMD_LOAD_KERNEL;
using gpu::cfg::CMD_LAUNCH;
using gpu::cfg::CMD_FENCE;
using gpu::cfg::CMD_SIGNAL;
using gpu::cfg::CMD_WAIT;
using gpu::cfg::CMD_IRQ;
using gpu::cfg::CMD_PARAMS;
using gpu::cfg::CMD_GEMM;
using gpu::cfg::CMD_3D_SET_REG;
using gpu::cfg::CMD_3D_CLEAR;
using gpu::cfg::CMD_3D_DRAW;

// 一条命令的摘要(启动时打印 / 日志)
struct CmdInfo {
    uint32_t    addr = 0;                 // 命令在队列里的全局地址
    uint8_t     opcode = 0;
    uint8_t     flags = 0;
    uint16_t    len = 0;
    uint16_t    signal_id = SEM_NONE;
    uint16_t    wait_id = SEM_NONE;
    std::string summary;                  // 人读一行
};

class CommandProcessor {
public:
    explicit CommandProcessor(Machine& m)
        : machine_(m), gfx_(m.mem, &m.fb_base, &m.fb_size),
          gfx3_(m.mem, &m.fb_base, &m.fb_size) { machine_.attach_cp(this); }

    // ── 驱动侧: 往环形队列里追加命令 ──
    bool submit(const std::vector<uint32_t>& words, std::string* err);
    bool submit_nop(uint32_t words_len, std::string* err);
    bool submit_write_reg(uint32_t addr, uint32_t value, std::string* err);
    bool submit_read_reg(uint32_t addr, uint32_t dst_addr, std::string* err);
    bool submit_load_kernel(uint32_t src_addr, uint32_t size_bytes, uint8_t sm_mask, std::string* err);
    bool submit_launch(uint32_t kernel_pc, uint32_t num_warps, uint32_t launch_flags,
                       uint16_t signal_id, uint16_t wait_id, std::string* err);
    bool submit_fence(std::string* err);
    bool submit_signal(uint32_t sem_addr, uint32_t value, std::string* err);
    bool submit_wait(uint32_t sem_addr, uint32_t value, std::string* err);
    bool submit_irq(uint8_t irq_id, std::string* err);
    bool submit_params(uint32_t dst_off, const std::vector<uint32_t>& params, std::string* err);
    bool submit_gemm(const uint32_t desc[16], std::string* err);
    // 2D 命令(GFX.md §4): params 是 word2 起的参数,长度由 opcode 决定
    bool submit_2d(uint8_t opcode, const std::vector<uint32_t>& params,
                   uint16_t signal_id, uint16_t wait_id, std::string* err,
                   uint8_t flags = 0);
    // 3D 命令(GFX.md §10.4): 长度 4/6/8
    bool submit_3d(uint8_t opcode, const std::vector<uint32_t>& params,
                   uint16_t signal_id, uint16_t wait_id, std::string* err);

    // 驱动写完 tail 后写 DOORBELL(CMDS §2.1);这里等价于直接触发处理
    void doorbell();

    // 驱动契约(CMDS §2 / SPEC §2): 每条命令补齐到 N 字节边界(N 必须是 4 的倍数且 ≤ 环大小)。
    // 补齐用一条 NOP 命令 ⇒ 每条命令之后 tail 都落在边界上, 环回绕时就永远有 ≥ 一个完整块的
    // 空间可以填 NOP(§6.1 要求 NOP ≥ 2 字 ⇒ 剩 4 字节时没有任何合法填法)。
    // 默认 0 = 不补齐(CP 自己的边界测试要精确控制队列占用)。
    void set_submit_pad(uint32_t bytes) { submit_pad_ = (bytes >= 8 && (bytes & 3u) == 0) ? bytes : 0; }
    uint32_t submit_pad() const { return submit_pad_; }

    // 处理队列: run_kernels=false 时遇到 LAUNCH 就停下(内核交给调试器单步)
    int  process(bool run_kernels, std::string* err);
    bool launch_pending() const { return launch_pending_; }
    void set_stats_hook(std::function<void(const RunStats&)> f) { stats_hook_ = std::move(f); }
    void set_launch_hook(std::function<void()> f) { launch_hook_ = std::move(f); }
    bool finish_launch(std::string* err);      // 内核跑完后的收尾 + 继续处理后续命令

    // ── MMIO 里属于 CP/引擎的寄存器(CMDS §7) ──
    uint32_t read_reg(uint32_t off);
    // `from_cmd=true` ⇒ 这次写来自 `WRITE_REG` 命令的执行路径(时机/取值的错误已经在命令路径报过);
    // 默认 `false` ⇒ host 直接写 MMIO。两条路径对 `CMD_QUEUE_BASE/SIZE` 的**时机**处理不同:
    // 命令路径报 `ILLEGAL_STATE`,host 直写路径静默忽略(CMDS §2.1/§6.2,RTL 侧是 `cp_regs.sv` 的 `ext_wr_now` 门控)。
    void     write_reg(uint32_t off, uint32_t v, bool from_cmd = false);
    void     reset();                          // CP_RESET(§7.3)
    void     on_sm_error(int smid);
    void     set_timeout_cycles(uint32_t c) { timeout_cycles_ = c ? c : gpu::cfg::CP_TIMEOUT_CYCLES; }

    uint32_t status() const;                   // CP_STATUS: bit0 IDLE, bit1 BUSY, bit2 ERROR
    bool     in_error() const { return err_ != CpErr::NO_ERROR || sm_fault_; }
    bool     idle() const { return !machine_.active() && !in_error(); }
    // "CP IDLE 且队列为空" —— RTL 的 `idle_i`;CMDS §2.1 要求改 `CMD_QUEUE_BASE/SIZE` 必须满足它。
    // 与 `status()` 的 bit0 是同一个判据(内核没在跑、没有待收尾的 LAUNCH、队列空、无错误)。
    bool     idle_and_empty() const {
        return !machine_.active() && !launch_pending_ && queue_empty() && !in_error();
    }
    CpErr    error() const { return err_; }
    const std::string& error_detail() const { return err_detail_; }
    bool     sm_fault() const { return sm_fault_; }
    int      sm_fault_id() const { return sm_fault_id_; }

    uint32_t queue_base() const { return queue_base_; }
    uint32_t queue_size() const { return queue_size_; }
    uint32_t head() const { return head_; }
    uint32_t tail() const { return tail_; }
    uint32_t sem_base() const { return sem_base_; }
    uint32_t timeout_cycles() const { return timeout_cycles_; }
    uint32_t irq_status() const { return irq_status_; }
    uint32_t irq_enable() const { return irq_enable_; }
    uint64_t cmds_done() const { return cmds_done_; }

    const std::vector<CmdInfo>& history() const { return history_; }

    // 2D 引擎(GFX.md): 状态/错误经 MMIO 0x68/0x6C 暴露, 这里给参考模型与测试直接访问
    Gfx2D&       gfx() { return gfx_; }
    const Gfx2D& gfx() const { return gfx_; }
    // 3D 引擎(GFX.md §10): 状态/错误经 MMIO 0x70/0x74 暴露
    Gfx3D&       gfx3() { return gfx3_; }
    const Gfx3D& gfx3() const { return gfx3_; }

    // 矩阵引擎
    uint32_t gemm_status() const;
    uint32_t gemm_error() const { return gemm_error_; }
    uint64_t gemm_ops() const { return gemm_ops_; }
    uint32_t gemm_cmds() const { return gemm_cmds_; }

private:
    bool     set_err(CpErr e, const std::string& why);
    bool     writable_reg(uint32_t off) const;
    uint32_t qread(uint32_t addr);
    void     qwrite(uint32_t addr, uint32_t v);
    uint32_t sem_read(uint32_t id);
    void     sem_add(uint32_t id);
    bool     check_wait(uint16_t wait_id, const CmdInfo& ci);
    void     signal_done(uint16_t signal_id, uint32_t cmd_addr);
    bool     exec_cmd(CmdInfo& ci, const uint32_t* w);
    bool     exec_load_kernel(const uint32_t* w);
    bool     exec_launch(const uint32_t* w, CmdInfo& ci);
    bool     exec_gemm(const uint32_t* w, CmdInfo& ci);
    bool     exec_2d(uint8_t opcode, CmdInfo& ci, const uint32_t* w);
    bool     exec_3d(uint8_t opcode, CmdInfo& ci, const uint32_t* w);
    bool     queue_full_for(uint64_t bytes);
    bool     complete_launch(std::string* err);
    void     set_irq(uint32_t bit);
    bool     queue_empty() const { return head_ == tail_; }
    bool     exec_is_last_ = false;   // 正在执行的命令是队列里最后一条(§2.1 的 "队列为空" 判据)

    Machine&   machine_;
    uint32_t   queue_base_ = CMD_QUEUE_BASE_DEFAULT;
    uint32_t   queue_size_ = CMD_QUEUE_SIZE_DEFAULT;
    uint32_t   sem_base_   = SEM_BASE_DEFAULT;
    uint32_t   timeout_cycles_ = gpu::cfg::CP_TIMEOUT_CYCLES;      // ≈5ms @200MHz
    uint32_t   head_ = queue_base_, tail_ = CMD_QUEUE_BASE_DEFAULT;
    uint32_t   irq_status_ = 0, irq_enable_ = 0;
    CpErr      err_ = CpErr::NO_ERROR;
    std::string err_detail_;
    bool       sm_fault_ = false;
    int        sm_fault_id_ = -1;
    bool       launch_pending_ = false;
    bool       pending_async_ = false;
    uint32_t   pending_signal_ = SEM_NONE;
    uint32_t   pending_addr_ = 0;
    uint64_t   cmds_done_ = 0;
    uint32_t   submit_pad_ = 0;        // 驱动侧命令补齐粒度(见 set_submit_pad)
    std::vector<CmdInfo> history_;

    std::function<void()> launch_hook_;
    std::function<void(const RunStats&)> stats_hook_;
    Gfx2D      gfx_;                 // 2D 引擎(GFX.md): 与 machine_.fb_base/fb_size 共享帧缓冲几何
    Gfx3D      gfx3_;                // 3D 引擎(GFX.md §10): 同一块帧缓冲 + 独立深度缓冲
    bool       gemm_busy_ = false, gemm_done_ = false;
    uint32_t   gemm_error_ = 0;
    uint64_t   gemm_ops_ = 0;
    uint32_t   gemm_cmds_ = 0;
};

}  // namespace simu
