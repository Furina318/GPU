#pragma once

#include "tinygpt.hpp"
#include "driver/cmd_builder.h"

#include <stdexcept>
#include <unordered_map>

namespace tinygpt {

// 两个后端共用布局和描述符。模型在一次请求内保持不变，权重仅上传一次。
class GemmLayout {
    static constexpr uint32_t base = gpu::cfg::DDR_BASE;
public:
    static constexpr uint32_t a_addr = base + 0x280000;
    static constexpr uint32_t c_addr = base + 0x2c0000;
private:
    std::unordered_map<const Linear*, uint32_t> addresses;

    template<class Store>
    static void store(uint32_t addr, const std::vector<int8_t>& data, Store poke) {
        if (data.size() % 4) throw std::invalid_argument("INT8 data must fill whole words");
        for (size_t i = 0; i < data.size(); i += 4) {
            uint32_t word = 0;
            for (int j = 0; j < 4; ++j)
                word |= uint32_t(uint8_t(data[i+j])) << (8*j);
            poke(addr + i, word);
        }
    }

public:
    template<class Store>
    GemmLayout(const Model& model, Store poke) {
        uint32_t next = base;
        auto load = [&](const Linear& w) {
            // SM parameters start at +1 MiB, KV at +2 MiB.
            if (w.q.data.size() > base + 0x100000 - next)
                throw std::length_error("quantized weights exceed 1 MiB");
            addresses.emplace(&w, next);
            store(next, w.q.data, poke);
            next += (w.q.data.size() + 15) & ~size_t(15);
        };
        load(model.embedding);
        for (const auto& b : model.blocks) {
            load(b.qkv);
            load(b.out);
            load(b.up);
            load(b.down);
        }
    }

    template<class Store>
    gpu::cmd::Cmd prepare(const Linear& w, const Quantized& a, Store poke) const {
        const size_t m = a.scales.size();
        if (a.data.size() != m*w.k)
            throw std::invalid_argument("invalid GEMM workspace or shape");
        auto cmd = descriptor(w, m);
        store(a_addr, a.data, poke);
        return cmd;
    }

    uint32_t weight(const Linear& w) const { return addresses.at(&w); }

    gpu::cmd::Cmd descriptor(const Linear& w, size_t m, size_t first=0, uint32_t a=a_addr,
                             uint16_t signal=gpu::cmd::SEM_NONE) const {
        // A and C use the same row range. B is shared by all row tiles.
        if (!m || m > 4096 || first > 4096-m || a < a_addr || a >= c_addr ||
            (first+m)*w.k > c_addr-a || (first+m)*w.n*4 > base + 0x300000 - c_addr)
            throw std::invalid_argument("invalid GEMM workspace");
        uint32_t desc[16] = {};
        desc[2] = a + first*w.k;
        desc[3] = weight(w);
        desc[4] = c_addr + first*w.n*4;
        desc[5] = (uint32_t(w.n) << 16) | uint32_t(m);
        desc[6] = w.k;
        desc[9] = 2u << 8;  // B_TRANSPOSED
        return gpu::cmd::gemm(desc,signal);
    }

    // A transposed-B GEMV can be cut between output channels. Each command
    // reads the same A row and owns a distinct range of B and C.
    gpu::cmd::Cmd gemv_slice(const Linear& w, uint32_t first, uint32_t count,
                             uint16_t signal=gpu::cmd::SEM_NONE) const {
        if (!count || first >= uint32_t(w.n) || count > uint32_t(w.n)-first ||
            (first*4)%16 || (first*w.k)%16)
            throw std::invalid_argument("invalid GEMV channel range");
        auto cmd = descriptor(w,1,0,a_addr,signal);
        cmd.words[3] += first*w.k;
        cmd.words[4] += first*4;
        cmd.words[5] = (count << 16) | 1;
        return cmd;
    }

    template<class Load>
    Sums read(const Linear& w, const Quantized& a, Load peek) const {
        Sums c(a.scales.size()*w.n);
        for (size_t i = 0; i < c.size(); ++i)
            c[i] = int32_t(peek(c_addr + 4*i));
        return c;
    }
};

}  // namespace tinygpt
