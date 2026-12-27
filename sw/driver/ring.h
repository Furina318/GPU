// sw/driver/ring.h —— 环形命令队列的序列化器(与后端无关)
//
// 队列的第一条不变式(CMDS §2.1): **一条命令不得跨过环末尾**。装不下就先写一条
// 占满剩余空间的 NOP, 让 CP 的 HEAD 自然走到 base+size 再绕回 base。
// 第二条(CMDS §2): 每条命令之后补一条 NOP 到 pad 边界(默认 64B), 这样"剩余空间"
// 永远是 pad 的整数倍, 回绕填充永远不会小于一条命令的下限。
//
// 这两条以前在三个地方各写了一遍:
//   · sim/simulator/src/cp.cpp   CommandProcessor::submit()
//   · sim/run-sim/tb_main.cpp    struct Queue{wrap_if_needed, write_nop, push}
//   · sim/simulator/tests/run_tests.py(靠日志字符串断言回绕确实发生)
// 现在只有这一份实现; 两个前端只需要给一个 `poke(addr, word)` 的可调用体。
//
// 用法(CP 参考模型):
//     Ring ring(queue_base_, queue_size_, submit_pad_);
//     ring.set_tail(tail_);
//     if (!ring.push(cmd, [&](uint32_t a, uint32_t v) { qwrite(a, v); })) { ...共 ring.error()... }
//     tail_ = ring.tail();
//
// 注意 tail 由**调用方持有**: CP 模型里它是 CP 的 CMD_TAIL 寄存器, TB 里它是
// host 侧的 off+base。Ring 只负责算, 不负责存, 避免出现"两份 tail"。

#pragma once

#include <cstdint>
#include <string>

#include "driver/cmd_builder.h"

namespace gpu {
namespace driver {

class Ring {
public:
    Ring(uint32_t base, uint32_t size, uint32_t pad = cmd::QUEUE_PAD)
        : base_(base), size_(size), pad_(pad) {}

    uint32_t base() const { return base_; }
    uint32_t size() const { return size_; }
    uint32_t pad()  const { return pad_; }
    void set_pad(uint32_t pad) { pad_ = pad; }

    uint32_t tail() const { return tail_; }
    void     set_tail(uint32_t tail) { tail_ = tail; }

    // 把环回卷到基址(只动本对象的 tail; MMIO 里的 HEAD/TAIL 由调用方写)
    void rewind_local() { tail_ = base_; }

    // 环内偏移(0..size)
    uint32_t off() const { return (tail_ - base_ + size_) % size_; }

    // 从 off 起还剩多少字节
    uint32_t room() const { return size_ - off(); }

    const std::string& error() const { return error_; }

    // 本次 push 是否发生过回绕(调用方据此打日志/统计)
    bool     wrapped() const { return wrapped_; }
    uint32_t wrapped_at() const { return wrapped_at_; }
    uint32_t wrapped_words() const { return wrapped_words_; }

    // Include the NOP at the end of the ring when the command must wrap.
    uint64_t span(const cmd::Cmd& c) const {
        const uint64_t bytes = c.words.size() * 4ull;
        const uint64_t padded = bytes + padding(off(), bytes);
        return padded <= room() ? padded : room() + bytes + padding(0, bytes);
    }

    // 写一条命令(命令 + 回绕填充 + pad 填充)。poke 必须能写任意 4B 对齐的字。
    // 失败(剩余空间放不下填充 NOP)时返回 false, 详情见 error(); tail 不变。
    template <class Poke>
    bool push(const cmd::Cmd& c, Poke&& poke)
    {
        wrapped_ = false;
        if (c.words.size() > size_/4) { error_ = "命令超过队列大小"; return false; }
        const uint32_t words = uint32_t(c.words.size());
        if (words < 2) { error_ = "命令至少 2 个字(CMDS §2.2)"; return false; }
        const uint32_t bytes = words * 4u;

        // pad 是先算出来的: 因为"够不够放"要按 命令+pad 一起算。
        // 补齐点由"命令结束后的环内偏移"决定(与 base 是否对齐无关)
        uint32_t pad = padding(off(), bytes);

        // 回绕检查: 命令和它的 pad 都必须落在本圈之内
        if (uint64_t(bytes) + pad > room()) {
            pad = padding(0, bytes);
            if (uint64_t(bytes) + pad > size_) { error_ = "命令和填充超过队列大小"; return false; }
            if (!fill_to_end(poke)) return false;
        }

        uint32_t t = off();
        for (uint32_t i = 0; i < words; ++i) poke(base_ + t + i * 4u, c.words[i]);
        t += bytes;

        if (pad) { write_nop(base_ + t, pad / 4u, poke); t += pad; }

        tail_ = base_ + (t % size_);         // t == size_ 时正好绕回 base
        return true;
    }

    // 直接写一条占满 nop_words 的 NOP(tb/demo 的"把环推到末尾"用得上)
    template <class Poke>
    static void write_nop(uint32_t at, uint32_t nop_words, Poke&& poke)
    {
        if (nop_words < 2) return;
        poke(at, (nop_words << 16) | uint32_t(cmd::kOpNop));
        poke(at + 4, (uint32_t(cmd::SEM_NONE) << 16) | cmd::SEM_NONE);  // signal_id / wait_id = 无
        for (uint32_t i = 2; i < nop_words; ++i) poke(at + i * 4u, 0u);
    }

private:
    uint32_t padding(uint32_t offset, uint64_t bytes) const {
        uint32_t pad = pad_ ? (pad_ - ((offset + bytes) % pad_)) % pad_ : 0;
        return pad == 4 ? pad + pad_ : pad; // 4 字节放不下 NOP
    }

    // 用一条 NOP 填满本圈剩余空间, 然后把 tail 绕回 base
    template <class Poke>
    bool fill_to_end(Poke&& poke)
    {
        const uint32_t rest = room();
        if (rest < 8) {                                  // 连 2 字 NOP 都放不下
            error_ = "队列尾部剩 " + std::to_string(rest) +
                     " 字节, 放不下 NOP 填充(建议 queue_size 是 8 的倍数)";
            return false;
        }
        wrapped_ = true;
        wrapped_at_ = base_ + off();
        wrapped_words_ = rest / 4u;
        write_nop(wrapped_at_, wrapped_words_, poke);
        tail_ = base_;
        return true;
    }

    uint32_t base_, size_, pad_;
    uint32_t tail_ = 0;
    bool     wrapped_ = false;
    uint32_t wrapped_at_ = 0, wrapped_words_ = 0;
    std::string error_;
};

}  // namespace driver
}  // namespace gpu
