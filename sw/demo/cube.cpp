// sw/demo/cube.cpp —— 3D 引擎 demo: 旋转立方体(GFX.md §10)
//
// 这条路径上真正落进引擎的工作:
//   透视除法 + 视口变换   每个顶点一次(host 只给裁剪空间齐次坐标)
//   背面剔除              屏幕空间带符号面积
//   深度测试 + 深度写入    像素级, 逐三角形
//   透视校正插值          颜色按 c/w 与 1/w 一起插
//   RGB565 / 混合          复用 2D 的规则(本 demo 用 ARGB8888 + 不混合)
//
// 与 `car.cpp` 的 2D 路径同一个道理: 像素工作完全不占 SM 的发射槽。demo 里 CPU 只做
// "8 个角点的模型/相机/投影变换"(36 个顶点), 剩下的每像素工作全在 3D 引擎里。
//
// 用法:
//   ./build/cube --view                         # SDL 窗口, 默认一直转(需要 SDL2)
//   ./build/cube --view --rot 4 --rotx 3        # 双轴翻滚
//   ./build/cube --ascii --frames 60            # 终端真彩色动画
//   ./build/cube --frames 1 --ppm-dir out/      # 写 out/frame_0000.ppm
//   ./build/cube --frames 1 --dump fb.txt --script s.txt
//        --dump   写帧缓冲("地址 值" 两列, 与 `simulator --dump` 同格式)
//        --script 写一条**等价的 cp-script**, 可直接喂给 tests/gfx3d_ref.py 做逐像素对拍

#include "cp.hpp"
#include "machine.hpp"
#include "sdl_show.hpp"
#include "sim_port.hpp"

#include "api/gpu_api.h"
#include "demo.hpp"

#include <chrono>
#include <cmath>
#include <cstdint>
#include <thread>
#include <cstdio>
#include <cstring>
#include <string>
#include <sys/stat.h>
#include <cerrno>
#include <vector>

