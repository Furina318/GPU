// ============================================================================
//  tb_main.cpp —— sim/run-sim 的 Verilator 测试台
//
//  它扮演"host 驱动"的角色(与 C++ 参考模型的 sim/simulator 同一种用法):
//    1. 把镜像放进 DDR(KERNEL_IMG_BASE), 命令环里的命令也由 host 铺好;
//    2. 通过 AXI4-Lite 写 CP 的 MMIO(CMD_TAIL → DOORBELL), 轮询 CP_STATUS;
//    3. 程序跑完后从 DDR 读回帧缓冲并做基本校验。
// ============================================================================

#include "Vgpu_system.h"
#include "verilated.h"
#include "perf_monitor.h"
#include "rtl_tinygpt.hpp"
#include "ai/sm_forward.hpp"

#include "driver/cmd_builder.h"   
#include "driver/cp_port.h"        
#include "driver/doorbell.h"       
#include "driver/mem_loader.h"     
#include "kernels/kernel_specs.h"  
#include "verify/cases_builtin.h"  
#include "driver/ring.h"           
#include "api/gpu_api.h"           
#include "frontend/cli.h"
#include "frontend/image_path.h"
#include "demo/gfx2d_scene.h"
#include "frontend/manifest.h"
#include "frontend/runner.h"

#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <sys/stat.h>
#include <string>
#include <map>
#include <memory>
#include <thread>
#include <vector>

#if defined(RUNSIM_HAVE_SDL)
#include <SDL.h>

// 一次大的 LAUNCH 可能持续很久，等待硬件和读回像素期间也要响应窗口事件。
struct WindowClosed {};
static bool poll_window()
{
    SDL_Event e;
    while (SDL_PollEvent(&e)) {
        if (e.type == SDL_QUIT || (e.type == SDL_KEYDOWN && e.key.keysym.sym == SDLK_ESCAPE))
            return false;
    }
    return true;
}
#endif

#if defined(RUNSIM_FST)
#include <verilated_fst_c.h>
#endif
#if defined(RUNSIM_VCD)
#include <verilated_vcd_c.h>
#endif

#include "generated/gpu_config.h"

namespace kernels = gpu::kernels;
namespace verify  = gpu::verify;

static Vgpu_system* top;
static std::unique_ptr<perf::Monitor> monitor;
static uint64_t cyc = 0;
static bool trace_on = false;          // --trace: 打印 CP 状态变化
// 波形: --fst/--vcd 打开后在 tick() 里逐拍 dump(需要建模型时带 --trace-fst/--trace)
#if defined(RUNSIM_FST)
static VerilatedFstC* tfp_fst = nullptr;
#endif
#if defined(RUNSIM_VCD)
static VerilatedVcdC* tfp_vcd = nullptr;
#endif
static uint64_t sim_ps = 0;            // 波形时间轴, 单位 ps(模型 timescale 是 1ps; 半周期 5ns = 5000ps)

static unsigned last_busy = 0;   // trace 用:上一次打印时的总线计数
static constexpr uint32_t LANES_PER_WARP = gpu::cfg::WARP_SIZE;

// ---------------------------------------------------------------------------
//  时钟 / 复位
// ---------------------------------------------------------------------------
static void tick(int n = 1)
{
    for (int i = 0; i < n; i++) {
        top->clk = 0;
        top->eval();
        if (monitor) monitor->sample(*top);
        sim_ps += 5000;
#if defined(RUNSIM_FST)
        if (tfp_fst) tfp_fst->dump(sim_ps);
#endif
#if defined(RUNSIM_VCD)
        if (tfp_vcd) tfp_vcd->dump(sim_ps);
#endif
        top->clk = 1;
        top->eval();
        ++cyc;  // one rising edge per tick, two waveform samples
#if defined(RUNSIM_HAVE_SDL)
        if ((cyc & 1023) == 0 && SDL_WasInit(SDL_INIT_VIDEO) && !poll_window())
            throw WindowClosed{};
#endif
        sim_ps += 5000;
#if defined(RUNSIM_FST)
        if (tfp_fst) tfp_fst->dump(sim_ps);
#endif
#if defined(RUNSIM_VCD)
        if (tfp_vcd) tfp_vcd->dump(sim_ps);
#endif
        if (trace_on) {
            const unsigned bus = unsigned(top->ctr_lines) ^ unsigned(top->ctr_ar);
            if (bus != last_busy) {
                std::fprintf(stderr, "[s%llu] done=%u%u ctl=%04x lines=%u ar=%u aw=%u\n",
                             (unsigned long long)cyc, unsigned(top->sm1_done),
                             unsigned(top->sm0_done), unsigned(top->dbg_mem_ctl),
                             unsigned(top->ctr_lines), unsigned(top->ctr_ar),
                             unsigned(top->ctr_aw));
                last_busy = bus;
            }
        }
    }
}

static void reset()
{
    top->rst = 1;
    top->ram_we = 0;
    top->ram_addr = 0;
    top->ram_wdata = 0;
    top->h_awvalid = 0;
    top->h_wvalid = 0;
    top->h_bready = 1;
    top->h_arvalid = 0;
    top->h_rready = 1;
    tick(5);
    top->rst = 0;
    tick(2);
}

// ---------------------------------------------------------------------------
//  host 旁路:直接读写 DDR(镜像 / 常量 / 帧缓冲)
// ---------------------------------------------------------------------------
static void ram_write(uint32_t addr, uint32_t data)
{
    top->ram_we = 1;
    top->ram_addr = addr;
    top->ram_wdata = data;
    tick(1);
    top->ram_we = 0;  // 旁路端口每个上升沿可写一个字，连续写无需插入空拍。
}

static uint32_t ram_read(uint32_t addr)
{
    top->ram_addr = addr;
    top->eval();
    return top->ram_rdata;
}

// ---------------------------------------------------------------------------
//  AXI4-Lite 主机:读写 CP 的 MMIO
// ---------------------------------------------------------------------------
static bool axil_write(uint32_t addr, uint32_t data)
{
    top->h_awvalid = 1;
    top->h_awaddr = addr;
    top->h_wvalid = 1;
    top->h_wdata = data;
    top->h_wstrb = 0xF;
    int guard = 1000;
    while (guard-- > 0) {
        tick(1);
        if (top->h_bvalid) {
            top->h_awvalid = 0;
            top->h_wvalid = 0;
            return true;
        }
    }
    std::fprintf(stderr, "AXI-Lite 写超时: addr=0x%08x\n", addr);
    return false;
}

static bool axil_read(uint32_t addr, uint32_t* out)
{
    top->h_arvalid = 1;
    top->h_araddr = addr;
    int guard = 1000;
    while (guard-- > 0) {
        tick(1);
        if (top->h_rvalid) {
            *out = top->h_rdata;
            top->h_arvalid = 0;
            tick(1);
            return true;
        }
    }
    std::fprintf(stderr, "AXI-Lite 读超时: addr=0x%08x\n", addr);
    return false;
}

