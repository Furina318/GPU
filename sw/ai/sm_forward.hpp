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
#include <functional>
#include <iostream>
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
              ScoreHalf, GatherScores, NormTree, PostGelu, QuantColumns,
              FfnRows, ResidualNorm, EmbedNorm, PostKV, PostStream, PostRows, FfnRowsCached };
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
    const bool batch, pipeline, stream_gemv, stream_prefill;
    const bool joined_post, cached_ffn, overlap_attention;
    // Optional experiment override, fixed for the lifetime of a resident session.
    struct Cuts {
        Word qkv = 256, up = 192, vocab = 768;
        Cuts(const fs::path& dir, bool enabled) {
            const auto path = dir/"gemv_cuts.txt";
            if (!fs::exists(path)) return;
            if (!enabled) throw std::invalid_argument("gemv_cuts.txt requires streamed GEMV");
            std::ifstream in(path);
            int q, u, v;
            std::string extra;
            if (!(in >> q >> u >> v) || in >> extra ||
                q <= 0 || q >= 384 || u <= 0 || u >= 512 || v <= 0 || v >= 1024 ||
                q % 64 || u % 64 || v % 64)
                throw std::invalid_argument("gemv_cuts.txt requires three positive multiples of 64 below 384, 512, 1024");
            qkv = q;
            up = u;
            vocab = v;
        }
    };
    const Cuts cuts;
    // One private completion counter for this in-order queue. Each async
    // consumer finishes before the next PARAMS, including across requests.
    static constexpr uint16_t tail_slot = gpu::cfg::SEM_COUNT-1;
    static constexpr Word tail_addr = gpu::cmd::SEM_BASE + 4*tail_slot;
    Word tail_ticket = 0;
    uint64_t batch_start = 0;
    struct Operation { std::string name; Word warps; };
    std::vector<Operation> queued;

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

    void drain() {
        if (queued.empty()) return;
        if (gpu.flush_and_wait(budget)) {
            gpu.dump();
            throw std::runtime_error("CP failed in batch ending with "+queued.back().name+
                                     " at position "+std::to_string(length));
        }
        const auto elapsed = ticks - batch_start;
        ++waits;
        for (const auto& op : queued) {
            trace << length << '\t' << op.name << '\t';
            if (!batch) trace << elapsed;
            trace << '\t' << op.warps;
            if (batch) {
                trace << '\t' << waits << '\t';
                if (&op == &queued.back()) trace << elapsed;
            }
            trace << '\n';
        }
        queued.clear();
        if (display.pending()) display.publish(port);
    }

    void begin(const gpu::cmd::Cmd& first, Word following_lines = 0) {
        if (!gpu.fits(first,following_lines*gpu::cmd::QUEUE_PAD)) drain();
        if (queued.empty()) batch_start = ticks;
        submit(first);
    }

    void finish(const std::string& name, Word warps=0) {
        queued.push_back({name,warps});
        if (!batch) drain();
    }

    void launch(Op op, const std::vector<Word>& args, Word warps=1, bool overlap_gemm=false) {
        const char* names[] = {"embed","norm","quant","post","gelu","attention","append_kv","norm_quant",
                               "score_half","gather_scores","norm_tree","post_gelu","quant_columns",
                               "ffn_rows","residual_norm","embed_norm","post_kv","post_stream","post_rows","ffn_rows_cached"};
        // BLIT and this step's embedding read disjoint regions on B and A.
        const bool draw = (op == Embed || op == EmbedNorm) && display.pending();
        // Reserve LAUNCH and, if needed, four SETREGs, FILL, BLIT and FLUSH.
        auto arguments = gpu::cmd::params(0,args);
        const auto call = gpu::cmd::launch(gpu.image().entry_off + 4*op,warps,gpu.image().flags,
            gpu::cmd::SEM_NONE,gpu::cmd::SEM_NONE,overlap_gemm ? gpu::cmd::kFlagAsyncLaunch : 0);
        const bool packed = batch && !draw && gpu::cmd::pack_line(arguments,call);
        // Keep an async consumer and the next independent GEMM in one submission.
        begin(arguments,(draw ? 8 : (packed ? 0 : 1)) + overlap_gemm);
        if (draw) display.begin(port,[this](const auto& c){ submit(c); },true);
        if (!packed) submit(call);
        if (draw) submit(gpu::cmd::two_d(gpu::cmd::kOp2dFlush,{}));
        finish(names[op],warps);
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

    bool split_attention(Word rows) const {
        return rows > 1 && (mode == AttentionMode::Dual || mode == AttentionMode::History);
    }

    void attend(Word layer_base, Word rows, Word first=0) {
        const Word heads = d/hd;
        const bool parallel = mode != AttentionMode::Serial && mode != AttentionMode::Reuse;
        // Decode owns whole heads. Split prefill alternates query rows between
        // SMs, with a completed KV append before reading another warp's data.
        const bool split = split_attention(rows);
        const bool history = mode == AttentionMode::History && rows == 1 &&
                             heads == 4 && hd == 32 && length >= 16;
        const Word slots = !parallel ? 1 : (dual_attention() && !split ? heads/2 : heads);
        const Word warps = slots + (dual_attention() ? gpu::cfg::WARPS_PER_SM : 0);
        const Word batch = parallel ? heads : 1;
        for (Word h=0; h<heads; h+=batch) {
            Word key = layer_base+4*h*context*hd;
            std::vector<Word> args = {
                work+4*(first*3*d+h*hd), key, key+4*context*d, y+4*(first*d+h*hd),
                Word(length)+first, rows,
                4*d, 4*hd, bits(1.f/std::sqrt(float(hd))), 4*context*hd,
                slots, split ? 0 : slots, split, mode != AttentionMode::Serial,
                gpu::cfg::WARPS_PER_SM};
            if (split && !pipeline) launch(AppendKV,args,warps);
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
                // Between prefix and suffix only Quant updates PARAMS (words
                // 0..5). The remaining attention geometry is still resident.
                // Seven words plus the two command headers fit one ring line.
                if (first) args.resize(7);
                launch(Attention,args,warps,first != 0);
            }
        }
    }

    // The eight local peaks live in the unused gap before the token buffer.
    static constexpr Word peaks = scales + 2048;
    bool columns(Word rows) const {
        return ops == OpMode::Columns && d == 128 && rows == 1 && gpu::cfg::WARPS_PER_SM == 4;
    }

    void normalize(const Norm& norm, Word input, Word rows) {
        const Word packers = std::min(rows,capacity(Quant));
        const Word gamma = params.at(&norm.scale), beta = params.at(&norm.bias);
        if (pipeline || ((ops == OpMode::Fused || ops == OpMode::Columns) && rows == 1 && d == 128)) {
            const bool tree = rows == 1 && norm_mode != NormMode::Strict;
            const Word warps = tree && norm_mode == NormMode::Fast ? 4 : packers;
            launch(tree ? NormTree : NormQuant,{input,GemmLayout::a_addr,gamma,beta,rows,d,warps,scales},warps);
        } else {
            launch(NormOp,{input,y,gamma,beta,rows,d,packers},packers);
            launch(Quant,{y,GemmLayout::a_addr,scales,rows,d,packers},packers);
        }
    }

    void quantize(Word input, Word rows, Word k, Word first=0) {
        if (columns(rows)) {
            launch(QuantColumns,{input,GemmLayout::a_addr,scales,k,peaks},k == 512 ? 8 : 4);
        } else {
            const Word warps = std::min(rows,capacity(Quant));
            launch(Quant,{input+4*first*k,GemmLayout::a_addr+first*k,scales+4*first,rows,k,warps},warps);
        }
    }

    void gemm_tile(const Linear& w, Word rows, Word first, Word a, uint16_t signal=gpu::cmd::SEM_NONE) {
        begin(layout.descriptor(w,rows,first,a,signal));
        finish(w.name);
        ++projections;
    }

    void gemm(const Linear& w, Word rows, Word a=GemmLayout::a_addr) {
        gemm_tile(w,rows,0,a);
        if (integers.is_open()) dump(integers,GemmLayout::c_addr,rows*w.n);
    }

    // Publish prefix C, then let a single SM launch consume both ranges.
    // Only the second GEMV signals, after its final write response. Every
    // warp checks that ticket before it reads a channel in the suffix.
    void gemv_stream(const Linear& w, Word output, Word cut, bool gelu=false) {
        constexpr Word warps = 8, group = warps*8;
        if (cut%group || w.n%group) throw std::invalid_argument("partial GEMV warp group");
        auto prefix = layout.gemv_slice(w,0,cut);
        auto suffix = layout.gemv_slice(w,cut,w.n-cut,tail_slot);
        begin(prefix);
        finish(w.name);
        ++tail_ticket;
        const Word weights = params.at(&w.q.scales);
        const Word bias = w.bias.empty() ? 0 : params.at(&w.bias);
        if (gelu) {
            launch(PostGelu,{output,GemmLayout::c_addr,scales,peaks,weights,bias,
                             cut/group,tail_addr,tail_ticket},warps,true);
        } else {
            launch(PostStream,{GemmLayout::c_addr,scales,weights,bias,0,output,1,cut,warps,
                               Word(w.n)-cut,tail_addr,tail_ticket},warps,true);
        }
        begin(suffix);
        finish(w.name);
        projections += 2;
        if (integers.is_open()) dump(integers,GemmLayout::c_addr,w.n);
    }

    // Up reads at most 128x128 bytes. The fused consumer can write down's
    // 128x512 packed bytes and 128 scales while the next up tile runs.
    static constexpr Word down_a = GemmLayout::a_addr + 128*128;
    static constexpr Word down_scales = scales + 128*4;
    static_assert(down_a + 128*512 <= GemmLayout::c_addr && down_scales + 128*4 <= peaks);

    // Keep complete 8-row weight reuse groups together. Only the last
    // group can be short. Both consumers need at least one full warp group.
    static Word row_cut(Word rows) { return ((rows+7)/16)*8; }
    bool stream_rows(Word rows) const { return stream_prefill && rows >= 16; }

    void up_tiles(const Linear& w, Word rows) {
        const Word cut = row_cut(rows);
        Word first = 0;
        for (Word count : {cut, rows-cut}) {
            if (!count) continue;
            gemm_tile(w,count,first,GemmLayout::a_addr);
            const bool last = first+count == rows;
            // Snapshot all up results before down reuses the start of C.
            // Draining after the last launch would separate it from down[0:cut].
            if (last && stream_rows(rows) && integers.is_open())
                dump(integers,GemmLayout::c_addr,rows*w.n);
            // GEMM is synchronous. CP also waits for the previous async SM
            // launch before it updates PARAMS for the next tile.
            launch(cached_ffn && stream_rows(rows) ? FfnRowsCached : FfnRows,
                   {down_a+first*512,GemmLayout::c_addr+4*first*512,
                    scales+4*first,down_scales+4*first,
                    params.at(&w.q.scales),params.at(&w.bias),count},
                   std::min(count,8u),!last || stream_rows(rows));
            first += count;
        }
        if (!stream_rows(rows) && integers.is_open()) dump(integers,GemmLayout::c_addr,rows*w.n);
    }

    void post(const Linear& w, Word rows, Word output, Word residual, Word row_scales, Word kv_dst=0,
              Word first=0, bool overlap=false) {
        const Word warps = column_warps(Post,w.n);
        const Word offset = 4*first*w.n;
        std::vector<Word> args = {GemmLayout::c_addr+offset,row_scales+4*first,params.at(&w.q.scales),
                                 w.bias.empty()?0:params.at(&w.bias),residual ? residual+offset : 0,
                                 output+offset,rows,Word(w.n),warps};
        // Work has interleaved QKV rows. KV has a separate plane for each head.
        if (kv_dst) args.push_back(kv_dst+4*first*hd);
        launch(kv_dst ? PostKV : Post,args,warps,overlap);
    }

    void project_rows(const Linear& w, Word rows, Word output, Word residual,
                      Word a, Word row_scales, Word kv_dst=0, bool prefix_ready=false) {
        const Word cut = row_cut(rows);
        // For down, the preceding async ffn_rows still reads up C[cut:].
        // down C[:cut] is only 128 columns wide, up C is 512. The PARAMS
        // before post waits for that consumer before down can read A[cut:].
        if (!prefix_ready) gemm_tile(w,cut,0,a);
        if (joined_post && (kv_dst || residual)) {
            // One warp per SM observes the ticket before the first suffix
            // read. All warps keep their channel parameters across the cut.
            launch(PostRows,{GemmLayout::c_addr,row_scales,params.at(&w.q.scales),params.at(&w.bias),
                             output,kv_dst,cut,rows-cut,tail_addr,++tail_ticket},8,true);
            gemm_tile(w,rows-cut,cut,a,tail_slot);
            if (integers.is_open()) dump(integers,GemmLayout::c_addr,rows*w.n);
            return;
        }
        post(w,cut,output,residual,row_scales,kv_dst,0,true);
        gemm_tile(w,rows-cut,cut,a);
        if (integers.is_open()) dump(integers,GemmLayout::c_addr,rows*w.n);
        post(w,rows-cut,output,residual,row_scales,kv_dst,cut);
    }

    void project(const Linear& w, Word output, Word rows, Word kv_dst=0) {
        if (stream_rows(rows))
            return project_rows(w,rows,output,0,GemmLayout::a_addr,scales,kv_dst);
        gemm(w,rows);
        post(w,rows,output,0,scales,kv_dst);
    }

    // The caller has prepared A. A fused residual also prepares the next A.
    void residual(const Linear& w, Word rows, const Norm* next_norm, bool packed_down=false) {
        const Word row_scales = packed_down ? down_scales : scales;
        const Word a = packed_down ? down_a : GemmLayout::a_addr;
        if (stream_rows(rows)) return project_rows(w,rows,x,x,a,row_scales);
        gemm(w,rows,a);
        if (next_norm) {
            launch(ResidualNorm,{GemmLayout::c_addr,params.at(&w.q.scales),params.at(&w.bias),
                   row_scales,x,GemmLayout::a_addr,params.at(&next_norm->scale),
                   params.at(&next_norm->bias),scales},4);
        } else {
            post(w,rows,x,x,row_scales);
        }
    }

    void feed_forward(const Block& b, Word rows, const Norm* next_norm) {
        const bool tiled = pipeline && rows >= 8;
        if (tiled) {
            up_tiles(b.up,rows);
        } else {
            if (stream_gemv && rows == 1) {
                gemv_stream(b.up,work,cuts.up,true);
            } else if (columns(rows)) {
                gemm(b.up,rows);
                launch(PostGelu,{work,GemmLayout::c_addr,scales,peaks,
                                 params.at(&b.up.q.scales),params.at(&b.up.bias),8},8);
            } else {
                project(b.up,work,rows);
                const Word groups = column_warps(Gelu,rows*b.up.n);
                launch(Gelu,{work,rows*b.up.n,groups},groups);
            }
            quantize(work,rows,b.down.k);
        }
        residual(b.down,rows,next_norm,tiled);
    }

    void dump(std::ofstream& file, Word addr, Word count) {
        drain(); // A diagnostic read must see the result before scratch reuse.
        for (Word i=0; i<count; ++i) {
            Word value = port.peek(addr+i*4);
            file.write(reinterpret_cast<const char*>(&value),4);
        }
    }

