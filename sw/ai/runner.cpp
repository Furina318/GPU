#include "ai/sm_forward.hpp"
#include "sim_port.hpp"
#include "log.hpp"

#include <iomanip>
#include <iostream>

using namespace tinygpt;

// Offline quality evaluation only. Never write device/ or feed reference
// results into the SM path. For scoring, stdin supplies the true suffix.
static void reference(const sm::fs::path& dir, bool score) {
    sm::Request req(dir);
    const Model model=sm::read_model(dir,req.cfg);
    Cache cache(req.cfg);
    Sampler sampler(dir,req.ids);
    std::cout << std::setprecision(12);
    for (int i=0; i<req.steps; ++i) {
        auto result=forward(model,cache,req.ids,host_gemm,Math::Shader,req.order());
        int id;
        if (score) {
            if (!(std::cin >> id) || id < 0 || id >= req.cfg.vocab)
                throw std::invalid_argument("expected a valid target ID for every step");
            const double peak = result.logits[result.greedy()];
            double sum = 0;
            for (float x : result.logits) sum += std::exp(x-peak);
            std::cout << std::log(sum) + peak - result.logits[id] << '\n';
        } else {
            id = sampler.pick(result.logits);
            std::cout << id << '\n';
        }
        req.ids.assign(1,id);
    }
    if (score && std::cin >> std::ws && std::cin.peek() != EOF)
        throw std::invalid_argument("extra target IDs");
}

// Run after the device has generated the entire request. No reference output
// ever becomes an input to a shader, a matrix command or the sampler.
template<class T>
static void compare(std::ifstream& f, const std::vector<T>& ref, const std::string& label) {
    std::vector<T> got(ref.size());
    if (!f.read(reinterpret_cast<char*>(got.data()), got.size()*sizeof(T)))
        throw std::runtime_error(label+" missing or truncated");
    for (size_t i=0; i<ref.size(); ++i) {
        if (std::memcmp(&got[i],&ref[i],sizeof(T)))
            throw std::runtime_error(label+" mismatch at "+std::to_string(i)+
                " got "+std::to_string(got[i])+" expected "+std::to_string(ref[i]));
    }
}

static void check(const sm::fs::path& dir) {
    sm::Request req(dir);
    Sampler sampler(dir,req.ids);
    const Model model=sm::read_model(dir,req.cfg);
    Cache cache(req.cfg), native(req.cfg);
    auto output=dir/"device";
    std::ifstream ids(output/"ids.txt"), raw(output/"results.i32",std::ios::binary),
        layers(output/"hidden.f32",std::ios::binary), logits(output/"logits.f32",std::ios::binary),
        kv(output/"kv.f32",std::ios::binary);
    int commands=0, changed=0;
    float max_diff=0;
    for (int i=0; i<req.steps; ++i) {
        const auto prefix="step "+std::to_string(i)+" ";
        auto project=[&](const Linear& w, const Quantized& input) {
            Sums result=host_gemm(w,input);
            compare(raw,result,prefix+w.name+" INT32");
            ++commands;
            return result;
        };
        auto ref=forward(model,cache,req.ids,project,Math::Shader,req.order());
        auto baseline=forward(model,native,req.ids,host_gemm);
        for (int l=0; l<req.cfg.layers; ++l)
            compare(layers,ref.hidden[l],prefix+"layer "+std::to_string(l));
        compare(logits,ref.logits,prefix+"logits");
        int id;
        if (!(ids >> id) || id != sampler.pick(ref.logits)) throw std::runtime_error(prefix+"token mismatch");
        for (size_t j=0; j<ref.logits.size(); ++j)
            max_diff = std::max(max_diff,std::abs(ref.logits[j]-baseline.logits[j]));
        changed += ref.greedy() != baseline.greedy();
        req.ids.assign(1,id);
    }
    compare(kv,cache.data,"KV");
    ids >> std::ws;
    for (auto f : {&ids,&raw,&layers,&logits,&kv})
        if (f->peek()!=EOF) throw std::runtime_error("unexpected trailing results");
    std::cout << "PASS " << commands << " GEMM, " << req.steps
              << " tokens, hidden, logits and KV. Native W8A8 max logit delta="
              << max_diff << " greedy differences=" << changed << '\n';
}

int main(int argc,char** argv) try {
    if (argc != 3) throw std::invalid_argument("usage: tinygpt-run sim|record|check|reference|score DIR");
    const std::string mode = argv[1];
    if (mode == "reference" || mode == "score") {
        reference(argv[2],mode=="score");
        return 0;
    }
    if (mode == "check") {
        check(argv[2]);
        return 0;
    }
    if (mode != "sim" && mode != "record") throw std::invalid_argument("invalid mode");
    simu::logger().set_quiet(true);
    simu::Machine machine;
    simu::CommandProcessor cp(machine);
    simu::SimPort port(machine,cp);
    simu::RunStats total;
    if (mode == "record") cp.set_stats_hook([&](const simu::RunStats& launch) {
        total.issued += launch.issued;
        for (const auto& [name, count] : launch.icount) total.icount[name] += count;
    });
    sm::generate(argv[2],port,0,100000000,mode=="record");
    if (mode == "record") {
        std::cout << "Warp instructions issued=" << total.issued;
        for (auto name : {"ld.s","st.s","ld.g","st.g","reduce.add.f32","reduce.max.f32","shfl.idx"})
            std::cout << ' ' << name << '=' << total.icount[name];
        std::cout << '\n';
    }
    return 0;
} catch (const std::exception& e) {
    std::cerr << "TinyGPT: " << e.what() << '\n';
    return 1;
}
