#pragma once
#include "gemm_layout.hpp"
#include "sampler.hpp"
#include "token_display.hpp"
#include "api/gpu_api.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <utility>

namespace tinygpt::sm {
namespace fs = std::filesystem;
using Word = uint32_t;

enum class AttentionMode { Serial, Reuse, Multi, Heads, Dual, History };
enum class OpMode { Single, GeluOnly, Multi, Dual, Fused, Columns };
enum class NormMode { Strict, Tree, Fast };

struct Request {
    Config cfg;
    int steps;
    std::vector<int> ids;
    AttentionMode attention = AttentionMode::Serial;  // legacy requests
    OpMode ops = OpMode::Single;
    NormMode norm = NormMode::Strict;

    NormOrder order() const {
        return norm == NormMode::Strict ? NormOrder::Strict : NormOrder::Tree;
    }

    explicit Request(const fs::path& dir) {
        std::ifstream f(dir/"sm-request.txt");
        std::string preset;
        if (!(f >> preset >> steps) || (preset != "debug" && preset != "v1"))
            throw std::invalid_argument("expected sm-request.txt: debug|v1 steps id ...");
        cfg = preset == "debug" ? debug : v1;
        if (steps < 1 || steps > cfg.context) throw std::invalid_argument("invalid step count");
        if (f >> std::ws && f.peek() == '@') {
            std::string mode;
            f >> mode;
            if (mode == "@reuse") attention = AttentionMode::Reuse;
            else if (mode == "@multi") attention = AttentionMode::Multi;
            else if (mode == "@heads") attention = AttentionMode::Heads;
            else if (mode == "@dual") attention = AttentionMode::Dual;
            else if (mode == "@history") attention = AttentionMode::History;
            else if (mode != "@serial") throw std::invalid_argument("invalid attention mode");
            if (f >> std::ws && f.peek() == '+') {
                f >> mode;
                if (mode == "+gelu") ops = OpMode::GeluOnly;
                else if (mode == "+multi") ops = OpMode::Multi;
                else if (mode == "+dual") ops = OpMode::Dual;
                else if (mode == "+fused") ops = OpMode::Fused;
                else if (mode == "+columns") ops = OpMode::Columns;
                else if (mode != "+single") throw std::invalid_argument("invalid operator mode");
            }
        }
        if (f >> std::ws && f.peek() == '/') {
            std::string mode;
            f >> mode;
            if (mode == "/fast") norm = NormMode::Fast;
            else if (mode == "/tree") norm = NormMode::Tree;
            else if (mode != "/strict") throw std::invalid_argument("invalid norm mode");
            if (norm != NormMode::Strict && ((ops != OpMode::Fused && ops != OpMode::Columns) || cfg.width != 128))
                throw std::invalid_argument("tree and fast LayerNorm require v1 and +fused or +columns");
        }
        while (f >> std::ws && !f.eof()) {
            int id;
            if (!(f >> id) || id < 0 || id >= cfg.vocab)
                throw std::invalid_argument("invalid prompt ID");
            ids.push_back(id);
            if (ids.size()+steps-1 > size_t(cfg.context)) throw std::invalid_argument("context overflow");
        }
        if (ids.empty()) throw std::invalid_argument("empty prompt");
    }
};

inline Model read_model(const fs::path& dir, Config cfg) {
    std::ifstream f(dir/"weights.f32", std::ios::binary);
    if (!f) throw std::runtime_error("missing weights.f32");
    return Model(cfg, f);
}

inline Word bits(float value) {
    Word v;
    std::memcpy(&v, &value, sizeof(v));
    return v;
}

// All offsets address one 4 MiB task allocation. X and Y hold up to 128*128
// floats, work holds up to 128*512 floats. Only the shader writes KV.
class Forward {
    static constexpr Word base = gpu::cfg::DDR_BASE;
    static constexpr Word kv = base+0x200000, x = base+0x300000, y = base+0x310000;
    static constexpr Word work = base+0x320000, scales = base+0x360000;
    static constexpr Word tokens = base+0x361000, logits = base+0x362000;
    // Four disjoint 128-position score rows, after the 1024 logits.
    static constexpr Word scores = base+0x363000;
    enum Op { Embed, NormOp, Quant, Post, Gelu, Attention, AppendKV, NormQuant,
              ScoreHalf, GatherScores, NormTree, PostGelu, QuantColumns };
    gpu::driver::CpPort& port;
    gpu::api::Gpu gpu;
    TokenDisplay display;
    const Model& model;
    const Word d, hd, context;
    const AttentionMode mode;
    const OpMode ops;
    const NormMode norm_mode;
    const uint64_t budget;
    GemmLayout layout;
    Word next = base+0x100000, position;
    std::unordered_map<const Floats*, Word> params;
    int length = 0;
    std::ofstream& trace;
    std::ofstream& integers;
    const uint64_t& ticks;

