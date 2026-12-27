// sw/api/gpu_api.h —— 驱动层

#pragma once

#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

#include "driver/cmd_builder.h"
#include "driver/cp_port.h"
#include "driver/doorbell.h"
#include "driver/mem_loader.h"
#include "driver/ring.h"

namespace gpu {
namespace api {

class Gpu {
public:
    // 常规大小: 队列在 CMD_QUEUE_BASE, 4KB(CP 复位默认 QUEUE_SIZE)
    explicit Gpu(driver::CpPort& port,
                 uint32_t queue_base = cmd::QUEUE_BASE,
                 uint32_t queue_size = cmd::QUEUE_SIZE)
        : port_(port), ring_(queue_base, queue_size, cmd::QUEUE_PAD)
    {
        ring_.set_tail(queue_base);
    }

    // 配置

    // 把队列几何告诉 CP(CMD_QUEUE_BASE / CMD_QUEUE_SIZE 只能在 IDLE 且末条命令之后改)
    bool configure_queue(uint32_t base, uint32_t size)
    {
        port_.mmio_write(driver::kRegQueueBase, base);
        port_.mmio_write(driver::kRegQueueSize, size);
        ring_ = driver::Ring(base, size, cmd::QUEUE_PAD);
        ring_.set_tail(base);
        pending_ = 0;
        return true;
    }

    // 把环回卷到基址(head := tail := base), 逐帧 demo 用得到
    void rewind()
    {
        ring_.rewind_local();
        pending_ = 0;
        port_.mmio_write(driver::kRegCmdHead, ring_.base());
        port_.mmio_write(driver::kRegCmdTail, ring_.base());
    }

    uint32_t tail() const { return ring_.tail(); }
    // 默认并发 warp 数(launch() 未显式给时用; 逐帧 demo 用它设 --warps)
    void set_warps(uint32_t w) { warps_ = w; }
    uint32_t warps() const { return warps_; }
    uint32_t base() const { return ring_.base(); }
    const std::string& error() const { return err_; }

    //数据上传

    bool upload(const std::vector<uint32_t>& words, uint32_t addr)
    {
        driver::upload_words(port_, addr, words);
        return true;
    }
    bool upload(const std::vector<uint8_t>& bytes, uint32_t addr)
    {
        driver::upload_bytes(port_, addr, bytes);
        return true;
    }

    // 命令

    // Single producer, synchronous flush. Never publish a full ring as HEAD == TAIL.
    bool fits(const cmd::Cmd& c, uint32_t following_bytes = 0) const {
        return pending_ + ring_.span(c) + following_bytes < ring_.size();
    }

    // 只排队, 不敲门(调用方自己决定什么时候 flush)
    bool push(const cmd::Cmd& c)
    {
        err_.clear();
        const auto bytes = ring_.span(c);
        if (pending_ + bytes >= ring_.size()) { err_ = "命令环空间不足，请先提交"; return false; }
        if (ring_.push(c, [this](uint32_t a, uint32_t v) { port_.poke(a, v); })) {
            pending_ += bytes;
            return true;
        }
        err_ = ring_.error();
        return false;
    }

    // 只上传、校验并排队。可紧跟 launch，完成前不得复用 src_addr 的镜像区。
    bool enqueue_kernel(const std::string& path, uint32_t src_addr = cmd::IMG_BASE,
                        uint8_t sm_mask = 0x3)
    {
        driver::ImageHeader img;
        const auto ie = driver::load_image(port_, src_addr, path, &img);
        if (ie != driver::ImageError::kOk) { err_ = driver::image_error_name(ie); return false; }
        if (!push(cmd::load_kernel(src_addr, img.size_bytes, sm_mask))) return false;
        image_ = img;
        return true;
    }

    // 装镜像: 铺到 IMG_BASE(可改), 再发一条 LOAD_KERNEL 并等它完成。
    // 成功后镜像头的 entry/flags/size 记在 image() 里, 供 launch() 使用。
    bool load_kernel(const std::string& path,
                     uint32_t src_addr = cmd::IMG_BASE,
                     uint8_t  sm_mask  = 0x3,
                     uint64_t max_cycles = 20'000'000)
    {
        if (!enqueue_kernel(path, src_addr, sm_mask)) return false;
        last_rc_ = flush_and_wait(max_cycles);
        if (last_rc_) { err_ = "LOAD_KERNEL 失败(rc=" + std::to_string(last_rc_) + ")"; return false; }
        return true;
    }

    // 一次内核启动: 可选 PARAMS(常量区) + LAUNCH
    bool launch(const std::vector<uint32_t>& params,
                uint16_t signal_id = cmd::SEM_NONE, uint16_t wait_id = cmd::SEM_NONE,
                int num_warps = 0, uint32_t launch_flags = 0xFFFF'FFFFu,
                uint32_t const_off = 0, uint8_t command_flags = 0)
    {
        const uint32_t warps  = num_warps > 0 ? uint32_t(num_warps) : warps_;
        const uint32_t flags  = (launch_flags == 0xFFFF'FFFFu) ? image_.flags : launch_flags;
        const auto call = cmd::launch(image_.entry_off, warps, flags, signal_id, wait_id, command_flags);
        if (!params.empty()) {
            auto p = cmd::params(const_off, params);
            if (cmd::pack_line(p, call)) return push(p);
            if (!fits(p, cmd::QUEUE_PAD)) { err_ = "命令环放不下 PARAMS 和 LAUNCH"; return false; }
            if (!push(p)) return false;
        }
        return push(call);
    }

    // 追加一条 WAIT: 等 SEM[sem_addr] >= value(内核完成信号量的规范用法)
    bool wait_sem(uint32_t sem_addr, uint32_t value)
    {
        return push(cmd::wait_mem(sem_addr, value));
    }

    // 同步

    // 把当前 tail 交给 CP, 敲一次门, 等它回到 IDLE
    // 返回: 0 成功, 1 CP 报错, -2 超时
    int flush_and_wait(uint64_t max_cycles = 20'000'000)
    {
        uint32_t st = 0;
        last_rc_ = driver::flush(port_, ring_.tail(), max_cycles, &st);
        last_status_ = st;
        if (!last_rc_) pending_ = 0;
        return last_rc_;
    }

    int      last_rc() const { return last_rc_; }
    uint32_t last_status() const { return last_status_; }
    const driver::ImageHeader& image() const { return image_; }

    // 出错时的一屏诊断(与 RTL TB 的 flush_and_wait 打印的内容一致)
    void dump(std::FILE* out = stderr) const
    {
        std::fprintf(out,
            "CP 诊断: STATUS=0x%08x ERROR=0x%08x HEAD=0x%08x TAIL=0x%08x SEM_DONE=0x%08x\n",
            port_.mmio_read(driver::kRegStatus), port_.mmio_read(driver::kRegError),
            port_.mmio_read(driver::kRegCmdHead), port_.mmio_read(driver::kRegCmdTail),
            port_.mmio_read(driver::kRegSmDone));
    }

private:
    driver::CpPort& port_;
    driver::Ring    ring_;
    driver::ImageHeader image_;
    std::string     err_;
    uint32_t        warps_ = 4;
    uint32_t        pending_ = 0;
    int             last_rc_ = 0;
    uint32_t        last_status_ = 0;
};

}  // namespace api
}  // namespace gpu