namespace {

constexpr uint32_t VTX_BASE   = 0x8000'0000u;   // 顶点缓冲(DDR)
constexpr uint32_t DEPTH_BASE = 0x8000'8000u;   // 深度缓冲
constexpr uint32_t TRI_COUNT  = 12;             // 立方体 6 面 × 2
constexpr uint32_t VTX_COUNT  = TRI_COUNT * 3;

uint32_t fbits(float v) {
    uint32_t u;
    std::memcpy(&u, &v, 4);
    return u;
}

struct V3 {
    double x, y, z;
};

struct Face {
    int a, b, c, d;              // 逆时针(从外面看)
    float cr, cg, cb;            // 面颜色
};

// 单位立方体: 8 个角点 + 6 个面(外向逆时针绕序 —— 背面剔除才会只丢背面)
const V3 kCorner[8] = {
    {-1, -1, -1}, {1, -1, -1}, {1, 1, -1}, {-1, 1, -1},
    {-1, -1, 1},  {1, -1, 1},  {1, 1, 1},  {-1, 1, 1}};
const Face kFace[6] = {
    {4, 5, 6, 7, 1.00f, 0.55f, 0.15f},   // 前
    {1, 0, 3, 2, 0.20f, 0.35f, 1.00f},   // 后
    {5, 1, 2, 6, 0.20f, 0.90f, 0.35f},   // 右
    {0, 4, 7, 3, 0.95f, 0.25f, 0.25f},   // 左
    {7, 6, 2, 3, 1.00f, 0.95f, 0.30f},   // 上
    {0, 1, 5, 4, 0.85f, 0.25f, 0.95f},   // 下
};

// 光源方向(世界空间, 朝观察者偏左上): 只用来给面颜色加一点明暗差
const V3 kLight = {0.35, 0.55, 0.75};

struct Opt {
    int  w = 128, h = 96;
    int  frames = 0;                 // 0 = 单帧(给 --view 时默认 0 = 一直转)
    int  fps = 30;                   // --view/--ascii 时的目标帧率(0 = 不限速)
    int  scale = 6;                  // --view 的放大倍数
    int  ascii_cols = 64, ascii_rows = 24;
    bool ascii = false, quiet = false, stats = false, view = false;
    int  cull_mode = 2;              // GFX.md §10.5.3: 屏幕 Y 向下 ⇒ 外向逆时针的三角形 area>0
    double rot_step = 6.0;           // 每帧绕 Y 轴转多少度
    double rotx_step = -3.0;         // 每帧绕 X 轴转多少度(与 Y 一起转 = 双轴翻滚)
    double angle0 = 0.0;             // 起始角
    double tilt = 24.0;              // 绕 X 轴的固定俯角
    std::string ppm_dir, dump_file, script_file;
};

void usage(const char* a0) {
    std::printf(
        "用法: %s [选项]     3D 引擎 demo: 旋转立方体(GFX.md §10)\n\n"
        "显示:\n"
        "  --view               SDL2 窗口(需要 SDL2;给窗口后默认一直转)\n"
        "  --scale N            窗口放大倍数(默认 6)\n"
        "  --fps N              目标帧率(默认 30;0 = 不限速)\n"
        "  --ascii              终端真彩色输出(不需要图形环境)\n"
        "  --ppm-dir DIR        每帧写 DIR/frame_0000.ppm...\n"
        "  --ascii-cols/-rows   终端字符网格(默认 64x24)\n"
        "内容:\n"
        "  --w N --h N          画布(默认 128x96)\n"
        "  --frames N           帧数(默认 1;--view 时默认 0 = 一直跑)\n"
        "  --rot N              每帧绕 Y 轴旋转角度(默认 6)\n"
        "  --rotx N             每帧绕 X 轴旋转角度(默认 -3;与 --rot 一起 = Y/X 双轴翻滚)\n"
        "  --angle N            起始角(默认 0)\n"
        "  --tilt N             绕 X 轴俯角(默认 24)\n"
        "  --cull N             剔除模式 0/1/2(默认 2: 丢 area>0;0 = 不剔除, 能看到背面)\n"
        "其他:\n"
        "  --dump FILE          写帧缓冲(与 simulator --dump 同格式)\n"
        "  --script FILE        写等价的 cp-script(可喂 tests/gfx3d_ref.py 对拍)\n"
        "  --stats              打印引擎统计\n"
        "  --quiet\n"
        "  --help\n",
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
        else if (a == "--rot") { if (!need("--rot")) return false; o.rot_step = std::atof(argv[++i]); }
        else if (a == "--rotx") { if (!need("--rotx")) return false; o.rotx_step = std::atof(argv[++i]); }
        else if (a == "--angle") { if (!need("--angle")) return false; o.angle0 = std::atof(argv[++i]); }
        else if (a == "--tilt") { if (!need("--tilt")) return false; o.tilt = std::atof(argv[++i]); }
        else if (a == "--view") { o.view = true; if (o.frames == 0) o.frames = 0; }   // 窗口模式默认一直跑
        else if (a == "--scale") { if (!need("--scale")) return false; o.scale = std::atoi(argv[++i]); }
        else if (a == "--fps") { if (!need("--fps")) return false; o.fps = std::atoi(argv[++i]); }
        else if (a == "--ascii") o.ascii = true;
        else if (a == "--stats") o.stats = true;
        else if (a == "--quiet") o.quiet = true;
        else if (a == "--cull") { if (!need("--cull")) return false; o.cull_mode = std::atoi(argv[++i]); }
        else if (a == "--ascii-cols") { if (!need("--ascii-cols")) return false; o.ascii_cols = std::atoi(argv[++i]); }
        else if (a == "--ascii-rows") { if (!need("--ascii-rows")) return false; o.ascii_rows = std::atoi(argv[++i]); }
        else if (a == "--ppm-dir") { if (!need("--ppm-dir")) return false; o.ppm_dir = argv[++i]; }
        else if (a == "--dump") { if (!need("--dump")) return false; o.dump_file = argv[++i]; }
        else if (a == "--script") { if (!need("--script")) return false; o.script_file = argv[++i]; }
        else if (a == "--help" || a == "-h") { usage(argv[0]); return false; }
        else { std::fprintf(stderr, "未知选项 %s(用 --help)\n", a.c_str()); return false; }
    }
    if (o.frames <= 0 && !o.view) o.frames = 1;      // --view: 0 = 一直跑到关窗
    if (o.scale <= 0) o.scale = 1;
    return true;
}

// 顶点着色(host 侧): 模型旋转 → 相机平移 → 透视投影, 输出裁剪空间齐次坐标。
// 这一步是 CPU 的工作量度量: 每帧只有 36 个顶点 × 一次 4×4 变换。
void shade_vertices(double ang_deg, double tilt_deg, int w, int h, std::vector<uint32_t>& out) {
    const double ay = ang_deg * M_PI / 180.0, ax = tilt_deg * M_PI / 180.0;
    const double cy = std::cos(ay), sy = std::sin(ay);
    const double cx = std::cos(ax), sx = std::sin(ax);
    const double f = 1.0 / std::tan(30.0 * M_PI / 180.0);     // fov 60°
    const double aspect = double(w) / double(h);
    const double near = 1.0, far = 10.0;
    const double A = (far + near) / (near - far), B = 2.0 * far * near / (near - far);
    const double cam_z = 4.0;                                  // 相机在原点看 -z, 立方体在 z=cam_z

    out.clear();
    out.reserve(VTX_COUNT * 8);
    for (unsigned fi = 0; fi < 6; ++fi) {
        const Face& fc = kFace[fi];
        // 面法线(世界空间) → 明暗: 面朝光越正越亮
        V3 n = {(kCorner[fc.b].x - kCorner[fc.a].x), (kCorner[fc.b].y - kCorner[fc.a].y),
                (kCorner[fc.b].z - kCorner[fc.a].z)};
        const V3 e2 = {(kCorner[fc.c].x - kCorner[fc.a].x), (kCorner[fc.c].y - kCorner[fc.a].y),
                       (kCorner[fc.c].z - kCorner[fc.a].z)};
        V3 nn = {n.y * e2.z - n.z * e2.y, n.z * e2.x - n.x * e2.z, n.x * e2.y - n.y * e2.x};
        const double len = std::sqrt(nn.x * nn.x + nn.y * nn.y + nn.z * nn.z);
        const double l = len > 0 ? (nn.x * kLight.x + nn.y * kLight.y + nn.z * kLight.z) / len : 0.0;
        const float shade = float(0.55 + 0.45 * (l > 0 ? l : -l * 0.4));

        auto emit = [&](int ci) {
            V3 p = kCorner[ci];
            // Ry * p
            V3 q = {cy * p.x + sy * p.z, p.y, -sy * p.x + cy * p.z};
            // Rx * q
            V3 r = {q.x, cx * q.y - sx * q.z, sx * q.y + cx * q.z};
            // 相机平移: 让立方体落到相机前方(cam_z 处), 取负 z 为可见方向
            const double vz = r.z - cam_z;
            const double vx = r.x, vy = r.y;
            const double cw = -vz;                       // w > 0 ⇒ 在相机前方
            out.push_back(fbits(float(f / aspect * vx)));
            out.push_back(fbits(float(f * vy)));
            out.push_back(fbits(float(A * vz + B)));
            out.push_back(fbits(float(cw)));
            out.push_back(fbits(fc.cr * shade));
            out.push_back(fbits(fc.cg * shade));
            out.push_back(fbits(fc.cb * shade));
            out.push_back(fbits(1.0f));
        };
        emit(fc.a); emit(fc.b); emit(fc.c);
        emit(fc.a); emit(fc.c); emit(fc.d);
    }
}

// 把这一帧的命令流按 cp-script 语法写成文本(给参考模型对拍用)
void write_script(const std::string& path, const Opt& o, const std::vector<uint32_t>& verts,
                  uint32_t color, uint32_t depth_bits) {
    FILE* f = std::fopen(path.c_str(), "w");
    if (!f) return;
    std::fprintf(f, "# 由 sw/demo/cube.cpp 生成: 与 --dump 的那一帧等价(GFX.md §10)\n");
    std::fprintf(f, "3dsetreg 0x00 %d\n3dsetreg 0x04 %d\n3dsetreg 0x08 0\n3dsetreg 0x0c 0\n", o.w, o.h);
    std::fprintf(f, "3dsetreg 0x10 0x%08x\n", DEPTH_BASE);
    std::fprintf(f, "3dsetreg 0x14 2\n");                       // LEQUAL
    std::fprintf(f, "3dsetreg 0x18 1\n");                       // 深度写入
    std::fprintf(f, "3dsetreg 0x1c %d\n", o.cull_mode);     // 背面剔除
    std::fprintf(f, "3dsetreg 0x20 0\n");                       // 不混合
    std::fprintf(f, "3dsetreg 0x24 0x%08x\n3dsetreg 0x28 0x%08x\n", fbits(0.0f), fbits(0.0f));
    std::fprintf(f, "3dsetreg 0x2c 0x%08x\n3dsetreg 0x30 0x%08x\n",
                 fbits(float(o.w)), fbits(float(o.h)));
    std::fprintf(f, "3dclear 0x%08x 0x%08x\n", color, depth_bits);
    std::fprintf(f, "mem 0x%08x", VTX_BASE);
    for (uint32_t v : verts) std::fprintf(f, " 0x%08x", v);
    std::fprintf(f, "\n3ddraw 0x%08x %u 0\ndoorbell\n", VTX_BASE, VTX_COUNT);
    std::fclose(f);
}

bool write_dump(const std::string& path, const std::vector<uint32_t>& fb, uint32_t base) {
    FILE* f = std::fopen(path.c_str(), "w");
    if (!f) return false;
    for (size_t i = 0; i < fb.size(); ++i)
        std::fprintf(f, "0x%08x 0x%08x\n", base + uint32_t(i) * 4, fb[i]);
    std::fclose(f);
    return true;
}

}  // namespace