// ---------------------------------------------------------------------------
//  把 CP 平台包装成 sw/driver::CpPort(驱动层只认这四个原语 + tick)
// ---------------------------------------------------------------------------
struct RtlPort final : gpu::driver::CpPort {
    void poke(uint32_t addr, uint32_t word) override { ram_write(addr, word); }
    uint32_t peek(uint32_t addr) override { return ram_read(addr); }
    void mmio_write(uint32_t off, uint32_t word) override {
        if (monitor && off == gpu::driver::kRegDoorbell && (word & 1)) ++monitor->doorbells;
        axil_write(off, word);
    }
    uint32_t mmio_read(uint32_t off) override {
        if (monitor && off == gpu::driver::kRegStatus) ++monitor->polls;
        uint32_t v = 0;
        axil_read(off, &v);
        return v;
    }
    void tick(uint32_t cycles) override { ::tick(int(cycles)); }   // :: 避免递归到成员
};

static RtlPort g_port;

// ---------------------------------------------------------------------------
//  命令环
// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
//  等待 CP 空闲(轮询 CP_STATUS @ 0x00: bit0 IDLE, bit1 BUSY, bit2 ERROR)
// ---------------------------------------------------------------------------
static int wait_idle(uint64_t max_cycles)
{
    uint64_t t0 = cyc;
    while (cyc - t0 < max_cycles) {
        uint32_t st = 0;
        if (!axil_read(gpu::cfg::MMIO_CP_STATUS, &st)) return -1;
        if (st & gpu::driver::kStatusError) return 1;                        // ERROR
        if (st & gpu::driver::kStatusIdle) return 0;                        // IDLE
        tick(4);
    }
    return -2;
}

// 敲门并等 CP 回到 IDLE: 动作本身是 sw/driver/doorbell.h 的 ring.sync+kick+轮询,
// 这里保留"失败时打一屏诊断"的部分(TB 特有)。
static int flush_and_wait(gpu::api::Gpu& gpu, uint64_t max_cycles, const char* what)
{
    const int r = gpu.flush_and_wait(max_cycles);
    if (r == 0) return 0;

    uint32_t e = 0, sm0 = 0, sm1 = 0, fpc = 0, hd = 0, tl = 0, st = 0;
    axil_read(gpu::cfg::MMIO_CP_ERROR, &e);
    axil_read(gpu::cfg::MMIO_SM0_ERROR, &sm0);
    axil_read(gpu::cfg::MMIO_SM1_ERROR, &sm1);
    // Select the faulting SM. If both stopped, report both PCs.
    axil_read(sm1 && !sm0 ? gpu::cfg::MMIO_SM1_FAULT_PC : gpu::cfg::MMIO_SM0_FAULT_PC, &fpc);
    axil_read(gpu::cfg::MMIO_CMD_HEAD, &hd);
    axil_read(gpu::cfg::MMIO_CMD_TAIL, &tl);
    axil_read(gpu::cfg::MMIO_CP_STATUS, &st);
    std::fprintf(stderr, "%s 失败: r=%d CP_ERROR=%u SM0=%u SM1=%u FAULT_PC=0x%x\n",
                 what, r, e, sm0, sm1, fpc);
    if (sm0 && sm1) {
        uint32_t pc1 = 0;
        axil_read(gpu::cfg::MMIO_SM1_FAULT_PC, &pc1);
        std::fprintf(stderr, "  SM0_FAULT_PC=0x%x SM1_FAULT_PC=0x%x\n", fpc, pc1);
    }
    if (e == gpu::cfg::CPERR_LAUNCH_REJECT)
        std::fprintf(stderr,
            "  LAUNCH_REJECT。带屏障、跨 warp 共享数据或要求单 SM 的内核最多启动 %d 个 warp。\n", gpu::cfg::WARPS_PER_SM);
    else if (e == gpu::cfg::CPERR_TIMEOUT)
        std::fprintf(stderr, "  TIMEOUT。请检查依赖、屏障和超时设置。\n");
    std::fprintf(stderr, "  CP_STATUS=0x%x CMD_HEAD=0x%x CMD_TAIL=0x%x\n", st, hd, tl);
    std::fprintf(stderr, "  done 信号: sm0_done=%u sm1_done=%u  mem_ctl=%04x\n",
                 unsigned(top->sm0_done), unsigned(top->sm1_done),
                 unsigned(top->dbg_mem_ctl));
    std::fprintf(stderr, "  SM0_ERROR=0x%x SM1_ERROR=0x%x ctr(lines=%u ar=%u aw=%u)\n",
                 unsigned(top->sm0_error), unsigned(top->sm1_error),
                 unsigned(top->ctr_lines), unsigned(top->ctr_ar), unsigned(top->ctr_aw));
    std::fprintf(stderr, "  FB: %08x %08x %08x %08x / RAM0: %08x %08x\n",
                 ram_read(gpu::cfg::FB_BASE), ram_read(gpu::cfg::FB_BASE + 0x4u),
                 ram_read(gpu::cfg::FB_BASE + 0x8u), ram_read(gpu::cfg::FB_BASE + 0xcu),
                 ram_read(0x0000'0000), ram_read(0x0000'0004));
    if (e == 0 && r != 0)
        std::fprintf(stderr, "  (等待预算耗尽, 等效 CP TIMEOUT: 内核没在 --max-cycles 内跑完)\n");
    std::fprintf(stderr, "  CONST: %08x %08x %08x %08x\n",
                 ram_read(gpu::cfg::CONST_BASE), ram_read(gpu::cfg::CONST_BASE + 0x4u),
                 ram_read(gpu::cfg::CONST_BASE + 0x8u), ram_read(gpu::cfg::CONST_BASE + 0xcu));
    for (uint32_t o = 0; o < 0x100; o += 16) {
        std::fprintf(stderr, "  Q[0x%03x] %08x %08x %08x %08x\n", o,
                     ram_read(gpu::cfg::CMD_QUEUE_BASE + o + 0), ram_read(gpu::cfg::CMD_QUEUE_BASE + o + 4),
                     ram_read(gpu::cfg::CMD_QUEUE_BASE + o + 8), ram_read(gpu::cfg::CMD_QUEUE_BASE + o + 12));
    }
    return (e == gpu::cfg::CPERR_SM_FAULT || e == gpu::cfg::CPERR_ENGINE_FAULT) ? 2 : 1;  // SM_FAULT / ENGINE_FAULT
}

static std::vector<uint32_t> parse_list(const char* s)
{
    std::vector<uint32_t> out;
    std::string t(s);
    size_t pos = 0;
    while (pos < t.size()) {
        size_t comma = t.find(',', pos);
        if (comma == std::string::npos) comma = t.size();
        std::string item = t.substr(pos, comma - pos);
        if (!item.empty()) out.push_back(uint32_t(std::strtoul(item.c_str(), nullptr, 0)));
        pos = comma + 1;
    }
    return out;
}

//  sw/verify 的两个适配器: 内核用例层只认"读内存/写内存"和"打日志"
//  这里的 ram_read/ram_write 是 AXI RAM 模型的直写口(不经过 CP)
struct RtlMem final : gpu::verify::Mem {
    // 验证刚读回的整帧时复用这些像素，避免对同一地址再次执行 top->eval()。
    const std::vector<uint32_t>* frame = nullptr;
    uint32_t base = 0;
    uint32_t read(uint32_t addr) override {
        if (frame && addr >= base && !((addr - base) & 3) && (addr - base) / 4 < frame->size())
            return (*frame)[(addr - base) / 4];
        return ram_read(addr);
    }
    void write(uint32_t addr, uint32_t v) override { ram_write(addr, v); }
};

