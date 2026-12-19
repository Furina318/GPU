#pragma once

#include "gemm_layout.hpp"
#include "cp.hpp"

namespace tinygpt {

class SimGemm {
    simu::Machine machine;
    simu::CommandProcessor cp{machine};
    GemmLayout layout;

public:
    gpu::cmd::Cmd last;
    const simu::CommandProcessor& processor() const { return cp; }

    explicit SimGemm(const Model& model) :
        layout(model, [this](auto addr, auto word) { machine.mem.st_global(addr, word); }) {}
    SimGemm(const SimGemm&) = delete;
    SimGemm& operator=(const SimGemm&) = delete;

    Sums operator()(const Linear& w, const Quantized& a) {
        last = layout.prepare(w, a, [this](auto addr, auto word) { machine.mem.st_global(addr, word); });
        std::string error;
        if (!cp.submit(last.words, &error)) throw std::runtime_error(error);
        cp.doorbell();
        if (!cp.idle_and_empty() || cp.gemm_status() != 2)
            throw std::runtime_error(w.name + " GEMM failed: " + cp.error_detail());
        return layout.read(w, a, [this](auto addr) { return machine.mem.ld_global(addr); });
    }
};

}  // namespace tinygpt
