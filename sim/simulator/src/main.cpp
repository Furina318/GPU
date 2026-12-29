#include "cp.hpp"
#include "frontend/cli.h"
#include "frontend/image_path.h"
#include "frontend/manifest.h"
#include "frontend/runner.h"
#include "debugger.hpp"
#include "log.hpp"
#include "machine.hpp"
#include "sim_port.hpp"
#if defined(SIMU_HAVE_SDL)
#include "sdl_show.hpp"
#endif

#include "driver/cmd_builder.h"   
#include "driver/cp_port.h"       
#include "driver/doorbell.h"      
#include "driver/mem_loader.h"    
#include "driver/ring.h"          
#include "kernels/kernel_specs.h" 
#include "verify/cases_builtin.h" 

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <map>
#include <sstream>
#include <string>
#include <vector>

using namespace simu;

namespace drv     = gpu::driver;
namespace kernels = gpu::kernels;
namespace cmd     = gpu::cmd;

struct Options {
    std::string img = "clear";
    std::string kernel;                 // 空 = 按镜像名推断
    std::string manifest;               // 非空 = 清单模式(.kmeta)
    std::string json_out;               // 清单模式的 JSON 报告
    bool update_golden = false;

    bool debug = false;
    bool verbose = false;
    bool quiet = false;
    bool trace = false;                 // 旧 --trace: 逐条指令
    std::string log_file;
    LogLevel log_level = LogLevel::DEBUG;

    int warps = -1;
    std::map<uint32_t, uint32_t> params;       // 字节偏移 -> 值
    std::map<uint32_t, uint32_t> params_words; // 旧 --params 字下标 -> 值

    uint64_t max_cycles = gpu::cfg::CP_TIMEOUT_CYCLES;
    uint32_t div_cost = CONFIG_SIM_DIV_COST;
    bool strict_mem = DEFAULT_STRICT_MEM;
    bool direct = false;
    bool do_check = true;
    bool do_init = true;
    bool cp_demo = false;
    std::string cp_script;
    std::vector<std::pair<uint32_t, uint32_t>> write_words;
    std::vector<std::pair<std::string, uint32_t>> extra_imgs;
    bool view = false;
    int cp_fill = 0;
    int frames = 1;                     // 模拟器只跑一帧, 接受该选项以保持格式一致
    bool dump_regs = false;
    std::string fb_out;
    std::vector<std::string> dump_specs;
    int fb_w = 640, fb_h = 480;
    uint32_t fb_base = gpu::cfg::FB_BASE;
    bool help = false;
};

static void usage(const char* a0)
{
    fe::print_help(stdout, a0, fe::kSimu, " [kernel.bin]");
}

// 解析命令行: 选项契约全在 sw/frontend/cli.h, 这里只把解析结果翻译成 Options。
static bool parse_args(int argc, char** argv, Options& o)
{
    fe::Parsed p;
    std::string err;
    if (!fe::parse(argc, argv, fe::kSimu, &p, &err)) {
        std::fprintf(stderr, "%s\n", err.c_str());
        return false;
    }
    o.help = p.has("help");
    if (o.help) return true;

    auto num = [](const std::string& s, uint64_t* v) { bool ok = false; *v = fe::parse_u64(s, &ok); return ok; };
    auto bad = [&](const std::string& what) {
        std::fprintf(stderr, "%s\n", what.c_str());
        return false;
    };

    if (!p.positional.empty()) {
        if (p.positional.size() > 1) return bad("多余的参数: " + p.positional[1] + "(一次只跑一个镜像)");
        o.img = p.positional[0];
    }
    if (p.has("image"))   o.img = p.get("image");
    if (p.has("manifest")) o.manifest = p.get("manifest");
    if (p.has("json"))     o.json_out = p.get("json");
    o.update_golden = p.has("update-golden");
    if (p.has("kernel"))  o.kernel = p.get("kernel");
    o.debug   = p.has("debug");
    o.verbose = p.has("verbose");
    o.quiet   = p.has("quiet");
    o.trace   = p.has("trace");
    if (p.has("log"))       o.log_file = p.get("log");
    if (p.has("log-level")) {
        if (!parse_log_level(p.get("log-level").c_str(), o.log_level))
            return bad("--log-level 只接受 trace|debug|info|warn|error");
    }

    uint64_t v = 0;
    if (p.has("warps")) {
        if (!num(p.get("warps"), &v) || v < 1 || v > gpu::cfg::MAX_WARPS) return bad("--warps 需要 1..8");
        o.warps = int(v);
    }
    if (p.has("frames")) {
        if (!num(p.get("frames"), &v) || v < 1) return bad("--frames 需要 >=1");
        o.frames = int(v);
        if (o.frames > 1)
            std::fprintf(stderr, "提示: 模拟器一次只跑一帧, --frames %d 已按 1 帧处理\n", o.frames);
    }

    o.do_check = !p.has("no-check");
    o.do_init  = !p.has("no-init");
    o.direct   = p.has("direct");
    if (p.has("strict-mem")) o.strict_mem = true;
    o.cp_demo  = p.has("cp-demo");
    if (p.has("cp-script")) o.cp_script = p.get("cp-script");
    if (p.has("cp-fill")) {
        if (!num(p.get("cp-fill"), &v)) return bad("--cp-fill 需要数字");
        o.cp_fill = int(v);
    }
    if (p.has("max-cycles")) {
        if (!num(p.get("max-cycles"), &v) || !v) return bad("--max-cycles 需要 >=1");
        o.max_cycles = v;
    }
    if (p.has("div-cost")) {
        if (!num(p.get("div-cost"), &v)) return bad("--div-cost 需要数字");
        o.div_cost = uint32_t(v);
    }
    for (const std::string& s : p.all("write-word")) {
        const size_t eq = s.find('=');
        uint64_t a = 0, w = 0;
        if (eq == std::string::npos || !num(s.substr(0, eq), &a) || !num(s.substr(eq + 1), &w))
            return bad("--write-word 需要 ADDR=VAL: " + s);
        o.write_words.emplace_back(uint32_t(a), uint32_t(w));
    }
    for (const std::string& s : p.all("load-extra")) {
        const size_t at = s.rfind('@');
        uint64_t a = 0;
        if (at == std::string::npos || !num(s.substr(at + 1), &a))
            return bad("--load-extra 需要 PATH@ADDR: " + s);
        o.extra_imgs.emplace_back(s.substr(0, at), uint32_t(a));
    }
    {
        std::string perr;
        if (!fe::collect_params(p, &o.params, &perr)) return bad(perr);
    }

    o.view      = p.has("view");
    o.dump_regs = p.has("dump-regs");
    if (p.has("fb-out")) o.fb_out = p.get("fb-out");
    o.dump_specs = p.all("dump");

    if (p.has("fb")) {
        const std::string s = p.get("fb");
        const size_t x = s.find('x');
        if (x == std::string::npos) return bad("--fb 需要 WxH: " + s);
        uint64_t w = 0, h = 0;
        if (!num(s.substr(0, x), &w) || !num(s.substr(x + 1), &h) || !w || !h)
            return bad("--fb 需要 WxH: " + s);
        o.fb_w = int(w);
        o.fb_h = int(h);
    }
    if (p.has("w")) { if (!num(p.get("w"), &v) || !v) return bad("--w 需要正数"); o.fb_w = int(v); }
    if (p.has("h")) { if (!num(p.get("h"), &v) || !v) return bad("--h 需要正数"); o.fb_h = int(v); }
    if (o.manifest.empty() && !p.has("max-cycles") &&
        (p.has("fb") || p.has("w") || p.has("h")))
        o.max_cycles = fe::canvas_cycles(gpu::cfg::CP_TIMEOUT_CYCLES, o.fb_w, o.fb_h);
    if (p.has("fb-base")) {
        if (!num(p.get("fb-base"), &v)) return bad("--fb-base 需要地址");
        o.fb_base = uint32_t(v);
    }

    // 镜像与内核两边互相推断(与 run-sim 同一条规则)
    const bool image_given  = p.has("image") || !p.positional.empty();
    const bool kernel_given = p.has("kernel");
    if (o.kernel.empty()) o.kernel = fe::base_name(o.img);
    if (!image_given && kernel_given && o.kernel != "none") o.img = o.kernel;
    if (gpu::verify::is_sg_frame(o.kernel.c_str())) {
        if (!gpu::sg::fits(o.fb_w, o.fb_h) || o.fb_base != gpu::cfg::FB_BASE)
            return bad("SG 帧内核使用默认 FB_BASE，画布与两块状态缓冲合计最多 15 MiB");
        if (!p.has("max-cycles"))
            o.max_cycles = fe::canvas_cycles(gpu::cfg::CP_TIMEOUT_CYCLES, o.fb_w, o.fb_h);
    }
    if (fe::base_name(o.img) != o.kernel && o.kernel != "none") {
        std::fprintf(stderr,
                     "注意: 镜像 %s 与内核预设 %s 不是同一个程序; 预设的常量布局/期望值"
                     "是按 %s 写的, 结果大概对不上。\n",
                     o.img.c_str(), o.kernel.c_str(), o.kernel.c_str());
    }
    return true;
}