struct RtlLog final : gpu::verify::LogSink {
    void info(const std::string& msg) override { std::printf("%s\n", msg.c_str()); }
    void error(const std::string& msg) override { std::fprintf(stderr, "%s\n", msg.c_str()); }
};

// ---------------------------------------------------------------------------
//  SDL2 窗口(可选): 把帧缓冲直接贴到纹理上, 每帧 present 一次
// ---------------------------------------------------------------------------
#if defined(RUNSIM_HAVE_SDL)
class Viewer {
public:
    bool init(int w, int h, int scale, bool vsync)
    {
        w_ = w; h_ = h;
        if (SDL_Init(SDL_INIT_VIDEO) != 0) {
            std::fprintf(stderr, "SDL_Init 失败: %s\n", SDL_GetError());
            return false;
        }
        // 画面很扁(比如 clear 的 64x1)时按比例放大, 免得窗口只有几个像素高
        int sx = scale > 0 ? scale : 1;
        if (h * sx < 64) sx = (64 + h - 1) / h;      // 太扁: 至少 64 像素高
        if (w * sx > 1024) sx = (1024 / w) > 0 ? 1024 / w : 1;   // 太宽: 不超过 1024
        win_ = SDL_CreateWindow("SimpleGPU", SDL_WINDOWPOS_CENTERED,
                                SDL_WINDOWPOS_CENTERED, w * sx, h * sx, SDL_WINDOW_SHOWN);
        if (!win_) { std::fprintf(stderr, "SDL_CreateWindow 失败: %s\n", SDL_GetError()); return false; }
        rnd_ = SDL_CreateRenderer(win_, -1,
                                  SDL_RENDERER_ACCELERATED | (vsync ? SDL_RENDERER_PRESENTVSYNC : 0));
        if (!rnd_) rnd_ = SDL_CreateRenderer(win_, -1, SDL_RENDERER_SOFTWARE);
        if (!rnd_) { std::fprintf(stderr, "SDL_CreateRenderer 失败: %s\n", SDL_GetError()); return false; }
        tex_ = SDL_CreateTexture(rnd_, SDL_PIXELFORMAT_ARGB8888, SDL_TEXTUREACCESS_STREAMING, w, h);
        if (!tex_) { std::fprintf(stderr, "SDL_CreateTexture 失败: %s\n", SDL_GetError()); return false; }
        SDL_RendererInfo ri{};
        const char* rname = (SDL_GetRendererInfo(rnd_, &ri) == 0) ? ri.name : "?";
        std::printf("SDL: video=%s renderer=%s 窗口 %dx%d(画面 %dx%d, 放大 %dx)\n",
                    SDL_GetCurrentVideoDriver(), rname, w * sx, h * sx, w, h, sx);
        std::fflush(stdout);
        return true;
    }

    void present(const std::vector<uint32_t>& px)
    {
        // 纹理尺寸在 init 时定死; 万一调用方给的缓冲比它小, 宁可跳过也不要越界读
        if (!tex_ || px.size() < size_t(w_) * size_t(h_)) return;
        if (SDL_UpdateTexture(tex_, nullptr, px.data(), w_ * int(sizeof(uint32_t))) != 0) return;
        redraw();
    }

    // 静态图只上传一次纹理，后续窗口重绘不再提交 GPU 命令。
    void hold()
    {
        SDL_Event event;
        while (SDL_WaitEvent(&event)) {
            if (event.type == SDL_QUIT || (event.type == SDL_KEYDOWN && event.key.keysym.sym == SDLK_ESCAPE)) break;
            if (event.type == SDL_WINDOWEVENT && event.window.event == SDL_WINDOWEVENT_EXPOSED) redraw();
        }
    }

    ~Viewer()
    {
        if (tex_) SDL_DestroyTexture(tex_);
        if (rnd_) SDL_DestroyRenderer(rnd_);
        if (win_) SDL_DestroyWindow(win_);
        if (win_ || rnd_) SDL_Quit();
    }

private:
    void redraw()
    {
        SDL_RenderClear(rnd_);
        SDL_RenderCopy(rnd_, tex_, nullptr, nullptr);
        SDL_RenderPresent(rnd_);
    }

    SDL_Window*   win_ = nullptr;
    SDL_Renderer* rnd_ = nullptr;
    SDL_Texture*  tex_ = nullptr;
    int w_ = 0, h_ = 0;
};
#endif  // RUNSIM_HAVE_SDL

// ---------------------------------------------------------------------------
//  把命令环里新写好的命令交给 CP(CMD_TAIL → DOORBELL)并等它跑完
//  返回 0 = 成功; 3 = CP/SM 出错或超时(打印诊断)
// ---------------------------------------------------------------------------
static int flush_and_wait(gpu::api::Gpu& gpu, uint64_t max_cycles, const char* what);

