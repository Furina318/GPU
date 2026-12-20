// 固定未训练权重的数值回归。所有步都使用各自后端刚生成的 ID。
#include "ai/sim_gemm.hpp"
#include "log.hpp"

#include <algorithm>
#include <cmath>
#include <fstream>
#include <iostream>
#include <stdexcept>

using namespace tinygpt;

static void require(bool ok, const std::string& message) {
    if (!ok) throw std::runtime_error(message);
}

static void check_shader_math() {
    for (int i = 0; i <= 80000; ++i) {
        float x = i * .001f;
        float e = std::exp(-x);
        require(std::abs(shader_exp(-x) - e) <= 3.e-7f * e, "shader exp relative error");
        for (float z : {x, -x})
            require(std::abs(shader_tanh(z) - std::tanh(z)) <= 3.e-7f, "shader tanh error");
    }
    require(shader_exp(-100.f) == shader_exp(-80.f), "shader lower clamp");
}

template<class T>
static void save(const std::string& path, const std::vector<T>& v) {
    std::ofstream file(path, std::ios::binary);
    file.exceptions(std::ios::failbit | std::ios::badbit);
    file.write(reinterpret_cast<const char*>(v.data()), v.size()*sizeof(T));
    file.close();
}

// hidden 按层、再按位置拼接，各步不重复写之前的行。
struct History {
    std::vector<Floats> hidden;
    Floats logits;

    void record(const Result& r) {
        hidden.resize(r.hidden.size());
        for (size_t i = 0; i < hidden.size(); ++i)
            hidden[i].insert(hidden[i].end(), r.hidden[i].begin(), r.hidden[i].end());
        logits.insert(logits.end(), r.logits.begin(), r.logits.end());
    }
    void write(const std::string& prefix, const Cache& cache) const {
        for (size_t i = 0; i < hidden.size(); ++i)
            save(prefix+".layer"+std::to_string(i)+".f32", hidden[i]);
        save(prefix+".logits.f32", logits);
        save(prefix+".kv.f32", cache.data);
    }
};

static void compare(const Floats& got, const Floats& ref, const std::string& name,
                    size_t offset = 0) {
    require(got.size() + offset == ref.size(), name + " size mismatch");
    for (size_t i = 0; i < got.size(); ++i) {
        const float value = ref[i+offset];
        if (!std::isfinite(got[i]) || !std::isfinite(value) ||
            std::abs(got[i]-value) > 1.e-4f + 1.e-4f*std::abs(value))
            throw std::runtime_error(name + " mismatch at " + std::to_string(i));
    }
}

static void check_edges(const Model& model) {
    const auto& cfg = model.cfg;
    Cache cache(cfg);
    auto reject = [&](std::vector<int> ids) {
        const auto old = cache;
        try {
            forward(model, cache, ids);
        } catch (const std::invalid_argument&) {
            require(old.length == cache.length && old.data == cache.data, "cache changed on error");
            return;
        }
        throw std::runtime_error("invalid input accepted");
    };
    reject({});
    reject({-1});
    reject({0, cfg.vocab});
    const auto single = forward(model, cache, {7});
    cache.reset();
    std::vector<int> ids(cfg.context, 31);
    ids[0] = 7;
    auto all = forward(model, cache, ids);
    for (int l = 0; l < cfg.layers; ++l) {
        const auto& h = all.hidden[l];
        compare(single.hidden[l], Floats(h.begin(), h.begin()+cfg.width), "causality");
    }
    reject({1});
    cache.reset();
    ids.pop_back();
    forward(model, cache, ids);
    compare(forward(model, cache, {31}).logits, all.logits, "last valid position");
    reject({1});
    cache.reset();
    require(cache.length == 0 && cache.data == Floats(cache.data.size()), "cache not cleared");
    compare(forward(model, cache, {7}).logits, single.logits, "second request");

    auto q = quantize({127.f, -127.f, .5f, 1.5f, -2.5f, -3.5f, 0, 0, 0, 0, 0, 0}, 6);
    require(q.scales == Floats{1, 1} &&
            q.data == std::vector<int8_t>{127, -127, 0, 2, -2, -4, 0, 0, 0, 0, 0, 0},
            "nearest-even or zero row");
    Result tie;
    tie.logits = {-1, 2, 2};
    require(tie.greedy() == 1, "greedy tie");
}

static void check_history(const Cache& cache, const Cache& old) {
    const auto& cfg = cache.cfg;
    int dim = cfg.width / cfg.heads;
    for (size_t i = 0; i < cache.data.size(); i += cfg.context*dim)
        require(std::equal(old.data.begin()+i, old.data.begin()+i+old.length*dim,
                           cache.data.begin()+i), "historical KV overwritten");
}