static float    as_fp(uint32_t u) { float f; std::memcpy(&f, &u, 4); return f; }

// 清单模式下模拟器这一侧的后端: 只暴露 5 个原语, 控制流全在 sw/frontend/runner.h
struct SimManifestBackend final : fe::Backend {
    Machine&          gpu;
    CommandProcessor& cp;
    SimManifestBackend(Machine& g, CommandProcessor& c) : gpu(g), cp(c) {}
    const char* name() const override { return "simu"; }
    void poke(uint32_t a, uint32_t w) override { gpu.mem.st_global(a, w); }
    uint32_t peek(uint32_t a) override { return gpu.mem.ld_global(a); }
    void set_view(const fe::View& v) override {
        if (v.has) gpu.fb_base = v.fb_base;
    }
    bool submit_gemm(const gpu::cmd::Cmd& cmd, std::string* err) override {
        return cp.submit(cmd.words, err);
    }
    bool submit_2d(uint8_t op, const std::vector<uint32_t>& args, uint8_t flags, std::string* err) override {
        return cp.submit_2d(op, args, cmd::SEM_NONE, cmd::SEM_NONE, err, flags);
    }
    bool kernel_image(const fe::KernelCall& k, const std::string& path, std::string* err) override
    {
        std::vector<uint8_t> img;
        if (!drv::read_file(path, &img)) { *err = "读不到镜像 " + path; return false; }
        const drv::ImageHeader hdr = drv::parse_header(img);
        const drv::ImageError ie = drv::check_image(img, hdr);
        if (ie != drv::ImageError::kOk) {
            *err = "镜像头不合法: " + std::string(drv::image_error_name(ie));
            return false;
        }
        for (size_t i = 0; i < img.size(); i += 4) {
            const uint32_t w = uint32_t(img[i]) | (uint32_t(img[i + 1]) << 8) |
                               (uint32_t(img[i + 2]) << 16) | (uint32_t(img[i + 3]) << 24);
            gpu.mem.st_global(KERNEL_IMG_BASE + uint32_t(i), w);
        }
        if (!cp.submit_load_kernel(KERNEL_IMG_BASE, uint32_t(img.size()), 0x3, err)) return false;
        uint32_t maxoff = 0;
        for (const auto& kv : k.params) maxoff = std::max(maxoff, kv.first);
        std::vector<uint32_t> pwords(maxoff / 4 + 1, 0);
        for (const auto& kv : k.params) pwords[kv.first / 4] = kv.second;
        if (!pwords.empty() && !cp.submit_params(0, pwords, err)) return false;
        const uint32_t flags = k.has_flags ? k.flags : hdr.flags;
        return cp.submit(cmd::launch(hdr.entry_off, k.warps, flags, cmd::SEM_NONE, cmd::SEM_NONE,
                                     k.async ? cmd::kFlagAsyncLaunch : 0).words, err);
    }
    bool run(uint64_t max_cycles, std::string* err) override {
        cp.set_timeout_cycles(max_cycles > UINT32_MAX ? UINT32_MAX : uint32_t(max_cycles));
        cp.doorbell();
        if (cp.in_error()) {
            *err = cp.error_detail();
            if (err->empty()) *err = "CP 报错";
            return false;
        }
        return true;
    }
    uint64_t cycles() const override { return gpu.cycles(); }
};


struct Profile {
    int warps = 4;
    std::map<uint32_t, uint32_t> params;
};