// ---------------------------------------------------------------------------
//  显示后端的两个补充: 终端 ANSI 真彩色 / PPM 文件(与参考模型的 --ascii/--ppm-dir 对应)
// ---------------------------------------------------------------------------
static void print_ascii(const std::vector<uint32_t>& px, uint32_t w, uint32_t h,
                        uint32_t cols, uint32_t rows)
{
    // 终端字符约为 1:2 的方块, 所以默认按"两列像素一个字符"取; 给了 cols/rows 就按
    // 最邻近降采样(大画面也能塞进终端)。
    if (cols == 0) cols = (w + 1) / 2;
    if (rows == 0) rows = h;
    for (uint32_t ry = 0; ry < rows; ++ry) {
        std::string line;
        const uint32_t sy = uint32_t(uint64_t(ry) * h / rows);
        for (uint32_t rx = 0; rx < cols; ++rx) {
            const uint32_t sx = uint32_t(uint64_t(rx) * w / cols);
            const uint32_t c = px[size_t(sy) * w + sx];
            char buf[40];
            std::snprintf(buf, sizeof(buf), "\x1b[48;2;%u;%u;%um ",
                          (c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF);
            line += buf;
        }
        line += "\x1b[0m\n";
        std::fputs(line.c_str(), stdout);
    }
    std::fflush(stdout);
}

static void ensure_dir(const std::string& dir)
{
    if (dir.empty()) return;
    std::string cur;
    for (size_t i = 0; i <= dir.size(); ++i) {
        if (i == dir.size() || dir[i] == '/') {
            if (!cur.empty() && cur != "." && cur != "..") ::mkdir(cur.c_str(), 0777);
            if (i < dir.size()) cur.push_back('/');
        } else {
            cur.push_back(dir[i]);
        }
    }
}

static void write_ppm(const std::string& dir, uint32_t idx,
                      const std::vector<uint32_t>& px, uint32_t w, uint32_t h)
{
    ensure_dir(dir);
    char name[512];
    std::snprintf(name, sizeof(name), "%s/frame_%04u.ppm", dir.c_str(), idx);
    FILE* g = std::fopen(name, "wb");
    if (!g) { std::fprintf(stderr, "写不了 %s\n", name); return; }
    std::fprintf(g, "P6\n%u %u\n255\n", w, h);
    for (uint32_t i = 0; i < w * h; ++i) {
        const unsigned char rgb[3] = { (unsigned char)((px[i] >> 16) & 0xFF),
                                       (unsigned char)((px[i] >> 8) & 0xFF),
                                       (unsigned char)(px[i] & 0xFF) };
        std::fwrite(rgb, 1, 3, g);
    }
    std::fclose(g);
}

static void usage(const char* prog)
{
    fe::print_help(stdout, prog, fe::kRtl, " [IMAGE|NAME] [--manifest FILE] [--scene gfx2d]");
}

// 清单模式(rtl 侧): 控制流在 sw/frontend/runner.h, 这里只把原语接到 RTL 端口上
struct RtlManifestBackend final : fe::Backend {
    RtlPort&        port;
    gpu::api::Gpu&  gpu;
    uint64_t budget;
    RtlManifestBackend(RtlPort& p, gpu::api::Gpu& g, uint64_t max_cycles)
        : port(p), gpu(g), budget(max_cycles) {}

    // 环里至少要留一行，避免 tail 绕回 head 时把满环当作空环。
    bool reserve_lines(size_t lines, std::string* err)
    {
        if (gpu.tail() - gpu.base() + lines * gpu::cmd::QUEUE_PAD < gpu::cmd::QUEUE_SIZE)
            return true;
        if (!run(budget, err)) return false;
        gpu.rewind();
        return true;
    }
    const char* name() const override { return "rtl"; }
    void begin() override {
        gpu.rewind();
        // 清单中的 SG 分块乘法和 GEMM 命令都可能超过 CP 复位时的等待上限。
        port.mmio_write(gpu::cfg::MMIO_TIMEOUT_CYCLES, budget > UINT32_MAX ? UINT32_MAX : uint32_t(budget));
    }
    void poke(uint32_t a, uint32_t w) override { port.poke(a, w); }
    uint32_t peek(uint32_t a) override { return port.peek(a); }
    void set_view(const fe::View& v) override {
        if (v.has) port.mmio_write(gpu::driver::kRegFbBase, v.fb_base);
    }
    bool submit_gemm(const gpu::cmd::Cmd& cmd, std::string* err) override {
        if (!reserve_lines(1, err)) return false;
        if (!gpu.push(cmd)) { *err = gpu.error(); return false; }
        return true;
    }
    bool submit_2d(uint8_t op, const std::vector<uint32_t>& args, uint8_t flags, std::string* err) override {
        if (!reserve_lines(1, err)) return false;
        if (!gpu.push(gpu::cmd::two_d(op, args, gpu::cmd::SEM_NONE, gpu::cmd::SEM_NONE, flags))) { *err = gpu.error(); return false; }
        return true;
    }
    bool kernel_image(const fe::KernelCall& k, const std::string& path, std::string* err) override
    {
        // LOAD_KERNEL 和 LAUNCH 各一行。PARAMS 最长 4 字头 + 256 字数据。
        constexpr size_t params_lines = ((4 + gpu::cfg::PARAMS_MAX_WORDS) * 4 + gpu::cmd::QUEUE_PAD - 1) / gpu::cmd::QUEUE_PAD;
        if (!reserve_lines(2 + params_lines, err)) return false;
        if (!gpu.enqueue_kernel(path)) {
            *err = gpu.error().empty() ? std::string("LOAD_KERNEL 失败") : gpu.error();
            return false;
        }
        uint32_t maxoff = 0;
        for (const auto& kv : k.params) maxoff = std::max(maxoff, kv.first);
        std::vector<uint32_t> pwords(size_t(maxoff / 4 + 1), 0);
        for (const auto& kv : k.params) pwords[kv.first / 4] = kv.second;
        const uint32_t flags = k.has_flags ? k.flags : gpu.image().flags;
        if (!gpu.launch(pwords, gpu::cmd::SEM_NONE, gpu::cmd::SEM_NONE, int(k.warps), flags, 0,
                        k.async ? gpu::cmd::kFlagAsyncLaunch : 0)) {
            *err = gpu.error();
            return false;
        }
        return true;
    }
    bool run(uint64_t max_cycles, std::string* err) override {
        const int rc = ::flush_and_wait(gpu, max_cycles, "清单");
        if (rc) {
            *err = "flush_and_wait rc=" + std::to_string(rc);
            if (!gpu.error().empty()) *err += ": " + gpu.error();
            return false;
        }
        return true;
    }
    uint64_t cycles() const override { return cyc; }
};

static int simulate(int argc, char** argv)
{
    // 行缓冲: 万一仿真崩了, 已经打印的进度不会丢(输出到管道时默认是全缓冲)
    std::setvbuf(stdout, nullptr, _IOLBF, 0);

    // ---- 0. 命令行: 契约与 sim/simulator 共用 sw/frontend/cli.h ----
    fe::Parsed p;
    std::string perr;
    if (!fe::parse(argc, argv, fe::kRtl, &p, &perr)) {
        std::fprintf(stderr, "%s\n", perr.c_str());
        usage(argv[0]);
        return 1;
    }
    if (p.has("help")) { usage(argv[0]); return 0; }

    std::string image = "clear";           // 统一默认: clear(不再随前端不同而变)
    std::string scene;                     // 非空 = 场景模式: 逐帧 2D 命令(目前只有 gfx2d)
    std::string kernel, manifest, json_out, dump, fb_out, ppm_dir, fst_path, vcd_path;
    std::vector<std::string> dump_specs;
    bool image_given = false, kernel_given = false;
    bool quiet = false, update_golden = false;
    uint32_t warps = 4, disp_w = 0, disp_h = 0, box = 6, fb_base = gpu::cfg::FB_BASE;
    uint32_t ascii_cols = 0, ascii_rows = 0;
    bool fb_base_given = false, w_given = false, h_given = false;
    int frames = -1, fps = 30, scale = 6;
    bool view = false, ascii = false, verify = true, vsync = false;
    constexpr uint32_t default_cycles = 5'000'000;
    uint64_t max_cycles = default_cycles;
    std::map<uint32_t, uint32_t> params;   // 字节偏移 -> 值

    auto bad = [](const std::string& s) { std::fprintf(stderr, "%s\n", s.c_str()); return 1; };
    if (p.has("no-perf") && (p.has("perf") || p.has("perf-log")))
        return bad("--no-perf 不能和 --perf 或 --perf-log 同时用");
    if (p.has("perf-log") && p.get("perf-log").empty()) return bad("--perf-log 需要非空路径");
    auto num = [](const std::string& s, uint64_t* v) { bool ok = false; *v = fe::parse_u64(s, &ok); return ok; };
    uint64_t v = 0;

    if (!p.positional.empty()) {
        if (p.positional.size() > 1) return bad("多余的参数: " + p.positional[1]);
        image = p.positional[0];
        image_given = true;
    }
    if (p.has("image"))  { image = p.get("image"); image_given = true; }
    if (p.has("kernel")) { kernel = p.get("kernel"); kernel_given = true; }
    manifest      = p.get("manifest");
    scene         = p.get("scene");
    json_out      = p.get("json");
    const bool sm_model = p.has("tinygpt-sm");
    const auto model_dir = p.get(sm_model ? "tinygpt-sm" : "tinygpt");
    if (sm_model && (model_dir.empty() || p.has("tinygpt") || image_given || kernel_given ||
        p.has("manifest") || p.has("scene") || p.has("update-golden")))
        return bad("--tinygpt-sm 需要独立的 SM 推理目录");
    if (p.has("tinygpt") && (model_dir.empty() || image_given || kernel_given ||
        p.has("manifest") || p.has("scene") || p.has("no-check") || p.has("update-golden")))
        return bad("--tinygpt 需要独立模型目录，且始终检查每个 INT32 结果");
    if (!scene.empty()) {
        if (scene != "gfx2d") return bad("未知场景: " + scene + " (目前只有: gfx2d)");
        if (image_given || kernel_given) return bad("--scene 不能和 --image/--kernel 同时用");
    }
    if (!json_out.empty() && manifest.empty() && scene.empty())
        return bad("--json 只在 --manifest/--scene 模式下有定义");
    update_golden = p.has("update-golden");
    quiet         = p.has("quiet");
    if (p.has("warps")) {
        if (!num(p.get("warps"), &v) || v < 1 || v > gpu::cfg::MAX_WARPS) return bad("--warps 需要 1..8");
        warps = uint32_t(v);
    }
    if (p.has("w")) { if (!num(p.get("w"), &v) || !v) return bad("--w 需要正数"); disp_w = uint32_t(v); w_given = true; }
    if (p.has("h")) { if (!num(p.get("h"), &v) || !v) return bad("--h 需要正数"); disp_h = uint32_t(v); h_given = true; }
    if (p.has("fb")) {
        const std::string s = p.get("fb");
        const size_t x = s.find('x');
        uint64_t w = 0, h = 0;
        if (x == std::string::npos || !num(s.substr(0, x), &w) || !num(s.substr(x + 1), &h) || !w || !h)
            return bad("--fb 需要 WxH: " + s);
        disp_w = uint32_t(w); disp_h = uint32_t(h);
        w_given = h_given = true;
    }
    if (p.has("frames")) frames = std::atoi(p.get("frames").c_str());
    if (p.has("fps"))    fps = std::atoi(p.get("fps").c_str());
    if (p.has("scale"))  scale = std::atoi(p.get("scale").c_str());
    if (p.has("box")) { if (!num(p.get("box"), &v)) return bad("--box 需要数字"); box = uint32_t(v); }
    if (p.has("ascii-cols")) { if (!num(p.get("ascii-cols"), &v)) return bad("--ascii-cols 需要数字"); ascii_cols = uint32_t(v); }
    if (p.has("ascii-rows")) { if (!num(p.get("ascii-rows"), &v)) return bad("--ascii-rows 需要数字"); ascii_rows = uint32_t(v); }
    view  = p.has("view");
    ascii = p.has("ascii");
    vsync = p.has("vsync");
    if (p.has("ppm-dir")) ppm_dir = p.get("ppm-dir");
    if (p.has("fst"))     fst_path = p.get("fst");
    if (p.has("vcd"))     vcd_path = p.get("vcd");
    verify = !p.has("no-check");
    if (p.has("max-cycles")) {
        if (!num(p.get("max-cycles"), &v) || !v) return bad("--max-cycles 需要 >=1");
        max_cycles = v;
    }
    if (p.has("fb-base")) {
        if (!num(p.get("fb-base"), &v)) return bad("--fb-base 需要地址");
        fb_base = uint32_t(v);
        fb_base_given = true;
    }
    if (p.has("fb-out")) fb_out = p.get("fb-out");
    dump_specs = p.all("dump");
    {
        std::string perr;
        if (!fe::collect_params(p, &params, &perr)) return bad(perr);
    }

    trace_on = p.has("trace");

    // 镜像与内核两边互相推断(清单模式不需要镜像, 跳过)
    if (manifest.empty() && model_dir.empty()) {
        if (kernel.empty()) kernel = fe::base_name(image);
        if (!image_given && kernel_given && kernel != "none") image = kernel;
        if (fe::base_name(image) != kernel && kernel != "none") {
            std::fprintf(stderr,
                         "注意: 镜像 %s 与内核预设 %s 不是同一个程序; 预设的常量布局/期望值"
                         "是按 %s 写的, 结果大概对不上。\n",
                         image.c_str(), kernel.c_str(), kernel.c_str());
        }
    }

    if (!p.has("warps") && scene.empty()) {
        if (const auto* spec = kernels::find(kernel)) warps = spec->warps;
    }
    const uint32_t lanes = warps * LANES_PER_WARP;

    Verilated::commandArgs(argc, argv);
    top = new Vgpu_system;

#if defined(RUNSIM_FST)
    if (!fst_path.empty()) {
        Verilated::traceEverOn(true);
        tfp_fst = new VerilatedFstC;
        top->trace(tfp_fst, 99);
        tfp_fst->open(fst_path.c_str());   // Verilator 5.x 的 open() 不返回状态
    }
#else
    if (!fst_path.empty()) {
        std::fprintf(stderr, "--fst 需要建模型时带 --trace-fst(改完 Makefile 重新 make)\n");
        return 1;
    }
#endif
#if defined(RUNSIM_VCD)
    if (!vcd_path.empty()) {
        Verilated::traceEverOn(true);
        tfp_vcd = new VerilatedVcdC;
        top->trace(tfp_vcd, 99);
        tfp_vcd->open(vcd_path.c_str());
    }
#else
    if (!vcd_path.empty()) {
        std::fprintf(stderr, "--vcd 需要建模型时带 --trace(改完 Makefile 重新 make)\n");
        return 1;
    }
#endif

    reset();
    const auto start_perf = [&](const char* kind, const std::string& name) {
        if (!p.has("no-perf"))
            monitor = std::make_unique<perf::Monitor>(*top, p.get("perf-log"), kind, name, quiet);
    };

    if (sm_model) {
        const auto name = std::filesystem::path(model_dir).filename().string();
        start_perf("tinygpt-sm", name);
        try {
            uint64_t previous = 0;
            tinygpt::sm::generate(model_dir, g_port, cyc, max_cycles, !p.has("no-check"), [&] {
                if (monitor) monitor->finish(*top, cyc-previous, 0, argc, argv);
                previous = cyc;
                start_perf("tinygpt-sm", name);
            });
            if (previous) monitor.reset(); // Last request already reported before stdin EOF.
            return 0;
        } catch (const std::exception& e) {
            std::fprintf(stderr, "TinyGPT SM: %s\n", e.what());
            return 1;
        }
    }
    if (!model_dir.empty()) {
        start_perf("tinygpt", std::filesystem::path(model_dir).filename().string());
        return rtl_ai::generate(model_dir, g_port, cyc, max_cycles, monitor.get());
    }

    // ---- 清单模式: 与 sim/simulator 跑同一份 .kmeta ----
    if (!manifest.empty()) {
        fe::Manifest mf;
        std::string merr;
        if (!fe::parse_manifest(manifest, &mf, &merr)) {
            std::fprintf(stderr, "%s\n", merr.c_str());
            return 1;
        }
        gpu::api::Gpu gpu(g_port);
        gpu.set_warps(warps);
        RtlManifestBackend be(g_port, gpu, max_cycles);
        fe::RunOptions ro;
        ro.update_golden = update_golden;
        ro.quiet         = quiet;
        fe::RunResult res;
        start_perf("manifest", mf.name);
        const int rc = fe::run_manifest(mf, be, ro, max_cycles, &res);
        if (!res.error.empty()) std::fprintf(stderr, "%s\n", res.error.c_str());
        if (!json_out.empty() && !fe::write_json(json_out, mf, "rtl", res))
            std::fprintf(stderr, "写不了 JSON 报告 %s\n", json_out.c_str());
        if (!fst_path.empty() || !vcd_path.empty())
            std::fprintf(stderr, "提示: 清单模式的波形支持尚未接入(需要的话先跑内核模式)\n");
        for (const std::string& spec : dump_specs) {
            uint64_t addr = 0, len = 0;
            std::string file;
            size_t p1 = spec.find(',');
            size_t p2 = (p1 == std::string::npos) ? std::string::npos : spec.find(',', p1 + 1);
            bool ok = p1 != std::string::npos;
            if (ok) {
                bool b1 = false, b2 = false;
                addr = fe::parse_u64(spec.substr(0, p1), &b1);
                len  = (p2 == std::string::npos) ? fe::parse_u64(spec.substr(p1 + 1), &b2)
                                                 : fe::parse_u64(spec.substr(p1 + 1, p2 - p1 - 1), &b2);
                ok = b1 && b2;
                if (p2 != std::string::npos) file = spec.substr(p2 + 1);
            }
            if (!ok) { std::fprintf(stderr, "--dump 需要 A,L[,FILE]: %s\n", spec.c_str()); return 1; }
            FILE* g = file.empty() ? stdout : std::fopen(file.c_str(), "wb");
            if (!g) { std::fprintf(stderr, "写不了 %s\n", file.c_str()); return 1; }
            for (uint64_t i = 0; i < len; ++i) {
                const uint32_t w = g_port.peek(uint32_t(addr + 4 * i));
                if (file.empty()) std::printf("%08llx: %08x\n", (unsigned long long)(addr + 4 * i), w);
                else std::fwrite(&w, 4, 1, g);
            }
            if (!file.empty()) std::fclose(g);
        }
        return rc;
    }


    // ---- 1. 定位镜像，等输入准备好后只上传一次 ----
    if (scene.empty()) {
        std::vector<std::string> tried;
        const std::string resolved = fe::resolve_image(image, &tried);
        if (resolved.empty()) {
            std::fprintf(stderr, "找不到镜像 %s。试过:\n", image.c_str());
            for (const std::string& t : tried) std::fprintf(stderr, "  %s\n", t.c_str());
            std::fprintf(stderr, "先编内核镜像: cd sim/simulator && make images\n");
            std::fprintf(stderr, "想在 RTL 上跑 2D 应用场景(gfx2d), 用: --scene gfx2d\n");
            return 1;
        }
        image = resolved;
    }

    // ---- 2. 画面尺寸与默认视口 ----
    // 内核自己的画布约束(如 anim 要方形 2 的幂)与"不写帧缓冲时把输出区当画面"的默认,
    // 都来自 sw/verify 的用例表; 显式给 --fb-base/--w/--h 就按用户说的算。
    RtlMem vmem;
    RtlLog vlog;
    gpu::verify::Ctx vctx{vmem, vlog};
    vctx.fb_base       = fb_base;
    vctx.fb_base_given = fb_base_given;
    vctx.fb_w          = disp_w;
    vctx.fb_h          = disp_h;
    vctx.lanes         = lanes;
    if (scene.empty()) {
        uint32_t vw = disp_w, vh = disp_h;
        gpu::verify::canvas(kernel.c_str(), &vw, &vh, vlog);
        if (!w_given) disp_w = vw;
        if (!h_given) disp_h = vh;
        vctx.fb_w = disp_w;
        vctx.fb_h = disp_h;
        if (disp_w == 0) disp_w = lanes;
        if (disp_h == 0) disp_h = 1;
        vctx.fb_w = disp_w;
        vctx.fb_h = disp_h;
        gpu::verify::view(kernel.c_str(), vctx);      // 补 fb_base / w / h 的默认值
        if (!fb_base_given) fb_base = vctx.fb_base;
        if (!w_given) disp_w = vctx.fb_w;
        if (!h_given) disp_h = vctx.fb_h;
    } else {
        if (!w_given) disp_w = 64;                    // gfx2d 的默认画布
        if (!h_given) disp_h = 48;
    }
    vctx.fb_base = fb_base;
    vctx.fb_w = disp_w;
    vctx.fb_h = disp_h;
    const bool static_canvas = scene.empty() && (kernel == "sunset" || kernel == "weave");
    const bool hold_still = view && static_canvas && !p.has("frames");
    if (frames < 0) frames = view && !hold_still ? 0 : 1;
    if (!p.has("max-cycles") && (w_given || h_given))
        max_cycles = fe::canvas_cycles(default_cycles, disp_w, disp_h);
    // 驱动等待和硬件命令等待都要覆盖一帧。只延长主机轮询仍会触发 CPERR_TIMEOUT。
    const uint32_t cp_timeout = max_cycles > UINT32_MAX ? UINT32_MAX : uint32_t(max_cycles);
    g_port.mmio_write(gpu::cfg::MMIO_TIMEOUT_CYCLES, cp_timeout);
    if (p.has("max-cycles") || cp_timeout > default_cycles)
        std::printf("CP 单次等待上限 %u 周期%s\n", cp_timeout,
                    p.has("max-cycles") ? "" : "（根据画布自动调整）");

    // ---- 3. 常量区参数 + 输入缓冲: 表在 sw/kernels + sw/verify, 这里只做查表 ----
    if (scene.empty()) {
        if (const kernels::Spec* spec = kernels::find(kernel)) {
            kernels::Env env;
            env.fb_w  = disp_w;
            env.fb_h  = disp_h;
            env.warps = warps;
            kernels::fill(*spec, env, vctx.params);
        }
        gpu::verify::init(kernel.c_str(), vctx);
        if (kernel == "anim" && p.has("box")) vctx.params[24] = box;
    }
    // 显式覆盖: --param 按字节偏移, --params 的旧写法按字下标依次给值(解析时已折算成偏移)
    for (const auto& kv : params) vctx.params[kv.first] = kv.second;
    // ---- 4. 命令环: LOAD_KERNEL 先跑完, 之后的每一帧再追加 PARAMS/LAUNCH ----
    gpu::api::Gpu gpu(g_port);
    const std::vector<uint32_t> sprite = scene.empty() ? std::vector<uint32_t>{}
                                                       : gfx2d_scene::make_sprite();
    if (scene.empty()) {
        // If loading times out, retain the partial load instead of losing the report.
        start_perf("load", fe::base_name(image));
        const uint64_t cyc_load0 = cyc;
        if (!gpu.enqueue_kernel(image)) {
            std::fprintf(stderr, "镜像 %s 不合法: %s\n", image.c_str(), gpu.error().c_str());
            return 1;
        }
        const auto& img = gpu.image();
        std::printf("镜像 %s: %u 字节, entry=0x%x, flags=0x%x, warp=%u\n",
                    image.c_str(), img.size_bytes, img.entry_off, img.flags, warps);
        if (gpu.flush_and_wait(max_cycles)) {
            std::fprintf(stderr, "LOAD_KERNEL 失败: rc=%d\n", gpu.last_rc());
            if (gpu.last_rc() == -2 || g_port.mmio_read(gpu::cfg::MMIO_CP_ERROR) == gpu::cfg::CPERR_TIMEOUT)
                std::fprintf(stderr, "TIMEOUT。请检查 --max-cycles 是否足够加载镜像。\n");
            gpu.dump(stderr);
            return 1;
        }
        std::printf("LOAD_KERNEL 完成: %llu 周期(%u 字, %.2f 拍/字)\n",
                    (unsigned long long)(cyc - cyc_load0), img.size_bytes / 4,
                    double(cyc - cyc_load0) / double(img.size_bytes / 4));
    } else {
        // 场景模式: 精灵位图进全局内存, 设帧缓冲基址, 之后每帧只提交 2D 命令
        g_port.mmio_write(gpu::driver::kRegFbBase, fb_base);
        const uint32_t spr_base = gfx2d_scene::spr_addr(fb_base);
        for (uint32_t i = 0; i < sprite.size(); ++i)
            g_port.poke(spr_base + 4 * i, sprite[i]);
        std::printf("场景 %s: 画面 %ux%u, 帧数 %s, 校验 %s(纯 2D 命令, 无内核)\n",
                    scene.c_str(), disp_w, disp_h, frames == 0 ? "0 = 一直跑" : std::to_string(frames).c_str(),
                    verify ? "开" : "关");
    }

#if defined(RUNSIM_HAVE_SDL)
    Viewer viewer;
    if (view && !viewer.init(int(disp_w), int(disp_h), scale > 0 ? scale : 6, vsync)) return 1;
#else
    if (view) {
        std::fprintf(stderr, "--view 需要 SDL2(编译时未找到), 请装 libsdl2-dev 后重新 make;"
                             " 没有图形环境时用 --ascii 或 --ppm-dir\n");
        return 1;
    }
#endif

    if (scene.empty())
        std::printf("内核 %s: 画面 %ux%u, warp %u(%u lane), 帧数 %s, 校验 %s\n",
                    kernel.c_str(), disp_w, disp_h, warps, lanes,
                    frames == 0 ? "0 = 一直跑" : std::to_string(frames).c_str(),
                    verify ? "开" : "关");

    // ---- 5. 逐帧: PARAMS(可选) → LAUNCH → 等 CP IDLE → 读回 → 校验 → 显示 ----
    // Snapshot after LOAD_KERNEL to keep setup out of the frame window.
    if (scene.empty()) start_perf("kernel", fe::base_name(image));
    else start_perf("scene", scene);
    const uint64_t c0 = cyc;
    const uint32_t a_rd0 = top->ctr_a_rd_bytes, a_wr0 = top->ctr_a_wr_bytes;
    const uint32_t b_rd0 = top->ctr_b_rd_bytes, b_wr0 = top->ctr_b_wr_bytes;
    const uint32_t ar0 = top->ctr_ar, aw0 = top->ctr_aw;
    const uint32_t br0 = top->ctr_b_ar, bw0 = top->ctr_b_aw;
    const auto t_start = std::chrono::steady_clock::now();
    auto t_next = t_start;
    const auto frame_budget = std::chrono::duration<double>(fps > 0 ? 1.0 / fps : 0.0);

    std::vector<uint32_t> fb(size_t(disp_w) * size_t(disp_h), 0);
    uint32_t n_frames = 0, bad_frames = 0, bad_first = 0;
    bool quit = false;

    for (uint32_t frame = 0; !quit; ++frame) {
        // 每帧的常量区参数: 表值 + 用例表按帧号改的项(anim 的 frame/配色)
        vctx.frame = frame;
        gpu::verify::frame_params(kernel.c_str(), vctx);
        uint32_t maxoff = 0;
        for (const auto& kv : vctx.params) maxoff = std::max(maxoff, kv.first);
        std::vector<uint32_t> P(maxoff / 4 + 1, 0);
        for (const auto& kv : vctx.params) P[kv.first / 4] = kv.second;

        // IDLE means HEAD has caught up with TAIL. Keep advancing the ring
        // across frames, including wrap padding, without rewriting HEAD.
        if (scene.empty()) {
            // anim keeps N, stride and framebuffer base unchanged. The
            // remaining seven words and LAUNCH share one 64-byte line.
            const uint32_t off = kernel == "anim" && frame && P.size() == 10 ? 12 : 0;
            if (off) P.erase(P.begin(),P.begin()+off/4);
            if (!gpu.launch(P, /*signal_id=*/0, gpu::cmd::SEM_NONE, warps, gpu.image().flags, off)) {
                std::fprintf(stderr, "提交内核失败: %s\n", gpu.error().c_str());
                return 1;
            }
        } else {
            const gfx2d_scene::Scene sc = gfx2d_scene::Scene::for_size(int(disp_w), int(disp_h));
            for (const gfx2d_scene::Cmd& c : gfx2d_scene::frame_cmds(sc, frame, fb_base))
                if (!gpu.push(gpu::cmd::two_d(c.op, c.args, c.sig, gpu::cmd::SEM_NONE, 0))) {
                    std::fprintf(stderr, "提交 2D 命令失败(帧 %u): %s\n", frame, gpu.error().c_str());
                    return 1;
                }
        }
        if (int rc = flush_and_wait(gpu, max_cycles,
                                    scene.empty() ? ((kernel == "anim") ? "动画帧" : "内核") : "2D 场景"))
            return rc;
        // wait_idle already checked STATUS.ERROR (cp_error != CPERR_NONE).

        if (view || ascii || !ppm_dir.empty() || !fb_out.empty() || (verify && !scene.empty())) {
            for (size_t i = 0; i < fb.size(); ++i) {
#if defined(RUNSIM_HAVE_SDL)
                if (view && (i & 2047) == 0 && !poll_window()) throw WindowClosed{};
#endif
                fb[i] = ram_read(fb_base + 4 * i);
            }
            vmem.frame = &fb;
            vmem.base = fb_base;
        }
        ++n_frames;
        if (monitor) monitor->frames = n_frames;

        // 校验: 参考模型同样来自 sw/verify 的用例表(没有用例的内核只跑不校验)
        if (!scene.empty()) {
            if (verify) {
                gfx2d_scene::Ref ref(gfx2d_scene::Scene::for_size(int(disp_w), int(disp_h)));
                const std::vector<uint32_t>& want = ref.render(frame, sprite);
                const size_t ndiff = gfx2d_scene::diff(want, fb, disp_w, frame);
                if (ndiff) {
                    if (!bad_frames) bad_first = frame;
                    ++bad_frames;
                    if (bad_frames <= 3)
                        std::fprintf(stderr, "帧 %u: %zu 个像素与参考模型不符(场景 %s)\n", frame, ndiff,
                                     scene.c_str());
                }
            }
        } else if (verify) {
            if (gpu::verify::verify(kernel.c_str(), vctx)) {
                if (!bad_frames) bad_first = frame;
                ++bad_frames;
                if (bad_frames <= 3)
                    std::fprintf(stderr, "帧 %u 与参考模型不符(内核 %s)\n", frame, kernel.c_str());
            }
        }

        vmem.frame = nullptr;
        // 显示
#if defined(RUNSIM_HAVE_SDL)
        if (view) {
            viewer.present(fb);
            if (!poll_window()) throw WindowClosed{};
        }
#endif
        if (ascii) print_ascii(fb, disp_w, disp_h, ascii_cols, ascii_rows);
        if (!ppm_dir.empty()) write_ppm(ppm_dir, frame, fb, disp_w, disp_h);

        if (!quit && frames > 0 && frame + 1 >= uint32_t(frames)) quit = true;

        if (!quit && (frame + 1) % 10 == 0) {
            const double el = std::chrono::duration<double>(
                std::chrono::steady_clock::now() - t_start).count();
            std::printf("  ... 第 %u 帧, %.1f 周期/帧, 实际 %.2f 帧/秒\n",
                        frame + 1, double(cyc - c0) / double(n_frames),
                        el > 0 ? double(n_frames) / el : 0.0);
            std::fflush(stdout);
        }

        if (fps > 0 && !quit) {
            t_next += std::chrono::duration_cast<std::chrono::steady_clock::duration>(frame_budget);
            std::this_thread::sleep_until(t_next);
        }
    }

    std::printf("%s 完成: %u 帧, 共 %llu 周期(%.1f 周期/帧)\n",
                (scene.empty() ? kernel : scene).c_str(), n_frames, (unsigned long long)(cyc - c0),
                n_frames ? double(cyc - c0) / double(n_frames) : 0.0);
    const double seconds = std::chrono::duration<double>(
        std::chrono::steady_clock::now() - t_start).count();
    if (!quiet && seconds > 0.0 && n_frames && (view || p.has("frames") || static_canvas))
        std::fprintf(stderr, "主机耗时 %.3f 秒，平均 %.2f 毫秒/帧，实际 %.3f 帧/秒\n",
                    seconds, 1000.0 * seconds / n_frames, n_frames / seconds);
    std::printf("帧区间: A 口 AR/AW %u/%u, 读/写 %u/%u B，B 口 AR/AW %u/%u, 读/写 %u/%u B\n",
                top->ctr_ar - ar0, top->ctr_aw - aw0,
                top->ctr_a_rd_bytes - a_rd0, top->ctr_a_wr_bytes - a_wr0,
                top->ctr_b_ar - br0, top->ctr_b_aw - bw0,
                top->ctr_b_rd_bytes - b_rd0, top->ctr_b_wr_bytes - b_wr0);
    std::printf("总计: A 口读写事务 %u, MMIO %u, 未映射 %u\n",
                top->ctr_lines, top->ctr_mmio, top->ctr_unmapped);
    {
        const unsigned hit  = unsigned(top->ctr_cc_hit);
        const unsigned miss = unsigned(top->ctr_cc_miss);
        const unsigned tot  = hit + miss;
        std::printf("命令缓存: 命令环命中 %u, 缺失 %u(命中率 %.1f%%), 预取装载 %u 行 / 命中 %u 次\n",
                    hit, miss, tot ? (100.0 * double(hit) / double(tot)) : 0.0,
                    unsigned(top->ctr_cc_pref), unsigned(top->ctr_cc_pref_hit));
        std::printf("          发布 %u 次, 全片失效 %u 次, 镜像旁路 %u 行\n",
                    unsigned(top->ctr_cc_pub), unsigned(top->ctr_cc_inval),
                    unsigned(top->ctr_cc_stream));
    }

    if (!json_out.empty() && !scene.empty()) {
        fe::Manifest mj;
        mj.name = scene;
        fe::RunResult rr;
        rr.exit_code = bad_frames ? fe::kCheck : fe::kOk;
        rr.cycles    = cyc - c0;
        rr.checks    = verify ? int(n_frames) : 0;
        rr.failed    = int(bad_frames);
        const gfx2d_scene::Scene sc = gfx2d_scene::Scene::for_size(int(disp_w), int(disp_h));
        for (uint32_t f = 0; f < n_frames; ++f) rr.commands += int(gfx2d_scene::frame_cmds(sc, f, fb_base).size());
        if (!fe::write_json(json_out, mj, "rtl", rr))
            std::fprintf(stderr, "写不了 JSON 报告 %s\n", json_out.c_str());
    }

    if (!fb_out.empty()) {
        FILE* g = std::fopen(fb_out.c_str(), "wb");
        if (!g) std::fprintf(stderr, "写不了 %s\n", fb_out.c_str());
        else {
            std::fprintf(g, "P6\n%u %u\n255\n", disp_w, disp_h);
            for (uint32_t i = 0; i < disp_w * disp_h; ++i) {
                const unsigned char rgb[3] = { (unsigned char)((fb[i] >> 16) & 0xFF),
                                               (unsigned char)((fb[i] >> 8) & 0xFF),
                                               (unsigned char)(fb[i] & 0xFF) };
                std::fwrite(rgb, 1, 3, g);
            }
            std::fclose(g);
            std::printf("帧缓冲已导出: %s (%ux%u)\n", fb_out.c_str(), disp_w, disp_h);
        }
    }
    for (const std::string& spec : dump_specs) {
        uint64_t addr = 0, len = 0;
        std::string file;
        size_t p1 = spec.find(',');
        size_t p2 = (p1 == std::string::npos) ? std::string::npos : spec.find(',', p1 + 1);
        bool ok = p1 != std::string::npos;
        if (ok) {
            uint64_t a = 0, l = 0;
            bool b1 = false, b2 = false;
            a = fe::parse_u64(spec.substr(0, p1), &b1);
            l = (p2 == std::string::npos) ? fe::parse_u64(spec.substr(p1 + 1), &b2)
                                          : fe::parse_u64(spec.substr(p1 + 1, p2 - p1 - 1), &b2);
            ok = b1 && b2;
            addr = a; len = l;
            if (p2 != std::string::npos) file = spec.substr(p2 + 1);
        }
        if (!ok) { std::fprintf(stderr, "--dump 需要 A,L[,FILE]: %s\n", spec.c_str()); return 1; }
        FILE* g = file.empty() ? stdout : std::fopen(file.c_str(), "wb");
        if (!g) { std::fprintf(stderr, "写不了 %s\n", file.c_str()); return 1; }
        for (uint64_t i = 0; i < len; ++i) {
            const uint32_t w = ram_read(uint32_t(addr + 4 * i));
            if (file.empty()) std::printf("%08llx: %08x\n", (unsigned long long)(addr + 4 * i), w);
            else std::fwrite(&w, 4, 1, g);
        }
        if (!file.empty()) std::fclose(g);
    }
#if defined(RUNSIM_FST)
    if (tfp_fst) { tfp_fst->close(); std::printf("波形已写入 %s\n", fst_path.c_str()); }
#endif
#if defined(RUNSIM_VCD)
    if (tfp_vcd) { tfp_vcd->close(); std::printf("波形已写入 %s\n", vcd_path.c_str()); }
#endif

    if (bad_frames) {
        std::fprintf(stderr, "校验失败: %u/%u 帧与参考模型不符(首个坏像素 %u)\n",
                     bad_frames, n_frames, bad_first);
        return 3;
    }
    if (verify) std::printf("校验通过\n");
#if defined(RUNSIM_HAVE_SDL)
    if (hold_still) {
        std::printf("静态画面已完成，按 Esc 或关闭窗口退出。用 --frames N 测试连续渲染。\n");
        std::fflush(stdout);
        viewer.hold();
    }
#endif
    return 0;
}

int main(int argc, char** argv)
{
    int rc = 0;
#if defined(RUNSIM_HAVE_SDL)
    try {
        rc = simulate(argc, argv);
    } catch (const WindowClosed&) {
        std::printf("已关闭窗口，停止当前帧。\n");
    }
#else
    rc = simulate(argc, argv);
#endif
    if (monitor) monitor->finish(*top, cyc, rc, argc, argv);
    delete top;
    return rc;
}