int main(int argc, char** argv) {
    Opt o;
    if (!parse(argc, argv, o)) return 1;

    // 引擎的每条命令都打 LogI(便于 --log 追), 但 demo 只关心自己的进度:
    // 把控制台压到 WARN(与 demo.hpp 的 anim/car 一致), --quiet 则彻底关掉。
    simu::logger().set_console_level(o.quiet ? simu::LogLevel::OFF : simu::LogLevel::WARN);

    if (!o.ppm_dir.empty()) {                      // 免去手工 mkdir
        if (::mkdir(o.ppm_dir.c_str(), 0755) != 0 && errno != EEXIST) {
            std::fprintf(stderr, "建目录 %s 失败\n", o.ppm_dir.c_str());
            return 1;
        }
    }

    simu::Machine gpu;
    simu::CommandProcessor cp(gpu);
    gpu.attach_cp(&cp);
    simu::SimPort port(gpu, cp);
    gpu::api::Gpu g(port);

    const uint32_t fb_base = gpu.fb_base;
    const uint32_t color = 0xff101018u;            // 深底
    const uint32_t depth_bits = fbits(1.0f);       // 深度清 1.0

    // 引擎配置只在第一条命令之前写一次(与 2D 的 SET_REG 同一约定: 不写就是复位值)
    auto cfg = [&](uint32_t off, uint32_t val) { return g.push(gpu::cmd::three_d_set_reg(off, val)); };
    if (!cfg(0x00, uint32_t(o.w)) || !cfg(0x04, uint32_t(o.h)) || !cfg(0x08, 0) || !cfg(0x0c, 0) ||
        !cfg(0x10, DEPTH_BASE) || !cfg(0x14, 2 /*LEQUAL*/) || !cfg(0x18, 1) ||
        !cfg(0x1c, uint32_t(o.cull_mode)) || !cfg(0x20, 0 /*不混合*/) ||
        !cfg(0x24, fbits(0.0f)) || !cfg(0x28, fbits(0.0f)) ||
        !cfg(0x2c, fbits(float(o.w))) || !cfg(0x30, fbits(float(o.h)))) {
        std::fprintf(stderr, "3D 寄存器命令排队失败: %s\n", g.error().c_str());
        return 1;
    }
    if (g.flush_and_wait() != 0) {
        std::fprintf(stderr, "3D 寄存器下发失败: %s\n", g.error().c_str());
        g.dump(stderr);
        return 1;
    }

    std::vector<uint32_t> verts;
    std::vector<uint32_t> fb(size_t(o.w) * size_t(o.h));
    std::vector<uint32_t> scaled;
    if (o.ascii) std::printf("\033[2J\033[?25l");

    using Clock = std::chrono::steady_clock;
#if defined(SIMU_HAVE_SDL)
    SDLViewer viewer;
    if (o.view && !viewer.init(o.w * o.scale, o.h * o.scale)) {
        std::fprintf(stderr, "SDL 初始化失败: %s(无显示环境时改用 --ascii 或 --ppm-dir)\n",
                     viewer.error() ? viewer.error() : "未知");
        return 1;
    }
    if (o.view) scaled.resize(size_t(o.w * o.scale) * size_t(o.h * o.scale));
#else
    if (o.view) {
        std::fprintf(stderr, "--view 需要 SDL2(编译时未找到), 请用 --ascii/--ppm-dir\n");
        return 1;
    }
#endif

    bool quit = false;
    const uint64_t c0 = gpu.stats.cycles;
    for (int frame = 0; !quit && (o.frames == 0 || frame < o.frames); ++frame) {
        const Clock::time_point t0 = Clock::now();
        const double ang = o.angle0 + double(frame) * o.rot_step;
        const double tilt = o.tilt + double(frame) * o.rotx_step;   // X 轴也逐帧转 ⇒ 双轴翻滚
        shade_vertices(ang, tilt, o.w, o.h, verts);
        if (!g.upload(verts, VTX_BASE)) {                // 顶点缓冲: 一次 36×32B 的写
            std::fprintf(stderr, "顶点上传失败\n");
            return 1;
        }
        if (!g.push(gpu::cmd::three_d_clear(color, depth_bits)) ||
            !g.push(gpu::cmd::three_d_draw(VTX_BASE, VTX_COUNT, 0, 0, false))) {
            std::fprintf(stderr, "3D 命令排队失败: %s\n", g.error().c_str());
            return 1;
        }
        const int rc = g.flush_and_wait();
        if (rc != 0) {
            std::fprintf(stderr, "第 %d 帧失败(rc=%d): %s\n", frame, rc, g.error().c_str());
            g.dump(stderr);
            return 1;
        }
        for (int y = 0; y < o.h; ++y)
            for (int x = 0; x < o.w; ++x)
                fb[size_t(y) * size_t(o.w) + size_t(x)] = port.peek(fb_base + uint32_t(y) * o.w * 4 + uint32_t(x) * 4);

        if (!o.ppm_dir.empty()) {
            char path[512];
            std::snprintf(path, sizeof path, "%s/frame_%04d.ppm", o.ppm_dir.c_str(), frame);
            demo::detail::write_ppm(path, fb, o.w, o.h);
        }
        if (frame == 0) {
            if (!o.dump_file.empty()) write_dump(o.dump_file, fb, fb_base);
            if (!o.script_file.empty()) write_script(o.script_file, o, verts, color, depth_bits);
        }
        if (o.view) {
            for (int y = 0; y < o.h * o.scale; ++y)
                for (int x = 0; x < o.w * o.scale; ++x)
                    scaled[size_t(y) * size_t(o.w * o.scale) + size_t(x)] =
                        fb[size_t(y / o.scale) * size_t(o.w) + size_t(x / o.scale)];
#if defined(SIMU_HAVE_SDL)
            viewer.update(scaled);
            viewer.render();
            if (!viewer.poll()) quit = true;
#endif
        }
        if (o.ascii) {
            std::printf("\033[H%s", demo::detail::ascii_frame(fb, o.w, o.h, o.ascii_cols, o.ascii_rows).c_str());
            std::printf("第 %d 帧  绕Y %.0f° 绕X %.0f°  三角形 %u  剔除模式 %d\n", frame + 1, ang, tilt,
                        VTX_COUNT / 3, o.cull_mode);
        }
        if (o.fps > 0) {                            // 限速: 引擎在参考模型里是即时的, 不限速会飞转
            const double ms = std::chrono::duration<double, std::milli>(Clock::now() - t0).count();
            const double target = 1000.0 / double(o.fps);
            if (ms < target) std::this_thread::sleep_for(std::chrono::duration<double, std::milli>(target - ms));
        }
    }
    if (o.ascii) std::printf("\033[?25h");

    const auto& s = cp.gfx3().stats();
    if (!o.quiet || o.stats) {
        std::printf("3D 引擎: %ux%u, 三角形 %llu(剔除 %llu, 丢弃 %llu), 像素 %llu(深度失败 %llu)\n",
                    cp.gfx3().fb_w(), cp.gfx3().fb_h(),
                    (unsigned long long)s.tris, (unsigned long long)s.tris_culled,
                    (unsigned long long)s.tris_rejected, (unsigned long long)s.px_draw,
                    (unsigned long long)s.px_zfail);
        std::printf("host 提交 %llu 条 3D 命令; 引擎工作不占 SM 发射槽(与 car.cpp 的 2D 路径同一结论)\n",
                    (unsigned long long)s.commands);
        std::printf("machine 周期 %llu(参考模型里引擎是即时的, 所以这几乎是 0)\n",
                    (unsigned long long)(gpu.stats.cycles - c0));
    }
    return 0;
}