public:
    unsigned projections=0, launches=0, waits=0;
    void report_schedule() const {
        std::printf("stream_gemv=%d stream_prefill=%d",stream_gemv,stream_prefill);
        std::printf(" joined_post=%d cached_ffn=%d overlap_attention=%d",joined_post,cached_ffn,overlap_attention);
        if (stream_gemv) std::printf(" gemv_cuts=%u,%u,%u",cuts.qkv,cuts.up,cuts.vocab);
        std::printf("\n");
    }
    Forward(const fs::path& dir, const Model& m, gpu::driver::CpPort& p, uint64_t limit,
            const uint64_t& cycles, std::ofstream& log, std::ofstream& raw, const Request& req, bool batching)
        : port(p), gpu(p), display(dir,p), model(m), d(m.cfg.width), hd(d/m.cfg.heads), context(m.cfg.context),
          mode(req.attention), ops(req.ops), norm_mode(req.norm), budget(limit), layout(m,[&p](Word a,Word v){p.poke(a,v);}),
          trace(log), integers(raw), ticks(cycles), batch(batching),
          pipeline(batch && fs::exists(dir/"pipeline") && ops == OpMode::Columns &&
                   d == 128 && gpu::cfg::WARPS_PER_SM == 4),
          stream_gemv(pipeline && !fs::exists(dir/"serial_gemv")),
          stream_prefill(pipeline && !fs::exists(dir/"serial_prefill")),
          joined_post(stream_prefill && !fs::exists(dir/"split_post")),
          cached_ffn(stream_prefill && fs::exists(dir/"cache_ffn")),
          overlap_attention(stream_prefill && (mode == AttentionMode::Dual || mode == AttentionMode::History) &&
                            !fs::exists(dir/"serial_attention")),
          cuts(dir,stream_gemv) {
        const bool both = dual_attention() || capacity(Gelu) > gpu::cfg::WARPS_PER_SM;
        if ((norm_mode == NormMode::Fast && gpu::cfg::WARPS_PER_SM != 4) ||
            (both && gpu::cfg::NUM_SM < 2) || gpu::cfg::WARPS_PER_SM > 4 ||
            (mode != AttentionMode::Serial && mode != AttentionMode::Reuse &&
             d/hd > gpu::cfg::WARPS_PER_SM))
            throw std::invalid_argument("unsupported SM or warp configuration for request");
        port.mmio_write(gpu::cfg::MMIO_TIMEOUT_CYCLES,Word(std::min<uint64_t>(limit,UINT32_MAX)));
        if (!gpu.load_kernel((dir/"sm.bin").string(),gpu::cmd::IMG_BASE,both?3:1,limit))
            throw std::runtime_error(gpu.error());
        if (stream_gemv || joined_post) tail_ticket = port.peek(tail_addr);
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

    void restart(const fs::path& dir, const Request& req, bool record) {
        if (req.cfg.width != model.cfg.width || mode != req.attention || ops != req.ops ||
            norm_mode != req.norm) throw std::invalid_argument("session configuration changed");
        // The attention bounds exclude old rows. Diagnostic KV dumps also
        // compare unused rows, so clear the previously written prefix there.
        if (record)
            for (Word h=0; h<2*model.cfg.layers*d/hd; ++h)
                for (Word i=0; i<Word(length)*hd; ++i)
                    port.poke(kv+4*(h*context*hd+i),0);
        length = 0;
        projections = launches = waits = 0;
        display.restart(dir,port);
    }

    Floats step(const std::vector<int>& ids, std::ofstream& layers) {
        const Word rows = ids.size();
        if (!rows || rows+length > context) throw std::length_error("context overflow");
        for (Word i=0; i<rows; ++i) port.poke(tokens+4*i,ids[i]);
        const auto& emb = model.embedding;
        const bool fuse = pipeline && rows == 1 && norm_mode == NormMode::Strict;
        if (fuse) {
            const auto& ln = model.blocks.front().ln1;
            launch(EmbedNorm,{tokens,layout.weight(emb),params.at(&emb.q.scales),
                   position+4*d*length,x,GemmLayout::a_addr,params.at(&ln.scale),params.at(&ln.bias),scales},4);
        } else {
            const Word warps = pipeline ? std::min(8u,rows) : 1;
            launch(Embed,{tokens,layout.weight(emb),params.at(&emb.q.scales),
                          position+4*d*length,x,rows,d,warps},warps);
        }
        Word layer_base = kv;
        unsigned layer = 0;
        for (const auto& b : model.blocks) {
            if (!fuse) normalize(b.ln1,x,rows);
            if (stream_gemv && rows == 1) gemv_stream(b.qkv,work,cuts.qkv);
            else project(b.qkv,work,rows,pipeline && split_attention(rows) ? layer_base : 0);
            if (overlap_attention && stream_rows(rows)) {
                // QKV is already visible. Only the query and Y bases move:
                // suffix queries still attend to the entire causal prefix.
                const Word cut = row_cut(rows);
                attend(layer_base,cut);
                quantize(y,cut,b.out.k);
                attend(layer_base,rows-cut,cut);
                gemm_tile(b.out,cut,0,GemmLayout::a_addr);
                quantize(y,rows-cut,b.out.k,cut);
                project_rows(b.out,rows,x,x,GemmLayout::a_addr,scales,0,true);
            } else {
                attend(layer_base,rows);
                quantize(y,rows,b.out.k);
                residual(b.out,rows,fuse ? &b.ln2 : nullptr);
            }
            if (!fuse) normalize(b.ln2,x,rows);
            const auto& next = layer+1 < model.blocks.size() ? model.blocks[layer+1].ln1 : model.final_norm;
            feed_forward(b,rows,fuse ? &next : nullptr);
            if (layers.is_open()) dump(layers,x,rows*d);
            ++layer;
            if (!pipeline && layer < model.blocks.size() && (rows > 1 || layer%2 == 0)) drain();
            layer_base += 8*context*d;
        }
        if (!fuse) normalize(model.final_norm,x+4*(rows-1)*d,1);
        if (stream_gemv && rows == 1) gemv_stream(emb,logits,cuts.vocab);
        else project(emb,logits,1);
        drain(); // Logits are consumed by the host sampler.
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

    // Between completed steps the single-SM board may temporarily load a
    // second shader. Preserve the driver's image metadata and ring position.
    void draw_overlay(Word addr, const gpu::driver::ImageHeader& image, bool append) {
        if (!queued.empty() || addr < gpu::cmd::IMG_BASE + gpu.image().size_bytes ||
            uint64_t(addr)+image.size_bytes > gpu::cmd::IMG_BASE + gpu::cfg::KERNEL_IMG_SIZE)
            throw std::logic_error("unsafe overlay launch");
        submit(gpu::cmd::load_kernel(addr,image.size_bytes,1));
        submit(gpu::cmd::params(0,{Word(append)}));
        submit(gpu::cmd::launch(image.entry_off,append ? 1 : 4,image.flags));
        submit(gpu::cmd::load_kernel(gpu::cmd::IMG_BASE,gpu.image().size_bytes,1));
        if (gpu.flush_and_wait(budget)) throw std::runtime_error("overlay launch failed");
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

    void save_screen() { display.save(port); }

    void dump_cache(std::ofstream& file) {
        dump(file,kv,2*model.cfg.layers*context*d);
    }
};

inline void generate(const fs::path& dir, gpu::driver::CpPort& port,
                     const uint64_t& ticks, uint64_t budget, bool record,
                     const std::function<void()>& report = {}) {
    Request req(dir);
    Model model=read_model(dir,req.cfg);
    const bool batch = fs::exists(dir/"batch") || fs::exists(dir/"pipeline");
    const bool resident = fs::exists(dir/"resident");
    auto output=dir/"device";
    fs::create_directories(output);
    std::ofstream trace, raw, hidden, cache, logits, ids;
    for (auto f : {&trace,&raw,&hidden,&cache,&logits,&ids})
        f->exceptions(std::ios::badbit | std::ios::failbit);
    auto begin = ticks;
    Forward forward(dir,model,port,budget,ticks,trace,raw,req,batch);
    bool reused = false;
    for (;;) {
        Sampler sampler(dir,req.ids);
        if (record) {
            raw.open(output/"results.i32",std::ios::binary);
            hidden.open(output/"hidden.f32",std::ios::binary);
            cache.open(output/"kv.f32",std::ios::binary);
        }
        logits.open(output/"logits.f32",std::ios::binary);
        ids.open(output/"ids.txt");
        trace.open(output/"operations.tsv");
        trace << "position\top\tcycles\twarps" << (batch ? "\tbatch\tbatch_cycles" : "") << '\n';
        std::printf("%s SM image and model, cycles=%llu warp_slots=%u ",
                    reused ? "Reused" : "Loaded",(unsigned long long)(ticks-begin),
                    unsigned(gpu::cfg::WARPS_PER_SM));
        forward.report_schedule();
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
        for (auto f : {&trace,&raw,&hidden,&cache,&logits,&ids})
            if (f->is_open()) f->close();
        std::printf("Compute waits=%u\n",forward.waits);
        if (!resident) break;
        if (report) report();
        std::cout << "Request complete" << std::endl;
        std::string command;
        if (!std::getline(std::cin,command)) break;
        if (command != "RUN") throw std::invalid_argument("expected RUN");
        req = Request(dir);
        begin = ticks;
        forward.restart(dir,req,record);
        reused = true;
    }
}
} // namespace tinygpt::sm