    Word upload(const Floats& v) {
        if (v.empty()) return 0;
        if (v.size()*4 > kv-next) throw std::length_error("model parameter area overflow");
        Word addr = next;
        for (float f : v) {
            port.poke(next,bits(f));
            next += 4;
        }
        params.emplace(&v,addr);
        return addr;
    }

    void submit(const gpu::cmd::Cmd& cmd) {
        if (!gpu.push(cmd)) throw std::runtime_error(gpu.error());
    }

    void finish(const std::string& op, uint64_t start, Word warps=0) {
        if (gpu.flush_and_wait(budget)) {
            gpu.dump();
            throw std::runtime_error("CP failed at "+op+" position "+std::to_string(length));
        }
        trace << length << '\t' << op << '\t' << ticks-start << '\t' << warps << '\n';
    }

    void launch(Op op, const std::vector<Word>& args, Word warps=1) {
        const char* names[] = {"embed","norm","quant","post","gelu","attention","append_kv","norm_quant",
                               "score_half","gather_scores","norm_tree","post_gelu","quant_columns"};
        auto start = ticks;
        submit(gpu::cmd::params(0,args));
        // BLIT and this step's embedding read disjoint regions on B and A.
        const bool draw = op == Embed && display.pending();
        if (draw) display.begin(port,[this](const auto& c){ submit(c); },true);
        submit(gpu::cmd::launch(gpu.image().entry_off + 4*op,warps,gpu.image().flags));
        if (draw) submit(gpu::cmd::two_d(gpu::cmd::kOp2dFlush,{}));
        finish(names[op],start,warps);
        if (draw) display.publish(port);
        ++launches;
    }

    bool dual_attention() const {
        return mode == AttentionMode::Heads || mode == AttentionMode::Dual ||
               mode == AttentionMode::History;
    }

    Word capacity(Op op) const {
        if (ops == OpMode::Single || (ops == OpMode::GeluOnly && op != Gelu)) return 1;
        return gpu::cfg::WARPS_PER_SM * (ops == OpMode::Multi ? 1 : 2);
    }

    // Each warp walks whole 32-byte groups. Choose a divisor so the next
    // row starts at the same column, including debug's 96-channel QKV.
    Word column_warps(Op op, Word cols) const {
        if (!cols || cols % 8) throw std::invalid_argument("incomplete operator lane group");
        Word warps = capacity(op);
        while (cols % (8*warps)) --warps;
        return warps;
    }

    void attend(Word layer_base, Word rows) {
        const Word heads = d/hd;
        const bool parallel = mode != AttentionMode::Serial && mode != AttentionMode::Reuse;
        // Decode owns whole heads. Split prefill alternates query rows between
        // SMs, with a completed KV append before reading another warp's data.
        const bool split = (mode == AttentionMode::Dual || mode == AttentionMode::History) && rows > 1;
        const bool history = mode == AttentionMode::History && rows == 1 &&
                             heads == 4 && hd == 32 && length >= 16;
        const Word slots = !parallel ? 1 : (dual_attention() && !split ? heads/2 : heads);
        const Word warps = slots + (dual_attention() ? gpu::cfg::WARPS_PER_SM : 0);
        const Word batch = parallel ? heads : 1;
        for (Word h=0; h<heads; h+=batch) {
            Word key = layer_base+4*h*context*hd;
            std::vector<Word> args = {
                work+4*h*hd, key, key+4*context*d, y+4*h*hd, Word(length), rows,
                4*d, 4*hd, bits(1.f/std::sqrt(float(hd))), 4*context*hd,
                slots, split ? 0 : slots, split, mode != AttentionMode::Serial,
                gpu::cfg::WARPS_PER_SM};
            if (split) launch(AppendKV,args,warps);
            if (history) {
                // Cut on a 32-byte boundary. Only the upper worker appends
                // the new KV. A completed launch publishes both score ranges.
                const Word cut = ((length+1+8)/16)*8;
                args.push_back(scores);
                auto parts = args;
                parts[11] = cut;
                launch(ScoreHalf,parts,2*heads);
                launch(GatherScores,args,warps);
            } else {
                launch(Attention,args,warps);
            }
        }
    }