// 常量区设置
// 常量区参数表全在 sw/kernels/kernel_specs.h(数据), 这里只做"查表 + 求值"。
// 加一个内核 = 在那边加一张表, 不再改 main.cpp。
static Profile profile_for(const std::string& k, int warps_override, int fb_w, int fb_h) {
    Profile p;
    // --warps 对任何内核都生效(包括表里没有的测试内核), 所以先按"默认 4 + 覆盖"定 warps
    p.warps = uint32_t(warps_override > 0 ? warps_override : 4);
    const kernels::Spec* spec = kernels::find(k);
    if (!spec) return p;                     // 未知内核: 只有 warps, 参数由内核自己处理
    if (warps_override <= 0) p.warps = uint32_t(spec->warps);
    kernels::Env env;
    env.fb_w  = uint32_t(fb_w);
    env.fb_h  = uint32_t(fb_h);
    env.warps = p.warps;
    kernels::fill(*spec, env, p.params);
    return p;
}

static uint32_t rd(Machine& m, uint32_t addr) { return m.mem.ld_global(addr); }

// ---------------------------------------------------------------------------
//  sw/verify 的两个适配器: 内核用例层只需要"读内存/写内存"和"打日志"
// ---------------------------------------------------------------------------
namespace {

struct SimMem final : gpu::verify::Mem {
    explicit SimMem(Machine& m) : m_(m) {}
    uint32_t read(uint32_t addr) override { return m_.mem.ld_global(addr); }
    void write(uint32_t addr, uint32_t v) override { m_.mem.st_global(addr, v); }
    Machine& m_;
};

struct SimLog final : gpu::verify::LogSink {
    void info(const std::string& s) override { LogI("%s", s.c_str()); }
    void error(const std::string& s) override { LogE("%s", s.c_str()); }
};

}  // namespace

// 每个内核的输入初始化 / 每帧参数 / 结果校验都在 sw/verify/cases_builtin.h:
// 加一个内核 = 在那边加一张表项, 本文件不用改(以前要在这里和 tb_main 各写一遍)。

// 打印启动信息
static void print_banner(const Options& o, Machine& m, CommandProcessor& cp,
                         const std::vector<uint8_t>& img_bytes, const std::string& img_name) {
    (void)o;
    char fl[128] = "";
    uint32_t magic = 0, entry = 0, isize = 0, flags = 0, crc = 0, csize = 0;
    if (img_bytes.size() >= IMG_HDR_BYTES) {
        auto rd32 = [&](size_t off) {
            return uint32_t(img_bytes[off]) | uint32_t(img_bytes[off + 1]) << 8 |
                   uint32_t(img_bytes[off + 2]) << 16 | uint32_t(img_bytes[off + 3]) << 24;
        };
        magic = rd32(0); entry = rd32(4); isize = rd32(8);
        flags = rd32(12); crc = rd32(16); csize = rd32(20);
        const struct { uint32_t bit; const char* n; } fb[] = {
            {1u << gpu::cfg::FLAG_USES_BARRIER, "USES_BARRIER"},
            {1u << gpu::cfg::FLAG_USES_SHARED, "USES_SHARED"},
            {1u << gpu::cfg::FLAG_USES_GLOBAL_WRITE, "USES_GLOBAL_WRITE"},
            {1u << gpu::cfg::FLAG_REQUIRES_SINGLE_SM, "REQUIRES_SINGLE_SM"},
        };
        for (const auto& b : fb) {
            if (!(flags & b.bit)) continue;
            if (fl[0]) std::strncat(fl, "|", sizeof(fl) - std::strlen(fl) - 1);
            std::strncat(fl, b.n, sizeof(fl) - std::strlen(fl) - 1);
        }
    }
    std::printf("\033[1;32mSimpleGPU 模拟器 \033[0m\n");
    std::printf(" 硬件规模 : %d SM × %d warp × %d lane = 最多 %d 线程并行\n",
                NUM_SM, WARPS_PER_SM, WARP_SIZE, NUM_SM * WARPS_PER_SM * WARP_SIZE);
    std::printf("            指令 SRAM %dKB/SM(%d 条), 共享内存 %dKB/SM\n",
                INSTR_SRAM_SIZE / 1024, INSTR_WORDS, SHARED_SIZE / 1024);
    std::printf(" 周期模型   每 SM 每周期发射 %u 条，div/rem 占用 %u 周期\n"
                "            共享存储冲突计时%s，严格访存检查%s\n",
                m.model.issue_per_sm, m.model.div_cost, m.model.shared_conflicts ? "开启" : "关闭",
                m.strict_mem ? "开启" : "关闭");
    std::printf(" 内核镜像 : %s\n", img_name.c_str());
    std::printf("            magic=0x%08x(%s) entry=0x%03x image_size=%u code_size=%u crc=0x%08x\n",
                magic, magic == IMG_MAGIC ? "SGK1" : "非法!", entry, isize, csize, crc);
    std::printf("            image_flags=0x%x (%s)   SM_KERNEL_MASK=0x%x\n", flags,
                fl[0] ? fl : "无", 0);
    std::printf(" 驱动/CP  : CMD_QUEUE_BASE=0x%08x SIZE=%u  SEM_BASE=0x%08x  TIMEOUT_CYCLES=%u\n",
                cp.queue_base(), cp.queue_size(), cp.sem_base(), cp.timeout_cycles());
    std::printf("            CONST_BASE=0x%08x(4KB)  FB_BASE=0x%08x  DDR_BASE=0x%08x\n",
                CONST_BASE, m.fb_base, DDR_BASE);
    std::printf("--------------------------------------------------------------------------------\n");
}

