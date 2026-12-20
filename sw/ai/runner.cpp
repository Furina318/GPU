#include "ai/sm_forward.hpp"
#include "sim_port.hpp"
#include "log.hpp"

#include <iostream>

using namespace tinygpt;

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
        auto ref=forward(model,cache,req.ids,project,Math::Shader);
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
    if (argc != 3) throw std::invalid_argument("usage: tinygpt-run sim|record|check DIR");
    const std::string mode = argv[1];
    if (mode == "check") {
        check(argv[2]);
        return 0;
    }
    if (mode != "sim" && mode != "record") throw std::invalid_argument("invalid mode");
    simu::logger().set_quiet(true);
    simu::Machine machine;
    simu::CommandProcessor cp(machine);
    simu::SimPort port(machine,cp);
    sm::generate(argv[2],port,0,100000000,mode=="record");
    return 0;
} catch (const std::exception& e) {
    std::cerr << "TinyGPT: " << e.what() << '\n';
    return 1;
}