    // The eight local peaks live in the unused gap before the token buffer.
    static constexpr Word peaks = scales + 2048;
    bool columns(Word rows) const {
        return ops == OpMode::Columns && d == 128 && rows == 1 && gpu::cfg::WARPS_PER_SM == 4;
    }

    void project(const Linear& w, Word input, Word output, Word rows, Word residual=0,
                 const Norm* norm=nullptr, bool activate=false) {
        const Word packers = std::min(rows,capacity(Quant));
        if (norm && (ops == OpMode::Fused || ops == OpMode::Columns) && rows == 1 && d == 128) {
            const Word warps = norm_mode == NormMode::Fast ? 4 : 1;
            const Op op = norm_mode == NormMode::Strict ? NormQuant : NormTree;
            launch(op,{input,GemmLayout::a_addr,params.at(&norm->scale),
                       params.at(&norm->bias),rows,d,warps,scales},warps);
        } else {
            if (norm) {
                launch(NormOp,{input,y,params.at(&norm->scale),params.at(&norm->bias),
                               rows,d,packers},packers);
                input = y;
            }
            if (columns(rows) && !norm && (w.k == 128 || w.k == 512)) {
                const Word warps = w.k == 512 ? 8 : 4;
                launch(QuantColumns,{input,GemmLayout::a_addr,scales,Word(w.k),peaks},warps);
            } else launch(Quant,{input,GemmLayout::a_addr,scales,rows,Word(w.k),packers},packers);
        }
        auto start = ticks;
        submit(layout.descriptor(w,rows));
        finish(w.name,start);
        ++projections;
        // Diagnostic readback is optional. No projection is computed on the host.
        if (integers.is_open()) dump(integers,GemmLayout::c_addr,rows*w.n);
        if (activate && columns(rows)) {
            launch(PostGelu,{output,GemmLayout::c_addr,scales,peaks,
                            params.at(&w.q.scales),params.at(&w.bias)},8);
            return;
        }
        const Word warps = column_warps(Post,w.n);
        launch(Post,{GemmLayout::c_addr,scales,params.at(&w.q.scales),
                     w.bias.empty()?0:params.at(&w.bias),residual,output,rows,Word(w.n),warps},warps);
        if (activate) {
            const Word groups = column_warps(Gelu,rows*w.n);
            launch(Gelu,{output,rows*w.n,groups},groups);
        }
    }

    void dump(std::ofstream& file, Word addr, Word count) {
        for (Word i=0; i<count; ++i) {
            Word value = port.peek(addr+i*4);
            file.write(reinterpret_cast<const char*>(&value),4);
        }
    }

public:
    unsigned projections=0, launches=0;
    Forward(const fs::path& dir, const Model& m, gpu::driver::CpPort& p, uint64_t limit,
            const uint64_t& cycles, std::ofstream& log, std::ofstream& raw, const Request& req)
        : port(p), gpu(p), display(dir,p), model(m), d(m.cfg.width), hd(d/m.cfg.heads), context(m.cfg.context),
          mode(req.attention), ops(req.ops), norm_mode(req.norm), budget(limit), layout(m,[&p](Word a,Word v){p.poke(a,v);}),
          trace(log), integers(raw), ticks(cycles) {
        const bool both = dual_attention() || capacity(Gelu) > gpu::cfg::WARPS_PER_SM;
        if ((norm_mode == NormMode::Fast && gpu::cfg::WARPS_PER_SM != 4) ||
            (both && gpu::cfg::NUM_SM < 2) || gpu::cfg::WARPS_PER_SM > 4 ||
            (mode != AttentionMode::Serial && mode != AttentionMode::Reuse &&
             d/hd > gpu::cfg::WARPS_PER_SM))
            throw std::invalid_argument("unsupported SM or warp configuration for request");
        port.mmio_write(gpu::cfg::MMIO_TIMEOUT_CYCLES,Word(std::min<uint64_t>(limit,UINT32_MAX)));
        if (!gpu.load_kernel((dir/"sm.bin").string(),gpu::cmd::IMG_BASE,both?3:1,limit))
            throw std::runtime_error(gpu.error());
        // The constant prefix [0,64) holds launch arguments. Math constants
        // above it are loaded just once, in the order used by sm/*.inc.
        const float constants[] = {1, .5f, 12582912.f, 1.e-5f, 127, .044715f, .79788456f,
            1.4426950408889634f, .693145751953125f, 1.428606765330187e-6f, -80,
            1.f/5040, 1.f/720, 1.f/120, 1.f/24, 1.f/6};
        Word addr = gpu::cfg::CONST_BASE+64;
        for (float f : constants) { port.poke(addr,bits(f)); addr+=4; }
        position = upload(m.position);
        auto add_norm = [this](const Norm& n) { upload(n.scale); upload(n.bias); };
        upload(m.embedding.q.scales);
        for (const auto& b : m.blocks) {
            add_norm(b.ln1);
            add_norm(b.ln2);
            for (auto w : {&b.qkv,&b.out,&b.up,&b.down}) {
                upload(w->q.scales);
                upload(w->bias);
            }
        }
        add_norm(m.final_norm);
    }

