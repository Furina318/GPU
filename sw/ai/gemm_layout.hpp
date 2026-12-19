#pragma once

#include "tinygpt.hpp"
#include "driver/cmd_builder.h"

#include <stdexcept>
#include <unordered_map>

namespace tinygpt {

// 两个后端共用布局和描述符。模型在一次请求内保持不变，权重仅上传一次。
class GemmLayout {
    static constexpr uint32_t base = gpu::cfg::DDR_BASE;
    static constexpr uint32_t a_addr = base + 0x280000;
    static constexpr uint32_t c_addr = base + 0x2c0000;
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
            if (w.q.data.size() > base + 0x200000 - next)
                throw std::length_error("model exceeds 2 MiB");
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
        if (m == 0 || m > 4096 || a.data.size() != m*w.k ||
            a.data.size() > c_addr - a_addr || m*w.n*4 > base + 0x400000 - c_addr)
            throw std::invalid_argument("invalid GEMM workspace or shape");
        store(a_addr, a.data, poke);
        uint32_t desc[16] = {};
        desc[2] = a_addr;
        desc[3] = addresses.at(&w);
        desc[4] = c_addr;
        desc[5] = (uint32_t(w.n) << 16) | uint32_t(m);
        desc[6] = w.k;
        desc[9] = 2u << 8;  // B_TRANSPOSED
        return gpu::cmd::gemm(desc);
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
