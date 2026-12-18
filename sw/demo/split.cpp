// sw/demo/split.cpp —— 3D 引擎 demo ④: 左右分屏对比"深度测试开 / 关"
//
// 同一堆**互相穿插**的立方体, 在同一帧里画两遍:
//   左半屏  深度测试 LEQUAL + 深度写入  ⇒ 前面的面挡住后面的面(正确)
//   右半屏  深度测试 ALWAYS(恒过)      ⇒ 后画的三角形直接盖掉先画的(典型 z-fighting/穿帮)
// 两半之间靠 **裁剪框**(SCISSOR, 寄存器 0x34..0x40)分开, 中间一条竖线用 2D_FILL 画。
//
// 这是"为什么需要深度测试"最直观的演示: 几何完全一样, 只差一个寄存器。
// 顺带覆盖: 一帧里多次改寄存器 + 多次 3D_DRAW(命令流按队列顺序执行)。
//
// 用法:
//   ./build/split --view                 # SDL 窗口, 缓慢自转
//   ./build/split --frames 1 --dump fb.txt --script s.txt
#include "d3d.hpp"

namespace {

struct Opt {
    int w = 160, h = 96;
    int frames = 0;
    int boxes = 3;                 // 穿插的立方体个数
    double rot_step = 1.5, angle0 = 22.0, tilt0 = 16.0;
    std::string ppm_dir, dump_file, script_file;
    bool quiet = false, stats = false;
    d3d::View view;
};

void usage(const char* a0) {
    std::printf(
        "用法: %s [选项]     3D 引擎 demo: 分屏对比 深度测试开/关\n\n"
        "显示:\n"
        "  --view               SDL2 窗口(需要 SDL2;默认一直转)\n"
        "  --scale N --fps N    放大倍数(6) / 目标帧率(30)\n"
        "  --ascii [--ascii-cols/rows N]\n"
        "  --ppm-dir DIR        每帧写 PPM(目录自动创建)\n"
        "内容:\n"
        "  --w N --h N          画布(默认 160x96)\n"
        "  --frames N           帧数(默认 1;--view 时 0 = 一直跑)\n"
        "  --boxes N            穿插的立方体个数(默认 3)\n"
        "  --rot N --angle N --tilt N   每帧自转角 / 起始角 / 初始俯角\n"
        "其他:\n"
        "  --dump FILE --script FILE --stats --quiet --help\n",
        a0);
}

bool parse(int argc, char** argv, Opt& o) {
    for (int i = 1; i < argc; ++i) {
        const std::string a = argv[i];
        auto need = [&](const char* what) {
            if (i + 1 >= argc) { std::fprintf(stderr, "%s 缺少参数\n", what); return false; }
            return true;
        };
        if (a == "--w") { if (!need("--w")) return false; o.w = std::atoi(argv[++i]); }
        else if (a == "--h") { if (!need("--h")) return false; o.h = std::atoi(argv[++i]); }
        else if (a == "--frames") { if (!need("--frames")) return false; o.frames = std::atoi(argv[++i]); }
        else if (a == "--boxes") { if (!need("--boxes")) return false; o.boxes = std::atoi(argv[++i]); }
        else if (a == "--rot") { if (!need("--rot")) return false; o.rot_step = std::atof(argv[++i]); }
        else if (a == "--angle") { if (!need("--angle")) return false; o.angle0 = std::atof(argv[++i]); }
        else if (a == "--tilt") { if (!need("--tilt")) return false; o.tilt0 = std::atof(argv[++i]); }
        else if (a == "--view") o.view.view = true;
        else if (a == "--scale") { if (!need("--scale")) return false; o.view.scale = std::atoi(argv[++i]); }
        else if (a == "--fps") { if (!need("--fps")) return false; o.view.fps = std::atoi(argv[++i]); }
        else if (a == "--ascii") o.view.ascii = true;
        else if (a == "--ascii-cols") { if (!need("--ascii-cols")) return false; o.view.ascii_cols = std::atoi(argv[++i]); }
        else if (a == "--ascii-rows") { if (!need("--ascii-rows")) return false; o.view.ascii_rows = std::atoi(argv[++i]); }
        else if (a == "--ppm-dir") { if (!need("--ppm-dir")) return false; o.view.ppm_dir = argv[++i]; }
        else if (a == "--dump") { if (!need("--dump")) return false; o.dump_file = argv[++i]; }
        else if (a == "--script") { if (!need("--script")) return false; o.script_file = argv[++i]; }
        else if (a == "--stats") o.stats = true;
        else if (a == "--quiet") o.quiet = true;
        else if (a == "--help" || a == "-h") { usage(argv[0]); return false; }
        else { std::fprintf(stderr, "未知选项 %s(用 --help)\n", a.c_str()); return false; }
    }
    if (o.boxes < 1 || o.boxes > 6) { std::fprintf(stderr, "--boxes 必须在 1..6\n"); return false; }
    if (o.frames <= 0 && !o.view.view) o.frames = 1;
    return true;
}

// 互相穿插的立方体: 沿 +x 排列且间距小于边长 ⇒ 必然重叠, 深度关系交错
d3d::Mesh make_boxes(int n) {
    d3d::Mesh m;
    const uint32_t colors[6] = {0xffe06040u, 0xff40c060u, 0xff4060e0u, 0xffe0c040u, 0xffa040e0u, 0xff40e0d0u};
    const double gap = 0.75;                      // 边长 2 ⇒ 重叠 0.25
    for (int i = 0; i < n; ++i) {
        const double x = (double(i) - double(n - 1) * 0.5) * gap;
        const double y = 0.35 * std::sin(double(i) * 1.7);
        const double z = 0.55 * std::cos(double(i) * 1.1);
        m.box({x, y, z}, 1.0, colors[i % 6]);
    }
    return m;
}

}  // namespace

