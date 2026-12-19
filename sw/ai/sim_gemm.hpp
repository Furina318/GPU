#pragma once

#include "tinygpt.hpp"
#include "cp.hpp"
#include "driver/cmd_builder.h"

#include <stdexcept>
#include <unordered_map>

namespace tinygpt {

// 单请求主机驱动。模型必须在驱动使用期间保持不变。
class SimGemm {
    static constexpr uint32_t base = gpu::cfg::DDR_BASE;
    static constexpr uint32_t a_addr = base + 0x280000;
    static constexpr uint32_t c_addr = base + 0x2c0000;
    simu::Machine machine;
    simu::CommandProcessor cp{machine};
    std::unordered_map<const Linear*, uint32_t> addresses;
    uint32_t next = base;

    void store(uint32_t addr, const std::vector<int8_t>& data) {
        if (data.size() % 4) throw std::invalid_argument("INT8 data must fill whole words");
        for (size_t i = 0; i < data.size(); i += 4) {
            uint32_t word = 0;
            for (int j = 0; j < 4; ++j)
                word |= uint32_t(uint8_t(data[i+j])) << (8*j);
            machine.mem.st_global(addr + i, word);
        }
    }

    void load(const Linear& w) {
        if (w.q.data.size() > base + 0x200000 - next)
            throw std::length_error("model exceeds 2 MiB");
        addresses.emplace(&w, next);
        store(next, w.q.data);
        next += (w.q.data.size() + 15) & ~size_t(15);
    }

public:
    gpu::cmd::Cmd last;
    const simu::CommandProcessor& processor() const { return cp; }

    explicit SimGemm(const Model& model) {
        load(model.embedding);
        for (const auto& b : model.blocks) {
            load(b.qkv);
            load(b.out);
            load(b.up);
            load(b.down);
        }
    }
    SimGemm(const SimGemm&) = delete;
    SimGemm& operator=(const SimGemm&) = delete;

    Sums operator()(const Linear& w, const Quantized& a) {
        const size_t m = a.scales.size();
        if (m == 0 || m > 4096 || a.data.size() != m*w.k ||
            a.data.size() > c_addr - a_addr || m*w.n*4 > base + 0x400000 - c_addr)
            throw std::invalid_argument("invalid GEMM workspace or shape");
        store(a_addr, a.data);
        // 步长 0 采用紧凑布局。对称 INT8，关闭 REQUANT，不累加历史 C。
        uint32_t desc[16] = {};
        desc[2] = a_addr;
        desc[3] = addresses.at(&w);
        desc[4] = c_addr;
        desc[5] = (uint32_t(w.n) << 16) | uint32_t(m);
        desc[6] = w.k;
        desc[9] = 2u << 8;  // B_TRANSPOSED
        last = gpu::cmd::gemm(desc);
        std::string error;
        if (!cp.submit(last.words, &error)) throw std::runtime_error(error);
        cp.doorbell();
        if (!cp.idle_and_empty() || cp.gemm_status() != 2)
            throw std::runtime_error(w.name + " GEMM failed: " + cp.error_detail());
        Sums c(m*w.n);
        for (size_t i = 0; i < c.size(); ++i)
            c[i] = int32_t(machine.mem.ld_global(c_addr + 4*i));
        return c;
    }
};

}  // namespace tinygpt