// 从环形队列里把命令流读出来打印
static void print_cmd_stream(Machine& m, CommandProcessor& cp) {
    const uint32_t qend = cp.queue_base() + cp.queue_size();
    int total = 0;
    for (uint32_t q = cp.head(); q != cp.tail();) {
        const uint32_t len = rd(m, q) >> 16;
        if (len < 2) break;
        q += len * 4;
        if (q >= qend) q -= cp.queue_size();
        ++total;
    }
    std::printf(" 命令流   : %u 字节, %d 条命令, 区间 [0x%08x, 0x%08x)\n",
                (cp.tail() - cp.head() + cp.queue_size()) % cp.queue_size(), total, cp.head(), cp.tail());
    uint32_t p = cp.head();
    int idx = 0;
    while (p != cp.tail()) {
        const uint32_t w0 = rd(m, p), w1 = rd(m, p + 4);
        const uint32_t len = w0 >> 16;
        const uint8_t op = uint8_t(w0), cfl = uint8_t(w0 >> 8);
        const uint16_t sig = uint16_t(w1 >> 16), wait = uint16_t(w1);
        if (len < 2) break;
        const std::string s_sig = sig == SEM_NONE ? "0xFFFF" : std::to_string(sig);
        const std::string s_wait = wait == SEM_NONE ? "0xFFFF" : std::to_string(wait);
        std::printf("   [%d] @0x%08x %-12s len=%-3u cmd_flags=0x%x signal=%s wait=%s\n",
                    idx, p, cmd_opcode_name(op), len, cfl, s_sig.c_str(), s_wait.c_str());
        if (op == CMD_LOAD_KERNEL)
            std::printf("        src_addr=0x%08x size=%u sm_mask=0x%x\n",
                        rd(m, p + 8), rd(m, p + 12), rd(m, p + 16));
        else if (op == CMD_PARAMS) {
            const uint32_t off = rd(m, p + 8) & 0xFFFFu, n = rd(m, p + 12) & 0xFFFFu;
            std::printf("        常量区 0x%08x + 0x%03x, N=%u:", CONST_BASE, off, n);
            for (uint32_t i = 0; i < n && i < 12; ++i)
                std::printf(" [%u]=0x%08x", off / 4 + i, rd(m, p + 16 + i * 4));
            std::printf("%s\n", n > 12 ? " ..." : "");
        } else if (op == CMD_LAUNCH) {
            const uint32_t pc = rd(m, p + 8), nw = rd(m, p + 12) & 0xFFu, lf = rd(m, p + 16);
            std::printf("        kernel_pc=0x%03x num_warps=%u(%u 线程) launch_flags=0x%x\n",
                        pc, nw, nw * WARP_SIZE, lf);
        }
        p += len * 4;
        if (p >= qend) p -= cp.queue_size();
        ++idx;
    }
    std::printf("--------------------------------------------------------------------------------\n");
}

static void print_launch_summary(Machine& m) {
    std::printf(" LAUNCH 分发: %u 个 warp × %d lane = %u 个线程\n", m.num_warps(), WARP_SIZE,
                unsigned(m.threads()));
    for (uint32_t i = 0; i < m.num_warps(); ++i)
        std::printf("   warp %u → SM%d 槽 %d   PC=0x%03x  (warp 内 lane 0..%d)\n",
                    i, m.warp_sm(int(i)), m.warp_slot(int(i)), m.kernel_pc(), WARP_SIZE - 1);
    std::printf("   SM0 常驻 %d 个 warp, SM1 常驻 %d 个 warp; 共享内存按 warp 私有分区\n",
                m.sm[0].resident, m.sm[1].resident);
    std::printf("================================================================================\n");
}

static void print_report(Machine& m, CommandProcessor& cp) {
    const RunStats& s = m.stats;
    int act_sm = 0;
    for (int t = 0; t < NUM_SM; ++t) if (m.sm[t].resident > 0) ++act_sm;
    const double ipc_sm = (s.cycles && act_sm) ? double(s.issued) / double(s.cycles) / act_sm : 0.0;
    std::printf("\n--------------------------------------------------------------------------------\n");
    std::printf(" 运行结果\n");
    std::printf("   结束原因 : %s%s%s\n", m.stop().name(),
                m.stop().detail.empty() ? "" : " —— ", m.stop().detail.c_str());
    std::printf("   周期     : %llu   活跃 SM %d 个 ⇒ 每 SM 每周期发射 %.2f 条\n",
                (unsigned long long)s.cycles, act_sm, ipc_sm);
    std::printf("   指令     : %llu 条 warp-指令", (unsigned long long)s.issued);
    for (int i = 0; i < int(m.num_warps()); ++i)
        std::printf("%s w%d=%llu", i ? "," : " (", i, (unsigned long long)s.retired[i]);
    if (m.num_warps()) std::printf(")");
    std::printf("; FP 指令 %llu 条 ⇒ %.1f 个 lane-FMA/周期\n", (unsigned long long)s.fp_ops,
                s.cycles ? double(s.fp_ops) * WARP_SIZE / double(s.cycles) : 0.0);
    std::printf("   barrier  : %llu 次, 等待造成 %llu 个 warp-周期空转\n",
                (unsigned long long)s.barriers, (unsigned long long)s.issue_stall_barrier);
    std::printf("   发散     : %llu 次压栈 / %llu 次收敛, SIMT 栈最深 %llu/8\n",
                (unsigned long long)s.divergences, (unsigned long long)s.reconvergences,
                (unsigned long long)s.stack_max);
    std::printf("   访存     : ld.g %llu, st.g %llu (共 %llu 个 32B 行请求 ⇒ 平均每次 %.2f 行)\n",
                (unsigned long long)s.ld_global, (unsigned long long)s.st_global,
                (unsigned long long)s.gmem_lines,
                (s.ld_global + s.st_global) ? double(s.gmem_lines) / double(s.ld_global + s.st_global) : 0.0);
    std::printf("              ld.s %llu, st.s %llu (bank 冲突额外 %llu 拍)\n",
                (unsigned long long)s.ld_shared, (unsigned long long)s.st_shared,
                (unsigned long long)s.shared_extra_cycles);
    if (s.unmapped_access)
        std::printf("              已知内存区之外的访问 %llu 次(驱动自分配缓冲属正常)\n",
                    (unsigned long long)s.unmapped_access);
    std::printf("   2D 引擎  : %s(状态 0x%x, 错误 %s, 待落盘 %d 字) FB %ux%u fmt=%u stride=%u\n",
                gfx_err_name(cp.gfx().error_code()), cp.gfx().status(),
                gfx_err_name(cp.gfx().error_code()), cp.gfx().rop_pending(),
                cp.gfx().fb_w(), cp.gfx().fb_h(), cp.gfx().fb_fmt(), 0u);
    {
        const G3Stats& g3 = cp.gfx3().stats();
        std::printf("   3D 引擎  : %s(状态 0x%x, 错误 %s) FB %ux%u 三角形 %llu(剔除 %llu, 丢弃 %llu) "
                    "像素 %llu(深度失败 %llu) 深度访问 %llu\n",
                    gfx_err_name(cp.gfx3().error_code()), cp.gfx3().status(),
                    gfx_err_name(cp.gfx3().error_code()), cp.gfx3().fb_w(), cp.gfx3().fb_h(),
                    (unsigned long long)g3.tris, (unsigned long long)g3.tris_culled,
                    (unsigned long long)g3.tris_rejected, (unsigned long long)g3.px_draw,
                    (unsigned long long)g3.px_zfail, (unsigned long long)g3.depth_ops);
    }
    std::printf("   状态     : SM_DONE=0x%x SM_KERNEL_MASK=0x%x SM0_ERROR=%s SM1_ERROR=%s CP_ERROR=%s IRQ=0x%x\n",
                m.mmio_read(MMIO_SM_DONE), m.mmio_read(MMIO_SM_KERNEL_MASK), sm_err_name(m.sm[0].error),
                sm_err_name(m.sm[1].error), cp_err_name(cp.error()), cp.irq_status());
    for (int t = 0; t < NUM_SM; ++t) {
        if (m.sm[t].error == SmErr::NONE) continue;
        std::printf("   SM%d 出错 @FAULT_PC=0x%04x (warp %d):\n", t, m.sm[t].fault_pc, m.sm[t].fault_warp);
        uint32_t inst = 0;
        if (m.mem.fetch(t, m.sm[t].fault_pc, inst)) {
            DecodedInst d;
            if (decode(inst, d))
                std::printf("     0x%04x  0x%08x  %s\n", m.sm[t].fault_pc, inst, itrace(d, m.sm[t].fault_pc).c_str());
            else
                std::printf("     0x%04x  0x%08x  <非法指令>\n", m.sm[t].fault_pc, inst);
        }
    }
    if (!s.icount.empty()) {
        std::vector<std::pair<std::string, uint64_t>> v(s.icount.begin(), s.icount.end());
        std::sort(v.begin(), v.end(), [](const std::pair<std::string, uint64_t>& a,
                                         const std::pair<std::string, uint64_t>& b) { return a.second > b.second; });
        std::printf("   指令分布 : ");
        int n = 0;
        for (const auto& kv : v) {
            std::printf("%s=%llu ", kv.first.c_str(), (unsigned long long)kv.second);
            if (++n % 6 == 0) std::printf("\n              ");
        }
        std::printf("\n");
    }
    std::printf("--------------------------------------------------------------------------------\n");
}