int main(int argc, char** argv) {
    Opt o;
    if (!parse(argc, argv, o)) return 1;
    simu::logger().set_console_level(o.quiet ? simu::LogLevel::OFF : simu::LogLevel::WARN);

    simu::Machine gpu;
    simu::CommandProcessor cp(gpu);
    gpu.attach_cp(&cp);
    simu::SimPort port(gpu, cp);
    gpu::api::Gpu g(port);
    d3d::Frame fr(g, port, cp, o.w, o.h);

    const int half = o.w / 2;
    fr.fmt = 0;
    fr.cull = 2;
    fr.depth_test = 2;              // 先按左半屏配置; 右半屏在 draw 前改 ALWAYS
    fr.depth_write = 1;
    fr.clip = true;                 // 让 SCISSOR_* 真的生效(否则右半那遍会溢出到左半屏, §10.5.6)
    fr.clear_color = 0xff0c0c12u;
    if (!fr.configure()) {
        std::fprintf(stderr, "3D 寄存器下发失败: %s\n", fr.error().c_str());
        return 1;
    }

    // 2D 引擎(只用来画中缝)需要自己的一套寄存器: FB 宽高/跨距/格式, 一次写好即可
    {
        const auto set2d = [&](uint32_t off, uint32_t val) {
            return g.push(gpu::cmd::two_d(gpu::cmd::kOp2dSetReg, {off, val}));
        };
        if (!set2d(gpu::cfg::GFX_REG_FB_WIDTH, uint32_t(o.w)) || !set2d(gpu::cfg::GFX_REG_FB_HEIGHT, uint32_t(o.h)) || !set2d(gpu::cfg::GFX_REG_FB_STRIDE, 0) ||
            !set2d(gpu::cfg::GFX_REG_FB_FORMAT, 0) || g.flush_and_wait() != 0) {
            std::fprintf(stderr, "2D 寄存器下发失败: %s\n", g.error().c_str());
            return 1;
        }
    }

    const d3d::Mesh mesh = make_boxes(o.boxes);
    const d3d::Cam cam{60.0, 1.0, 10.0, 5.0};
    const d3d::V3 light = d3d::unit({0.3, 0.5, 0.8});
    const double aspect = double(o.w) / double(o.h);

    if (!o.view.init(o.w, o.h, "split")) return 1;

    std::vector<uint32_t> verts, verts_r, fb, fb_raw;
    const uint64_t c0 = gpu.stats.cycles;
    bool first = true;
    for (int frame = 0;; ++frame) {
        if (o.frames && frame >= o.frames) break;
        const auto t0 = std::chrono::steady_clock::now();
        const double ay = o.angle0 + double(frame) * o.rot_step;
        // 同一堆几何, 用 x 平移把两份副本分别放到左半屏和右半屏(视口是全屏, 所以靠世界坐标挪)
        const d3d::Mat base_model = d3d::rot_y(ay) * d3d::rot_x(o.tilt0);
        d3d::Mat shift_l = d3d::Mat::ident(), shift_r = d3d::Mat::ident();
        shift_l.m[3] = -1.25;            // 左半屏: 向左平移到画面左半边
        shift_r.m[3] = 1.25;             // 右半屏: 向右
        d3d::build(mesh, shift_l * base_model, cam, aspect, light, verts);
        d3d::build(mesh, shift_r * base_model, cam, aspect, light, verts_r);

        // 一帧 = upload(两份) → clear → (左: LEQUAL, 右: ALWAYS) → flush
        if (!fr.upload(verts, d3d::kVtxBase) || !fr.upload(verts_r, d3d::kVtxBase2) || !fr.clear()) {
            std::fprintf(stderr, "第 %d 帧失败: %s\n", frame, fr.error().c_str());
            return 1;
        }
        if (!fr.reg(0x34, 0) || !fr.reg(0x38, 0) || !fr.reg(0x3c, uint32_t(half)) ||
            !fr.reg(0x40, uint32_t(o.h)) || !fr.reg(0x14, 2) ||
            !fr.draw_verts(uint32_t(verts.size() / 8), d3d::kVtxBase)) {
            std::fprintf(stderr, "左半屏失败: %s\n", fr.error().c_str());
            return 1;
        }
        if (!fr.reg(0x34, uint32_t(half)) || !fr.reg(0x3c, uint32_t(o.w - half)) ||
            !fr.reg(0x14, 0) || !fr.draw_verts(uint32_t(verts_r.size() / 8), d3d::kVtxBase2)) {
            std::fprintf(stderr, "右半屏失败: %s\n", fr.error().c_str());
            return 1;
        }
        if (!fr.reg(0x14, 2) || !fr.flush()) {
            std::fprintf(stderr, "第 %d 帧失败: %s\n", frame, fr.error().c_str());
            return 1;
        }
        // 中缝标尺: 一条 2 像素的竖线, 直接走 2D 的 FILL(与 3D 共用帧缓冲, GFX.md §2.2)
        if (!g.push(gpu::cmd::two_d(gpu::cmd::kOp2dFill,
                                    {d3d::kFbBase + uint32_t(half) * 4u, 0xff60e0ffu,
                                     uint32_t(half) | 0u, 2u | (uint32_t(o.h) << 16)})) ||
            g.flush_and_wait() != 0) {
            std::fprintf(stderr, "中缝绘制失败: %s\n", fr.error().c_str());
            return 1;
        }
        fr.read_back(fb);          // 显示用(RGB565 已展开)
        if (first) fr.read_back_raw(fb_raw);
        if (first) {
            if (!o.dump_file.empty()) d3d::write_dump(o.dump_file, fb_raw);
            if (!o.script_file.empty()) {                                        // 完整两遍脚本, 与这一帧一一对应
                FILE* sf = std::fopen(o.script_file.c_str(), "w");
                if (!sf) { std::fprintf(stderr, "写脚本失败: %s\n", o.script_file.c_str()); return 1; }
                const int kx = fr.sc_x, kw = fr.sc_w, kd = fr.depth_test;
                fr.sc_x = 0; fr.sc_w = half; fr.depth_test = 2;                  // 左半: LEQUAL
                fr.write_regs(sf);
                fr.write_clear(sf);
                fr.write_draw(sf, verts, d3d::kVtxBase);
                fr.sc_x = half; fr.sc_w = o.w - half; fr.depth_test = 0;        // 右半: ALWAYS
                std::fprintf(sf, "3dsetreg 0x14 0x00000000\n");
                std::fprintf(sf, "3dsetreg 0x34 0x%08x\n3dsetreg 0x3c 0x%08x\n",
                             uint32_t(half), uint32_t(o.w - half));
                fr.write_draw(sf, verts_r, d3d::kVtxBase2);
                std::fprintf(sf, "3dsetreg 0x14 0x00000002\ndoorbell\n");
                std::fclose(sf);
                fr.sc_x = kx; fr.sc_w = kw; fr.depth_test = kd;
            }
            first = false;
        }
        char cap[160];
        std::snprintf(cap, sizeof cap, "第 %d 帧  左: 深度测试 LEQUAL   右: 深度测试 ALWAYS   绕Y %.0f°", frame, ay);
        if (!o.view.show(fb, o.w, o.h, frame, cap)) break;
        o.view.pace(t0);
    }
    o.view.close();
    if (!o.quiet || o.stats) d3d::report(fr, gpu.stats.cycles - c0, false);
    return 0;
}
