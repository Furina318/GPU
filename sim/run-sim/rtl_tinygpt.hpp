#pragma once

#include "ai/gemm_layout.hpp"
#include "api/gpu_api.h"
#include "perf_monitor.h"

#include <algorithm>
#include <chrono>
#include <filesystem>
#include <fstream>

namespace rtl_ai {

using Clock = std::chrono::steady_clock;
inline double micros(Clock::duration elapsed) {
    return std::chrono::duration<double, std::micro>(elapsed).count();
}

inline std::ofstream output(const std::filesystem::path& path) {
    std::ofstream f(path, std::ios::binary);
    f.exceptions(std::ios::failbit | std::ios::badbit);
    return f;
}

template<class T>
void append(std::ofstream& file, const std::vector<T>& data) {
    file.write(reinterpret_cast<const char*>(data.data()), data.size()*sizeof(T));
}

// Only weights and prompt IDs enter the request. Reference results never feed
// the model. Keep the CP and DDR alive across all projections and token steps.
inline int generate(const std::filesystem::path& dir, gpu::driver::CpPort& port,
                    const uint64_t& cycles, uint64_t budget, const perf::Monitor* mon) try {
    using namespace tinygpt;
    std::ifstream request(dir / "request.txt");
    std::string name;
    if (!(request >> name) || (name != "debug" && name != "v1"))
        throw std::invalid_argument("request.txt must start with debug or v1");
    const bool small = name == "debug";
    const Config cfg = small ? tinygpt::debug : v1;
    const int steps = small ? 2 : 16;
    std::vector<int> ids(small ? 4 : 16);
    for (int& id : ids)
        if (!(request >> id) || id < 0 || id >= cfg.vocab)
            throw std::invalid_argument("request.txt invalid or missing token ID");
    std::string extra;
    if (request >> extra) throw std::invalid_argument("request.txt excess arguments");
    std::ifstream weights(dir / "weights.f32", std::ios::binary);
    if (!weights) throw std::invalid_argument("missing weights.f32");
    Model model(cfg, weights);
    Cache cache(cfg);
    const auto dest = dir / "rtl";
    std::filesystem::create_directories(dest);
    auto cmds = output(dest/"commands.tsv"), tokens = output(dest/"steps.tsv");
    auto raw = output(dest/"results.i32"), logits = output(dest/"logits.f32");
    std::vector<std::ofstream> layers;
    for (int i = 0; i < cfg.layers; ++i)
        layers.push_back(output(dest/("layer"+std::to_string(i)+".f32")));
    cmds << "step\tcommand\tweight";
    for (int i = 0; i < 16; ++i) cmds << "\tword" << i;
    cmds << "\tcycles\tinput_B\toutput_B\tread_B\twrite_B\tbusy\tmac_cycles\tmacs\n";
    tokens << "step\tid\tcycles\thost_us\tsim_us\tcheck_us\n";

    gpu::api::Gpu gpu(port);
    auto poke = [&](uint32_t addr, uint32_t word) { port.poke(addr, word); };
    const uint64_t before = cycles;
    const auto start = Clock::now();
    GemmLayout layout(model, poke);
    const auto load_us = micros(Clock::now()-start);
    const uint64_t load_cycles = cycles-before;
    std::printf("TinyGPT %s: weights=%llu B load=%llu cycles\n", name.c_str(),
                (unsigned long long)load_cycles*4, (unsigned long long)load_cycles);
    port.mmio_write(gpu::cfg::MMIO_TIMEOUT_CYCLES, uint32_t(std::min<uint64_t>(UINT32_MAX, budget)));

    uint64_t commands = 0;
    for (int step = 0; step < steps; ++step) {
        const uint64_t begin = cycles;
        Clock::duration callbacks{}, simulation{}, checking{};
        auto project = [&](const Linear& w, const Quantized& a) {
            const auto t0 = Clock::now();
            const uint64_t c0 = cycles;
            const perf::Axi bus = mon ? mon->gemm_bus() : perf::Axi{};
            const uint64_t busy = mon ? mon->gemm_busy : 0;
            const uint64_t issue = mon ? mon->mac_cycles : 0;
            const uint64_t macs = mon ? mon->macs : 0;
            const auto cmd = layout.prepare(w, a, poke);
            // One line outstanding. The previous flush retired before Ring
            // advances TAIL, including the last-line transition to base.
            if (!gpu.push(cmd)) throw std::runtime_error(gpu.error());
            if (gpu.flush_and_wait(budget) || port.mmio_read(gpu::cfg::MMIO_GEMM_STATUS) != 2)
                throw std::runtime_error("step "+std::to_string(step)+" "+w.name+
                    " CP error="+std::to_string(port.mmio_read(gpu::cfg::MMIO_CP_ERROR))+
                    " GEMM error="+std::to_string(port.mmio_read(gpu::cfg::MMIO_GEMM_ERROR)));
            Sums result = layout.read(w, a, [&](uint32_t addr) { return port.peek(addr); });
            const auto t1 = Clock::now();
            simulation += t1-t0;
            const auto expected = host_gemm(w, a);
            auto diff = std::mismatch(result.begin(), result.end(), expected.begin());
            if (diff.first != result.end())
                throw std::runtime_error("step "+std::to_string(step)+" "+w.name+
                    " INT32 mismatch at "+std::to_string(diff.first-result.begin()));
            checking += Clock::now()-t1;
            append(raw, result);
            cmds << step << '\t' << ++commands << '\t' << w.name;
            for (auto word : cmd.words) cmds << '\t' << word;
            cmds << '\t' << cycles-c0 << '\t' << a.data.size() << '\t' << result.size()*4;
            if (mon) {
                const auto& end = mon->gemm_bus();
                cmds << '\t' << (end.r-bus.r)*4 << '\t' << end.wr_bytes-bus.wr_bytes
                     << '\t' << mon->gemm_busy-busy << '\t' << mon->mac_cycles-issue
                     << '\t' << mon->macs-macs;
            } else cmds << "\t-\t-\t-\t-\t-";
            cmds << '\n';
            callbacks += Clock::now()-t0;
            return result;
        };
        const auto host_start = Clock::now();
        Result out = forward(model, cache, ids, project);
        ids.assign(1, out.greedy());
        const auto host_time = Clock::now()-host_start-callbacks;
        for (int i = 0; i < cfg.layers; ++i) append(layers[i], out.hidden[i]);
        append(logits, out.logits);
        tokens << step << '\t' << ids[0] << '\t' << cycles-begin << '\t'
               << micros(host_time) << '\t' << micros(simulation) << '\t' << micros(checking) << '\n';
        tokens.flush();
        cmds.flush();
        std::printf("TinyGPT step %d: id=%d cycles=%llu commands=%llu\n", step, ids[0],
                    (unsigned long long)(cycles-begin), (unsigned long long)commands);
    }
    auto kv = output(dest/"kv.f32");
    append(kv, cache.data);
    auto info = output(dest/"run.tsv");
    info << "load_cycles\tload_us\tcommands\tcontext\n" << load_cycles << '\t' << load_us
         << '\t' << commands << '\t' << cache.length << '\n';
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "TinyGPT: %s\n", e.what());
    return 1;
}

}  // namespace rtl_ai