static bool write_ppm(const std::string& path, Machine& m, int w, int h) {
    FILE* f = std::fopen(path.c_str(), "wb");
    if (!f) return false;
    std::fprintf(f, "P6\n%d %d\n255\n", w, h);
    for (int i = 0; i < w * h; ++i) {
        const uint32_t px = m.mem.ld_global(m.fb_base + uint32_t(i) * 4);
        const uint8_t rgb[3] = {uint8_t(px >> 16), uint8_t(px >> 8), uint8_t(px)};
        std::fwrite(rgb, 1, 3, f);
    }
    std::fclose(f);
    return true;
}

// --dump ADDR,LEN[,FILE]: 把一段全局内存导出为文本(每行 "地址 十六进制 浮点")
static int dump_region(Machine& m, const std::string& spec) {
    const size_t c1 = spec.find(',');
    if (c1 == std::string::npos) { std::fprintf(stderr, "--dump 需要 ADDR,LEN[,FILE] 形式\n"); return 1; }
    const size_t c2 = spec.find(',', c1 + 1);
    const uint32_t addr = uint32_t(std::strtoul(spec.substr(0, c1).c_str(), nullptr, 0));
    const uint32_t len  = uint32_t(std::strtoul(spec.substr(c1 + 1, c2 - c1 - 1).c_str(), nullptr, 0));
    FILE* out = stdout;
    if (c2 != std::string::npos) {
        const std::string path = spec.substr(c2 + 1);
        out = std::fopen(path.c_str(), "w");
        if (!out) { std::fprintf(stderr, "打不开导出文件 %s\n", path.c_str()); return 1; }
    }
    for (uint32_t i = 0; i < len; ++i) {
        const uint32_t a = addr + i * 4, v = m.mem.ld_global(a);
        std::fprintf(out, "0x%08x 0x%08x %.9g\n", a, v, double(as_fp(v)));
    }
    if (out != stdout) { std::fclose(out); LogI("内存已导出: %s (0x%08x + %u 字)", spec.substr(c2 + 1).c_str(), addr, len); }
    return 0;
}