static void run(const Model& model, std::vector<int> prompt, int steps, const std::string& dir) {
    const auto& cfg = model.cfg;
    check_edges(model);
    SimGemm sim(model);
    Cache fp(cfg), host(cfg), cp(cfg);
    std::vector<int> prefix, fp_input = prompt, host_input = prompt, cp_input = prompt;
    std::ofstream trace(dir+"commands.tsv"), tokens(dir+"tokens.tsv");
    std::ofstream sums(dir+"simu.results.i32", std::ios::binary);
    sums.exceptions(std::ios::badbit | std::ios::failbit);
    trace.exceptions(std::ios::badbit | std::ios::failbit);
    tokens.exceptions(std::ios::badbit | std::ios::failbit);
    trace << "step\tcommand\tweight";
    for (int i = 0; i < 16; ++i) trace << "\tword" << i;
    trace << '\n';
    tokens << "step\tfp32\tw8a8\tsimu\n";
    History fp_log, host_log, cp_log;

    for (int step = 0; step < steps; ++step) {
        const std::string label = "step " + std::to_string(step);
        const auto old = fp;
        auto f = forward(model, fp, fp_input);
        check_history(fp, old);
        prefix.insert(prefix.end(), fp_input.begin(), fp_input.end());
        Cache fresh(cfg);
        auto full = forward(model, fresh, prefix);
        compare(fp.data, fresh.data, label + " KV");
        compare(f.logits, full.logits, label + " logits");
        require(f.greedy() == full.greedy(), label + " FP32 token mismatch");
        for (int l = 0; l < cfg.layers; ++l)
            compare(f.hidden[l], full.hidden[l], label+" layer "+std::to_string(l),
                    old.length*cfg.width);

        auto ref = forward(model, host, host_input, host_gemm);
        const auto sample = dir + (step == 0 ? "prefill." : "decode.");
        auto checked_gemm = [&](const Linear& w, const Quantized& a) {
            Sums got = sim(w, a);
            Sums expected = host_gemm(w, a);
            auto diff = std::mismatch(got.begin(), got.end(), expected.begin(), expected.end());
            if (diff.first != got.end() || diff.second != expected.end())
                throw std::runtime_error(label+" "+w.name+" INT32 mismatch at "+
                                         std::to_string(diff.first-got.begin()));
            sums.write(reinterpret_cast<const char*>(got.data()), got.size()*sizeof(got[0]));
            trace << step << '\t' << sim.processor().gemm_cmds() << '\t' << w.name;
            for (auto word : sim.last.words) trace << '\t' << word;
            trace << '\n';
            if (step < 2 && &w == &model.blocks[0].qkv) {
                save(sample+"cmd.u32", sim.last.words);
                save(sample+"a.i8", a.data);
                save(sample+"a_scale.f32", a.scales);
                save(sample+"c.i32", got);
                if (step == 0) {
                    save(dir+"qkv.w.i8", w.q.data);
                    save(dir+"qkv.w_scale.f32", w.q.scales);
                }
            }
            return got;
        };
        auto got = forward(model, cp, cp_input, checked_gemm);
        compare(cp.data, host.data, label+" quantized KV");
        compare(got.logits, ref.logits, label+" quantized logits");
        for (int l = 0; l < cfg.layers; ++l)
            compare(got.hidden[l], ref.hidden[l], label+" quantized layer "+std::to_string(l));
        require(got.greedy() == ref.greedy(), label + " W8A8 token mismatch");
        fp_log.record(f);
        host_log.record(ref);
        cp_log.record(got);
        if (step < 2) {
            save(sample+"input.f32", got.qkv_input);
            save(sample+"output.f32", got.qkv_output);
        }
        tokens << step << '\t' << f.greedy() << '\t' << ref.greedy() << '\t' << got.greedy() << '\n';
        fp_input = {f.greedy()};
        host_input = {ref.greedy()};
        cp_input = {got.greedy()};
    }
    trace.close();
    sums.close();
    tokens.close();
    fp_log.write(dir+"fp32", fp);
    host_log.write(dir+"w8a8", host);
    cp_log.write(dir+"simu", cp);
    const auto& proc = sim.processor();
    const uint64_t rows = prompt.size()+steps-1;
    const uint64_t macs = rows*cfg.layers*12*cfg.width*cfg.width + steps*cfg.width*cfg.vocab;
    require(proc.gemm_cmds() == uint32_t(steps*(4*cfg.layers+1)), "wrong command count");
    require(proc.gemm_ops() == 2*macs && cp.length == int(rows), "wrong MAC or decode count");
    std::cout << "PASS " << prompt.size() << "+" << steps << " tokens, " << proc.gemm_cmds()
              << " GEMM, " << macs << " MAC, FP32 full/cache and W8A8 host/CP matched\n";
}

int main(int argc, char** argv) try {
    if (argc < 4) throw std::invalid_argument("usage: test_tinygpt debug|v1 directory id ...");
    simu::logger().set_quiet(true);
    check_shader_math();
    const std::string name = argv[1], dir = std::string(argv[2]) + "/";
    require(name == "debug" || name == "v1", "unknown model");
    const bool small = name == "debug";
    std::ifstream file(dir+"weights.f32", std::ios::binary);
    Model model(small ? tinygpt::debug : v1, file);
    std::vector<int> prompt;
    for (int i = 3; i < argc; ++i) prompt.push_back(std::stoi(argv[i]));
    require(prompt.size() == (small ? 4u : 16u), "wrong prompt length");
    run(model, prompt, small ? 2 : 16, dir);
    // 简单文本请求使全系统测试台不依赖 Python 或 JSON 解析器。
    std::ofstream request(dir+"request.txt");
    request.exceptions(std::ios::failbit | std::ios::badbit);
    request << name;
    for (int id : prompt) request << ' ' << id;
    request << '\n';
    request.close();
    return 0;
} catch (const std::exception& ex) {
    std::cerr << "TinyGPT: " << ex.what() << '\n';
    return 1;
}
