// sw/demo/pyramid.cpp —— 3D 引擎 demo ②: N 棱锥, 双轴翻滚, RGB565 画布
//
// 与 cube.cpp 的区别(选它是为了覆盖另一个分支):
//   * 画布是 **RGB565**(GFX.md §2.2/§10.6) —— 颜色要经过 clamp_bits 量化, 参考模型同样量化
//   * 顶点由参数生成(N 边形底面 + 顶点), 几何不在源码里写死
//   * 同时绕 Y(每帧 --rot)和 X(每帧 --rotx)转 ⇒ 能看到"棱锥翻转时哪些面被剔掉"在变
//
// 引擎做的工作与 cube 完全一致: 透视除法、视口、屏幕空间剔除、深度测试/写入、透视校正插值。
//
// 用法:
//   ./build/pyramid --view                       # SDL 窗口, 双轴翻滚
//   ./build/pyramid --ascii --frames 60
//   ./build/pyramid --frames 1 --dump fb.txt --script s.txt
#include "d3d.hpp"

namespace {

struct Opt {
    int w = 128, h = 96;
    int frames = 0;                 // 0 = 单帧(--view 时 0 = 一直转)
    int sides = 5;                  // 底面边数(3..12)
    double radius = 1.0, height = 1.6;
    double rot_step = 5.0, rotx_step = 3.0, angle0 = 0.0, tilt0 = 18.0;
    std::string ppm_dir, dump_file, script_file;
    bool quiet = false, stats = false;
    d3d::View view;
};

void usage(const char* a0) {
    std::printf(
        "用法: %s [选项]     3D 引擎 demo: N 棱锥双轴翻滚(RGB565)\n\n"
        "显示:\n"
        "  --view               SDL2 窗口(需要 SDL2;默认一直转)\n"
        "  --scale N            窗口放大倍数(默认 6)\n"
        "  --fps N              目标帧率(默认 30;0 = 不限速)\n"
        "  --ascii [--ascii-cols/rows N]\n"
        "  --ppm-dir DIR        每帧写 PPM(目录自动创建)\n"
        "内容:\n"
        "  --w N --h N          画布(默认 128x96)\n"
        "  --frames N           帧数(默认 1;--view 时 0 = 一直跑)\n"
        "  --sides N            底面边数 3..12(默认 5)\n"
        "  --radius F --height F  尺寸(默认 1.0 / 1.6)\n"
        "  --rot N --rotx N     每帧绕 Y / 绕 X 的角度(默认 5 / 3)\n"
        "  --angle N --tilt N   起始 Y 角 / 起始 X 角(默认 0 / 18)\n"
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
        else if (a == "--sides") { if (!need("--sides")) return false; o.sides = std::atoi(argv[++i]); }
        else if (a == "--radius") { if (!need("--radius")) return false; o.radius = std::atof(argv[++i]); }
        else if (a == "--height") { if (!need("--height")) return false; o.height = std::atof(argv[++i]); }
        else if (a == "--rot") { if (!need("--rot")) return false; o.rot_step = std::atof(argv[++i]); }
        else if (a == "--rotx") { if (!need("--rotx")) return false; o.rotx_step = std::atof(argv[++i]); }
        else if (a == "--angle") { if (!need("--angle")) return false; o.angle0 = std::atof(argv[++i]); }
        else if (a == "--tilt") { if (!need("--tilt")) return false; o.tilt0 = std::atof(argv[++i]); }
        else if (a == "--view") { o.view.view = true; if (o.frames == 0) o.frames = 0; }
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
    if (o.sides < 3 || o.sides > 12) { std::fprintf(stderr, "--sides 必须在 3..12\n"); return false; }
    if (o.frames <= 0 && !o.view.view) o.frames = 1;
    return true;
}

// 棱锥: N 边形底面(y = −h/2) + 顶点 (0, +h/2, 0)。
// 绕序: 从外面看逆时针(与 cube 一样, 这样 cull=2 丢的才是真正的背面)。
d3d::Mesh make_pyramid(int n, double r, double h) {
    d3d::Mesh m;
    const double y0 = -h * 0.5, y1 = h * 0.5;
    std::vector<d3d::V3> base;
    for (int i = 0; i < n; ++i) {
        const double a = 2.0 * M_PI * double(i) / double(n);
        base.push_back({r * std::cos(a), y0, r * std::sin(a)});
    }
    const d3d::V3 apex{0.0, y1, 0.0};
    const uint32_t side = 0xff3f7fd0u, bottom = 0xffd07f3fu;
    for (int i = 0; i < n; ++i) {
        const d3d::V3& p = base[size_t(i)];
        const d3d::V3& q = base[size_t((i + 1) % n)];
        m.tris.push_back({p, q, apex, side});                    // 侧面
        m.tris.push_back({{0.0, y0, 0.0}, q, p, bottom});        // 底面(从外面看朝下)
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

    fr.fmt = 1;                    // RGB565 —— 这个 demo 的重点之一
    fr.clear_color = 0xff102030u;
    fr.cull = 2;
    fr.depth_test = 2;             // LEQUAL
    if (!fr.configure()) {
        std::fprintf(stderr, "3D 寄存器下发失败: %s\n", fr.error().c_str());
        return 1;
    }

    const d3d::Mesh mesh = make_pyramid(o.sides, o.radius, o.height);
    const d3d::Cam cam{60.0, 1.0, 10.0, 3.3};
    const d3d::V3 light = d3d::unit({0.4, 0.7, 0.6});
    const double aspect = double(o.w) / double(o.h);

    if (!o.view.init(o.w, o.h, "pyramid")) return 1;

    std::vector<uint32_t> verts, fb, fb_raw;
    const uint64_t c0 = gpu.stats.cycles;
    bool first = true;
    for (int frame = 0; !o.view.view || true; ++frame) {
        if (o.frames && frame >= o.frames) break;
        const auto t0 = std::chrono::steady_clock::now();
        const double ay = o.angle0 + double(frame) * o.rot_step;
        const double ax = o.tilt0 + double(frame) * o.rotx_step;
        const d3d::Mat model = d3d::rot_y(ay) * d3d::rot_x(ax);
        d3d::build(mesh, model, cam, aspect, light, verts);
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
        std::snprintf(cap, sizeof cap, "第 %d 帧  棱锥 %d 边  绕Y %.0f° 绕X %.0f°  RGB565", frame, o.sides, ay, ax);
        if (!o.view.show(fb, o.w, o.h, frame, cap)) break;
        o.view.pace(t0);
    }
    o.view.close();
    if (!o.quiet || o.stats) d3d::report(fr, gpu.stats.cycles - c0, false);
    return 0;
}