// --cp-script: 把文件里的每一行变成一条命令(CP 边界/异常路径的测试入口)
static bool run_cp_script(CommandProcessor& cp, Machine& gpu, const std::string& path, std::string* err) {
    FILE* f = std::fopen(path.c_str(), "r");
    if (!f) { *err = "打不开命令脚本 " + path; return false; }
    char line[1024];
    int lineno = 0;
    bool ok = true;
    while (std::fgets(line, sizeof(line), f)) {
        ++lineno;
        std::string t = line;
        const size_t hash = t.find('#');
        if (hash != std::string::npos) t = t.substr(0, hash);
        std::istringstream is(t);
        std::vector<std::string> tok;
        std::string w;
        while (is >> w) tok.push_back(w);
        if (tok.empty()) continue;
        auto num = [&](size_t i) { return uint32_t(std::strtoul(tok[i].c_str(), nullptr, 0)); };
        // 2D 命令行末尾可跟 signal_id / wait_id(GFX.md §7.1: wait_id 用来等 LAUNCH 完成)
        auto sig_of  = [&](size_t i) { return i < tok.size() ? uint16_t(num(i)) : SEM_NONE; };
        auto wait_of = [&](size_t i) { return i < tok.size() ? uint16_t(num(i)) : SEM_NONE; };
        const std::string& c = tok[0];
        bool r = true;
        if (c == "nop" && tok.size() >= 2)                                  r = cp.submit_nop(num(1), err);
        else if (c == "load_kernel" && tok.size() >= 4)                      r = cp.submit_load_kernel(num(1), num(2), uint8_t(num(3)), err);
        else if (c == "params" && tok.size() >= 3) {
            std::vector<uint32_t> vals;
            for (size_t i = 2; i < tok.size(); ++i) vals.push_back(num(i));
            r = cp.submit_params(num(1), vals, err);
        }
        else if (c == "launch" && tok.size() >= 4) {
            const uint16_t sig = tok.size() > 4 ? uint16_t(num(4)) : SEM_NONE;
            const uint16_t wait = tok.size() > 5 ? uint16_t(num(5)) : SEM_NONE;
            r = cp.submit_launch(num(1), num(2), num(3), sig, wait, err);
        }
        else if (c == "write_reg" && tok.size() >= 3)                        r = cp.submit_write_reg(num(1), num(2), err);
        else if (c == "read_reg" && tok.size() >= 3)                         r = cp.submit_read_reg(num(1), num(2), err);
        else if (c == "signal" && tok.size() >= 3)                           r = cp.submit_signal(num(1), num(2), err);
        else if (c == "wait" && tok.size() >= 3)                             r = cp.submit_wait(num(1), num(2), err);
        else if (c == "fence")                                               r = cp.submit_fence(err);
        else if (c == "irq" && tok.size() >= 2)                              r = cp.submit_irq(uint8_t(num(1)), err);
        else if (c == "gemm" && tok.size() >= 17) {
            uint32_t d[16];
            for (int i = 0; i < 16; ++i) d[i] = num(size_t(i + 1));
            r = cp.submit_gemm(d, err);
        }
        else if (c == "mem" && tok.size() >= 3) {   // host 写全局内存(驱动自分配缓冲: 顶点/纹理/源图)
            for (size_t i = 2; i < tok.size(); ++i) gpu.mem.st_global(num(1) + uint32_t(i - 2) * 4u, num(i));
            LogI("host 写内存 0x%08x 起 %zu 字", num(1), tok.size() - 2);
            continue;
        }
        else if (c == "setreg" && tok.size() >= 3)                           r = cp.submit_2d(GFX_CMD_SET_REG, {num(1), num(2)}, sig_of(3), wait_of(4), err);
        else if (c == "flush")                                              r = cp.submit_2d(GFX_CMD_FLUSH, {}, sig_of(1), wait_of(2), err);
        else if (c == "fill" && tok.size() >= 7)
            r = cp.submit_2d(GFX_CMD_FILL,
                             {num(1), num(2), num(3) | (num(4) << 16), num(5) | (num(6) << 16)},
                             sig_of(7), wait_of(8), err);
        // blit <src> <dst> <src_stride> <x> <y> <w> <h> <flags> <colkey> [signal_id] [wait_id]
        else if (c == "blit" && tok.size() >= 10)
            r = cp.submit_2d(GFX_CMD_BLIT,
                             {num(1), num(2), num(3), num(4) | (num(5) << 16),
                              num(6) | (num(7) << 16), num(8), num(9)},
                             sig_of(10), wait_of(11), err);
        // draw <vtx_addr> <vtx_count> <flags> [signal_id] [wait_id]
        // word4 = vtx_format(0 = 6×f32) | prim(0 = 三角形列表), word5 = flags(GFX.md §4.3)
        else if (c == "draw" && tok.size() >= 4)
            r = cp.submit_2d(GFX_CMD_DRAW, {num(1), num(2), 0, num(3), 0, 0},
                             sig_of(4), wait_of(5), err);
        // ── 3D 引擎(GFX.md §10): 顶点缓冲用 `mem` 命令塞, 三条命令就够了 ──
        else if (c == "3dsetreg" && tok.size() >= 3)                         r = cp.submit_3d(CMD_3D_SET_REG, {num(1), num(2)}, sig_of(3), wait_of(4), err);
        else if (c == "3dclear" && tok.size() >= 3)                          r = cp.submit_3d(CMD_3D_CLEAR, {num(1), num(2), 0, 0}, sig_of(3), wait_of(4), err);
        // 3ddraw <vtx_addr> <vtx_count> <flags> [signal_id] [wait_id]  (vtx_fmt=0, prim=0)
        else if (c == "3ddraw" && tok.size() >= 4)                           r = cp.submit_3d(CMD_3D_DRAW, {num(1), num(2), 0, num(3), 0, 0}, sig_of(4), wait_of(5), err);
        else if (c == "mmio" && tok.size() >= 3) {   // host 直接写 MMIO(与 WRITE_REG 等价, CMDS §6.2/§7)
            const uint32_t a2 = num(1);
            if (a2 >= MMIO_END) { *err = "MMIO 偏移越界"; r = false; }
            else { LogI("host 直接写 MMIO 0x%02x ← 0x%x", a2, num(2)); gpu.mmio_write(a2, num(2)); continue; }
        }
        else if (c == "doorbell") { cp.doorbell(); continue; }
        else r = (*err = "第 " + std::to_string(lineno) + " 行: 未知命令或不完整的参数: " + c, false);
        if (!r) {
            std::fprintf(stderr, "命令脚本 %s 第 %d 行失败: %s\n", path.c_str(), lineno, err->c_str());
            ok = false;
            break;
        }
        LogD("脚本第 %d 行: %s", lineno, c.c_str());
    }
    std::fclose(f);
    return ok;
}

