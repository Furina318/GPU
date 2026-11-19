// sw/demo/blocks.cpp —— 3D 引擎 demo ③: 深度排序的 N×N 半透明方块场
//
// 覆盖的分支(与 cube/pyramid 不同):
//   * **alpha 混合**(BLEND_MODE=1, GFX.md §10.6 复用 §6.2 的规则) —— 引擎逐像素读回目标色
//   * **深度测试 + 深度写入同时开**(LESS), 并且 host 每帧按"远→近"排序 ⇒ 半透明叠加顺序正确
//   * 顶点数远大于前两个 demo(默认 8×8 网格 = 128 个三角形), 顺手验证大顶点的 3D_DRAW
//
// 用法:
//   ./build/blocks --view --grid 8            # SDL 窗口, 方块场缓缓起伏
//   ./build/blocks --ascii --grid 6 --frames 30
//   ./build/blocks --frames 1 --dump fb.txt --script s.txt
#include "d3d.hpp"

#include <algorithm>

namespace {

struct Opt {
    int w = 128, h = 96;
    int frames = 0;
    int grid = 8;                   // N×N 个方块
    double half = 0.34;             // 方块半边
    double depth = 0.75;            // z 起伏幅度
    double phase_step = 0.12;       // 每帧相位推进(动画)
    std::string ppm_dir, dump_file, script_file;
    bool quiet = false, stats = false;
    d3d::View view;
};

void usage(const char* a0) {
    std::printf(
        "用法: %s [选项]     3D 引擎 demo: 半透明方块场(alpha 混合 + 深度)\n\n"
        "显示:\n"
        "  --view               SDL2 窗口(需要 SDL2;默认一直转)\n"
        "  --scale N --fps N    放大倍数(6) / 目标帧率(30)\n"
        "  --ascii [--ascii-cols/rows N]\n"
        "  --ppm-dir DIR        每帧写 PPM(目录自动创建)\n"
        "内容:\n"
        "  --w N --h N          画布(默认 128x96)\n"
        "  --frames N           帧数(默认 1;--view 时 0 = 一直跑)\n"
        "  --grid N             N×N 网格(默认 8, 上限 24)\n"
        "  --half F             方块半边(默认 0.34)\n"
        "  --depth F            z 起伏幅度(默认 0.75)\n"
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
        else if (a == "--grid") { if (!need("--grid")) return false; o.grid = std::atoi(argv[++i]); }
        else if (a == "--half") { if (!need("--half")) return false; o.half = std::atof(argv[++i]); }
        else if (a == "--depth") { if (!need("--depth")) return false; o.depth = std::atof(argv[++i]); }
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
    if (o.grid < 1 || o.grid > 24) { std::fprintf(stderr, "--grid 必须在 1..24\n"); return false; }
    if (o.frames <= 0 && !o.view.view) o.frames = 1;
    return true;
}

// 简易 HSV → ARGB8888(alpha 单独给)
uint32_t hsv(double h, double s, double v, double a) {
    h = h - std::floor(h);
    const double c = v * s, x = c * (1.0 - std::fabs(std::fmod(h * 6.0, 2.0) - 1.0)), m = v - c;
    double r = 0, g = 0, b = 0;
    const int seg = int(h * 6.0) % 6;
    if (seg == 0) { r = c; g = x; } else if (seg == 1) { r = x; g = c; } else if (seg == 2) { g = c; b = x; }
    else if (seg == 3) { g = x; b = c; } else if (seg == 4) { r = x; b = c; } else { r = c; b = x; }
    auto q = [&](double t) { return uint32_t((t + m) * 255.0 + 0.5) & 0xFFu; };
    return (uint32_t(a * 255.0 + 0.5) << 24) | (q(r) << 16) | (q(g) << 8) | q(b);
}

// 一块"浮着的板": 中心 (cx,cy,cz), 在自身平面上按 (ax,ay) 倾斜, 半边 h。
d3d::Mesh make_field(int n, double half, double depth, double phase) {
    struct Quad {
        double z;
        d3d::V3 p[4];
        uint32_t color = 0;
    };
    std::vector<Quad> quads;
    quads.reserve(size_t(n) * size_t(n));
    for (int i = 0; i < n; ++i) {
        for (int j = 0; j < n; ++j) {
            const double u = n > 1 ? double(i) / double(n - 1) : 0.5, v = n > 1 ? double(j) / double(n - 1) : 0.5;
            const double cx = (u - 0.5) * 2.2, cy = (v - 0.5) * 2.2;
            const double cz = depth * std::sin(double(i) * 0.7 + double(j) * 0.9 + phase);
            const d3d::Mat tilt = d3d::rot_z(25.0 * std::sin(double(i) + phase)) *
                                  d3d::rot_x(30.0 * std::cos(double(j) * 1.3 + phase));
            const d3d::V3 corners[4] = {{-half, -half, 0}, {half, -half, 0}, {half, half, 0}, {-half, half, 0}};
            Quad q;
            q.z = cz;
            q.color = hsv(0.08 * double(i) + 0.05 * double(j) + 0.02 * phase, 0.85, 0.95, 0.62);
            for (int k = 0; k < 4; ++k) q.p[k] = tilt.point(corners[k]) + d3d::V3{cx, cy, cz};
            quads.push_back(q);
        }
    }
    // 远→近(视图 z 越小越远; 相机在 +dist 处看 −z, 所以世界 z 越小越远) —— 半透明叠加的顺序
    std::sort(quads.begin(), quads.end(), [](const Quad& a, const Quad& b) { return a.z < b.z; });
    d3d::Mesh m;
    for (const Quad& q : quads) m.quad(q.p[0], q.p[1], q.p[2], q.p[3], q.color);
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

    fr.fmt = 0;                    // ARGB8888(混合需要 alpha)
    fr.blend = 1;                  // alpha 混合
    fr.depth_test = 1;             // LESS
    fr.depth_write = 1;
    fr.cull = 0;                   // 方块两面都要看得见(棋盘翻转时别有洞)
    fr.clear_color = 0xff080a10u;
    if (!fr.configure()) {
        std::fprintf(stderr, "3D 寄存器下发失败: %s\n", fr.error().c_str());
        return 1;
    }

    const d3d::Cam cam{60.0, 1.0, 10.0, 4.6};
    const d3d::V3 light = d3d::unit({0.2, 0.6, 0.8});
    const double aspect = double(o.w) / double(o.h);

    if (!o.view.init(o.w, o.h, "blocks")) return 1;

    std::vector<uint32_t> verts, fb, fb_raw;
    const uint64_t c0 = gpu.stats.cycles;
    bool first = true;
    for (int frame = 0;; ++frame) {
        if (o.frames && frame >= o.frames) break;
        const auto t0 = std::chrono::steady_clock::now();
        const d3d::Mesh mesh = make_field(o.grid, o.half, o.depth, double(frame) * o.phase_step);
        d3d::build(mesh, d3d::Mat::ident(), cam, aspect, light, verts);
        if (!fr.draw(verts)) {
            std::fprintf(stderr, "第 %d 帧失败: %s\n", frame, fr.error().c_str());
            return 1;
        }
        fr.read_back(fb);          // 显示用(RGB565 已展开)
        if (first) fr.read_back_raw(fb_raw);
        if (first) {
            if (!o.dump_file.empty()) d3d::write_dump(o.dump_file, fb_raw);
            if (!o.script_file.empty()) fr.write_script(o.script_file, verts);
            first = false;
        }
        char cap[160];
        std::snprintf(cap, sizeof cap, "第 %d 帧  %d×%d 方块  alpha 混合  phase %.2f", frame, o.grid, o.grid,
                      double(frame) * o.phase_step);
        if (!o.view.show(fb, o.w, o.h, frame, cap)) break;
        o.view.pace(t0);
    }
    o.view.close();
    if (!o.quiet || o.stats) d3d::report(fr, gpu.stats.cycles - c0, false);
    return 0;
}