    Floats step(const std::vector<int>& ids, std::ofstream& layers) {
        const Word rows = ids.size();
        if (!rows || rows+length > context) throw std::length_error("context overflow");
        for (Word i=0; i<rows; ++i) port.poke(tokens+4*i,ids[i]);
        const auto& emb = model.embedding;
        launch(Embed,{tokens,layout.weight(emb),params.at(&emb.q.scales),
                      position+4*d*length,x,rows,d});
        Word layer_base = kv;
        for (const auto& b : model.blocks) {
            project(b.qkv,x,work,rows,0,&b.ln1);
            attend(layer_base,rows);
            project(b.out,y,x,rows,x);
            project(b.up,x,work,rows,0,&b.ln2,true);
            project(b.down,work,x,rows,x);
            if (layers.is_open()) dump(layers,x,rows*d);
            trace.flush();
            layer_base += 8*context*d;
        }
        project(emb,x+4*(rows-1)*d,logits,1,0,&model.final_norm);
        length += rows;
        Floats values(emb.n);
        for (int j=0; j<emb.n; ++j) {
            Word u=port.peek(logits+4*j);
            std::memcpy(&values[j],&u,4);
            if (!std::isfinite(values[j])) throw std::runtime_error("nonfinite logit");
        }
        trace.flush();
        return values;
    }

    void present(int id, bool last) {
        display.queue(id);
        if (!last || !display.pending()) return;
        auto start = ticks;
        display.begin(port,[this](const auto& c){ submit(c); },false);
        submit(gpu::cmd::two_d(gpu::cmd::kOp2dFlush,{}));
        if (gpu.flush_and_wait(budget)) throw std::runtime_error("display drain failed");
        display.publish(port);
        std::printf("Display tail cycles=%llu\n",(unsigned long long)(ticks-start));
    }

    void save_screen() const { display.save(port); }

    void dump_cache(std::ofstream& file) {
        dump(file,kv,2*model.cfg.layers*context*d);
    }
};

inline void generate(const fs::path& dir, gpu::driver::CpPort& port,
                     const uint64_t& ticks, uint64_t budget, bool record) {
    Request req(dir);
    Sampler sampler(dir,req.ids);
    Model model=read_model(dir,req.cfg);
    auto output=dir/"device";
    fs::create_directories(output);
    std::ofstream trace, raw, hidden, cache, logits, ids;
    for (auto f : {&trace,&raw,&hidden,&cache,&logits,&ids})
        f->exceptions(std::ios::badbit | std::ios::failbit);
    if (record) {
        raw.open(output/"results.i32",std::ios::binary);
        hidden.open(output/"hidden.f32",std::ios::binary);
        cache.open(output/"kv.f32",std::ios::binary);
    }
    logits.open(output/"logits.f32",std::ios::binary);
    ids.open(output/"ids.txt");
    trace.open(output/"operations.tsv");
    trace << "position\top\tcycles\twarps\n";
    auto begin = ticks;
    Forward forward(dir,model,port,budget,ticks,trace,raw,req);
    std::printf("Loaded SM image and model, cycles=%llu warp_slots=%u\n",
                (unsigned long long)(ticks-begin),unsigned(gpu::cfg::WARPS_PER_SM));
    for (int i=0; i<req.steps; ++i) {
        auto start = ticks;
        Floats values = forward.step(req.ids,hidden);
        int id = sampler.pick(values);
        req.ids.assign(1,id);
        ids << id << std::endl;
        logits.write(reinterpret_cast<const char*>(values.data()),values.size()*sizeof(float));
        std::printf("Step %d id=%d GEMM=%u SM=%u cycles=%llu\n",i,id,forward.projections,
                    forward.launches,(unsigned long long)(ticks-start));
        std::fflush(stdout);  // A pipe to the text frontend can be block-buffered.
        forward.present(id,i+1 == req.steps);
    }
    forward.save_screen();
    if (record) forward.dump_cache(cache);
}
} // namespace tinygpt::sm