int main(int argc, char** argv) {
    Options o;
    if (!parse_args(argc, argv, o)) { usage(argv[0]); return 1; }
    if (o.help) { usage(argv[0]); return 0; }

    logger().set_file_level(o.log_level);
    logger().set_console_level(o.quiet ? LogLevel::ERR
                                       : (o.verbose || o.trace ? LogLevel::TRACE : LogLevel::INFO));
    if (o.trace) logger().set_ring_level(LogLevel::TRACE);
    if (!o.log_file.empty() && !logger().open_file(o.log_file)) {
        std::fprintf(stderr, "打不开日志文件 %s\n", o.log_file.c_str());
        return 1;
    }
    LogI("SimpleGPU started: %s", argv[0]);

    // ── 清单模式: 与 run-sim 跑同一份 .kmeta, 走同一个 sw/frontend/runner.h ──
    if (!o.manifest.empty()) {
        fe::Manifest manifest;
        std::string merr;
        if (!fe::parse_manifest(o.manifest, &manifest, &merr)) {
            std::fprintf(stderr, "%s\n", merr.c_str());
            return 1;
        }
        Machine gpu;
        CommandProcessor cp(gpu);
        cp.set_timeout_cycles(o.max_cycles > UINT32_MAX ? UINT32_MAX : uint32_t(o.max_cycles));
        gpu.model.div_cost = o.div_cost;
        gpu.strict_mem     = o.strict_mem;
        SimManifestBackend be(gpu, cp);
        fe::RunOptions ro;
        ro.update_golden = o.update_golden;
        ro.quiet         = o.quiet;
        fe::RunResult res;
        const int rc = fe::run_manifest(manifest, be, ro, o.max_cycles, &res);
        if (!res.error.empty()) std::fprintf(stderr, "%s\n", res.error.c_str());
        if (!o.json_out.empty() && !fe::write_json(o.json_out, manifest, "simu", res))
            std::fprintf(stderr, "写不了 JSON 报告 %s\n", o.json_out.c_str());
        return rc;
    }
    if (!o.json_out.empty()) {
        std::fprintf(stderr, "--json 只在 --manifest 模式下有定义\n");
        return 1;
    }

    // 读镜像 + 校验镜像头:走 sw/driver/mem_loader,判据与 CP 的 ST_LOADK_ND 一致
    // (magic=SGK1 / entry 4B 对齐且 >=32 / size 与文件等长 / payload==size-entry /
    //  reserved 为 0 / CRC32 覆盖 [entry,size))。
    {
        std::vector<std::string> tried;
        const std::string resolved = fe::resolve_image(o.img, &tried);
        if (resolved.empty()) {
            std::fprintf(stderr, "读不到镜像 %s; 试过:\n", o.img.c_str());
            for (const std::string& t : tried) std::fprintf(stderr, "  %s\n", t.c_str());
            return 1;
        }
        o.img = resolved;
    }
    std::vector<uint8_t> img;
    if (!drv::read_file(o.img, &img)) {
        std::fprintf(stderr, "读不到镜像 %s(先 cd sim/simulator && make images)\n", o.img.c_str());
        return 1;
    }
    const drv::ImageHeader hdr = drv::parse_header(img);
    {
        // 驱动侧先按同一套判据看一眼:只报警告,不作判定 —— 权威是 CP 自己的
        // ST_LOADK_ND(真实硬件上驱动也不查 CRC,坏镜像由 CP 报 CMD_ERROR)。
        const drv::ImageError ie = drv::check_image(img, hdr);
        if (ie == drv::ImageError::kOk) {
            LogI("镜像 %s: %u 字节, entry=0x%x, flags=0x%x, crc=0x%08x(头校验通过)",
                 o.img.c_str(), hdr.size_bytes, hdr.entry_off, hdr.flags, hdr.crc32);
        } else {
            LogW("镜像 %s 头校验未通过: %s —— 照常交给 CP,由它报 CMD_ERROR",
                 o.img.c_str(), drv::image_error_name(ie));
        }
    }

    Machine gpu;
    CommandProcessor cp(gpu);
    SimPort port(gpu, cp);                             // sw/driver 的端口抽象(参考模型版)
    cp.set_timeout_cycles(o.max_cycles > UINT32_MAX ? UINT32_MAX : uint32_t(o.max_cycles));
    gpu.model.div_cost = o.div_cost;
    gpu.strict_mem = o.strict_mem;

    // 内核自己的画布约束(如 anim 要方形 2 的幂)由用例表给, 这里不认内核名
    {
        SimLog vlog;
        uint32_t vw = uint32_t(o.fb_w > 0 ? o.fb_w : 0), vh = uint32_t(o.fb_h > 0 ? o.fb_h : 0);
        gpu::verify::canvas(o.kernel.c_str(), &vw, &vh, vlog);
        o.fb_w = int(vw ? vw : 1);
        o.fb_h = int(vh ? vh : 1);
    }
    const Profile prof = profile_for(o.kernel, o.warps, o.fb_w, o.fb_h);
    std::map<uint32_t, uint32_t> P = prof.params;

    print_banner(o, gpu, cp, img, o.img);
    cp.set_launch_hook([&] { print_launch_summary(gpu); });

    // 内核用例上下文: 输入初始化 / 每帧参数 / 结果校验都走 sw/verify 的注册表
    SimMem vmem(gpu);
    SimLog vlog;
    gpu::verify::Ctx vctx{vmem, vlog};
    vctx.fb_base       = gpu.fb_base;
    vctx.fb_base_given = true;                 // 显示口径由 --fb/--fb-out 决定, 不让用例覆盖
    vctx.fb_w          = uint32_t(o.fb_w);
    vctx.fb_h          = uint32_t(o.fb_h);
    vctx.lanes         = uint32_t(prof.warps) * WARP_SIZE;
    vctx.params        = P;
    gpu::verify::view(o.kernel.c_str(), vctx);  // 只补 w/h 的默认值
    if (o.do_init) gpu::verify::init(o.kernel.c_str(), vctx);
    vctx.frame = 0;                             // 模拟器一次跑一帧(逐帧 demo 见 sw/demo)
    gpu::verify::frame_params(o.kernel.c_str(), vctx);
    // --param 显式给的最后覆盖(用例表只补"内核自己会变"的项, 不抢用户的显式设置)
    for (const auto& kv : o.params) vctx.params[kv.first] = kv.second;
    P = vctx.params;                            // 命令流与校验看到同一份参数

    const uint32_t img_flags = hdr.flags;              // 镜像头里的 flags(CP 会与 LAUNCH 逐位比对)
    std::string err;
    bool cp_script_mode = false;

    for (const auto& kv : o.write_words) gpu.mem.st_global(kv.first, kv.second);   // host 预置内存
    for (const auto& e : o.extra_imgs) {
        // 多镜像测试:这些是要被 CP/内核当数据读的原始文件,不套镜像头校验
        const uint32_t n = drv::upload_file(port, e.second, e.first);
        if (n == 0) {
            std::fprintf(stderr, "Can't load %s @0x%08x\n", e.first.c_str(), e.second);
            return 1;
        }
        LogI("已把 %s 写入全局内存 0x%08x(用于多镜像测试)", e.first.c_str(), e.second);
    }

    if (!o.direct) {
        // ① 驱动把镜像落到全局内存的镜像区(CMDS §7.2)
        if (drv::upload_bytes(port, KERNEL_IMG_BASE, img) != img.size()) {
            std::fprintf(stderr, "镜像写入全局内存失败(0x%08x)\n", KERNEL_IMG_BASE);
            return 1;
        }
        if (!o.cp_script.empty()) {                 // 脚本自己定义命令流(替掉内置的三条)
            LogI("使用命令脚本 %s 定义命令流(§2.4 的边界用例靠它覆盖)", o.cp_script.c_str());
            if (!run_cp_script(cp, gpu, o.cp_script, &err)) return 1;
            cp_script_mode = true;
        }
        if (!cp_script_mode && o.cp_fill > 0) {
            // 先用 NOP 把队列尾部推到接近末尾并让 CP 处理掉(head 跟着前进), 这样后面的真命令
            // 就会撞上"尾部放不下"的情况, 从而走 §2.1 的 NOP 填充 + 回绕路径。
            for (int i = 0; i < o.cp_fill; ++i)
                if (!cp.submit_nop(8, &err)) { std::fprintf(stderr, "NOP 填充失败: %s\n", err.c_str()); return 1; }
            LogI("已塞入 %d 条 8 字 NOP(共 %d 字节)并让 CP 处理完; 接下来的命令应当触发队列回绕填充",
                 o.cp_fill, o.cp_fill * 32);
            cp.doorbell();
            if (cp.in_error()) { std::fprintf(stderr, "填充阶段 CP 出错\n"); return 1; }
        }
        // ② 命令流: LOAD_KERNEL → PARAMS → LAUNCH(脚本模式由脚本负责)
        if (cp_script_mode) { print_cmd_stream(gpu, cp); }
        else {
        if (!cp.submit_load_kernel(KERNEL_IMG_BASE, uint32_t(img.size()), 0x3, &err)) {
            std::fprintf(stderr, "提交 LOAD_KERNEL 失败: %s\n", err.c_str());
            return 1;
        }
        uint32_t maxoff = 0;
        for (const auto& kv : P) maxoff = std::max(maxoff, kv.first);
        std::vector<uint32_t> pwords(maxoff / 4 + 1, 0);
        for (const auto& kv : P) pwords[kv.first / 4] = kv.second;
        if (!pwords.empty() && !cp.submit_params(0, pwords, &err)) {
            std::fprintf(stderr, "提交 PARAMS 失败: %s\n", err.c_str());
            return 1;
        }
        const uint16_t launch_sig = o.cp_demo ? 3 : SEM_NONE;   // demo: 让 LAUNCH 完成时给 SEM[3] 打信号
        if (!cp.submit_launch(hdr.entry_off, uint32_t(prof.warps), img_flags, launch_sig, SEM_NONE, &err)) {
            std::fprintf(stderr, "提交 LAUNCH 失败: %s\n", err.c_str());
            return 1;
        }
        if (o.cp_demo) {
            // 命令流尾部的 CP 自检: 依赖链(LAUNCH 完成 → WAIT 满足)+ 寄存器读写 + 栅栏 + 中断
            const uint32_t sem = cp.sem_base();
            bool ok = cp.submit_signal(sem + 7 * 4, 0x1234u, &err) &&
                      cp.submit_wait(sem + 3 * 4, 1, &err) &&
                      // dst 放到 DDR: 别落在帧缓冲里(帧缓冲大小是可配的, 写进去会污染画面)
                      cp.submit_read_reg(MMIO_SM_KERNEL_MASK, DDR_BASE, &err) &&
                      cp.submit_fence(&err) &&
                      cp.submit_nop(4, &err) &&
                      cp.submit_irq(3, &err);
            if (!ok) { std::fprintf(stderr, "提交 CP 自检命令失败: %s\n", err.c_str()); return 1; }
        }
        print_cmd_stream(gpu, cp);
        }
    } else {
        LogI("--direct: 绕过命令流, 直接 load_img + LOAD 参数 + LAUNCH(对照用)");
        if (gpu.mem.load_img(o.img.c_str(), 0x3, &err) < 0) {
            std::fprintf(stderr, "load_img 失败: %s\n", err.c_str());
            return 1;
        }
        for (const auto& kv : P) gpu.mem.st_const(kv.first, kv.second);   // 驱动直接写常量区(CMDS §6.10 允许)
        std::string why;
        uint32_t code = 0;
        if (!gpu.launch(gpu.mem.img[0].entry, uint32_t(prof.warps), img_flags, &why, &code)) {
            std::fprintf(stderr, "LAUNCH 失败: %s\n", why.c_str());
            return 1;
        }
        print_launch_summary(gpu);
    }

    std::printf(" 开始执行%s\n", o.debug ? "(调试模式)" : "");
    if (!o.debug) {
        if (!o.direct) cp.doorbell();          // 处理命令流; LAUNCH 会阻塞到 kernel 完成
        else           gpu.run(o.max_cycles);
    } else {
        if (!o.direct) {
            const int n = cp.process(false, &err);
            LogI("调试模式: 已处理 %d 条命令, 内核已分发, 交给你单步", n);
            print_launch_summary(gpu);
        }
        Debugger dbg(gpu, cp);
        dbg.run();
    }

    print_report(gpu, cp);

    int rc = 0;
    if (cp.in_error() || cp.error() != CpErr::NO_ERROR) rc = 1;
    for (int t = 0; t < NUM_SM; ++t)
        if (gpu.sm[t].error != SmErr::NONE) rc = 2;

    if (o.do_check) {
        if (gpu.finished() && !gpu.active()) {
            if (!gpu::verify::has_verifier(o.kernel.c_str()))
                LogW("内核 '%s' 没有内置参考模型: 只跑了内核, **结果未被校验**(可用 --param 传参数, "
                     "再用调试器 x 命令或 --fb-out 看内存)", o.kernel.c_str());
            vctx.params = P;
            if (gpu::verify::verify(o.kernel.c_str(), vctx)) rc = 3;
        } else {
            LogW("内核没有跑完(结束原因: %s), 跳过结果校验", gpu.stop().name());
        }
    }

    if (o.dump_regs)
        for (int i = 0; i < MAX_WARPS; ++i)
            if (gpu.warps[i].alive || gpu.stats.retired[i]) std::printf("%s", gpu.dump_regs(i).c_str());

    for (const std::string& spec : o.dump_specs) {    // 可多次 --dump(如帧缓冲 + 深度缓冲)
        const int d = dump_region(gpu, spec);
        if (d) rc = d;
    }

    if (o.view) {
#if defined(SIMU_HAVE_SDL)
        SDLViewer viewer;
        if (viewer.init(o.fb_w, o.fb_h)) {
            std::vector<uint32_t> px(size_t(o.fb_w) * size_t(o.fb_h));
            for (int i = 0; i < o.fb_w * o.fb_h; ++i) px[size_t(i)] = gpu.mem.ld_global(gpu.fb_base + uint32_t(i) * 4);
            viewer.update(px);
            viewer.render();
            LogI("帧缓冲窗口已打开(%dx%d, 基址 0x%08x); 按 ESC 或关窗退出", o.fb_w, o.fb_h, gpu.fb_base);
            viewer.run_until_close();
            viewer.shutdown();
        } else {
            LogE("--view 失败: %s(无显示环境时请用 --fb-out 导出 PPM)", viewer.error() ? viewer.error() : "未知");
        }
#else
        LogE("--view 需要 SDL2: 编译时未找到 sdl2(pkg-config --exists sdl2), 请改用 --fb-out 导出 PPM");
#endif
    }

    if (!o.fb_out.empty()) {
        if (write_ppm(o.fb_out, gpu, o.fb_w, o.fb_h))
            LogI("帧缓冲已导出: %s (%dx%d, 基址 0x%08x, ARGB8888 → RGB)",
                 o.fb_out.c_str(), o.fb_w, o.fb_h, gpu.fb_base);
        else
            LogE("写 PPM 失败: %s", o.fb_out.c_str());
    }

    LogI("=== 模拟结束: 退出码 %d (%s) ===", rc,
         rc == 0 ? "正常" : rc == 1 ? "命令/CP 错误" : rc == 2 ? "SM 架构错误" : "结果校验不符");
    logger().flush();
    return rc;
}
