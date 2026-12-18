// sw/demo/d3d.hpp —— 3D demo 的公共框架(GFX.md §10)
//
// 三个 3D demo(cube / pyramid / blocks / split)共用这里的:
//   矩阵与相机      —— host 侧做 模型变换 + 相机平移, 输出**裁剪空间齐次**顶点
//   Frame           —— 引擎配置(13 条 3D_SET_REG) + 每帧 upload/clear/draw/flush
//   View            —— --view(SDL2) / --ascii / --ppm-dir 三种显示 + 限速
//   Scene           —— 一键跑帧循环(渲染 + 显示 + 落盘 + 写等价脚本)
//
// 为什么 CPU 只做矩阵变换: 引擎的输入端就是齐次坐标(GFX.md §10.2), 透视除法、视口映射、
// 剔除、深度、透视校正插值全在引擎里 —— 这正是"固定功能 3D 单元"该干的事。
#pragma once

#include "cp.hpp"
#include "machine.hpp"
#include "sdl_show.hpp"
#include "sim_port.hpp"

#include "api/gpu_api.h"
#include "demo.hpp"

#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <sys/stat.h>
#include <thread>
#include <vector>

namespace d3d {

// ─────────────────────────────── 基础 ───────────────────────────────

constexpr uint32_t kFbBase    = gpu::cfg::FB_BASE;   // 帧缓冲(与 Machine::fb_base 一致)
constexpr uint32_t kVtxBase   = gpu::cfg::DDR_BASE;   // 顶点缓冲(DDR, ≥MMIO_END 且 4B 对齐)
constexpr uint32_t kVtxBase2  = gpu::cfg::DDR_BASE + 0x4000u;   // 第二块顶点缓冲(分屏 demo: 一份几何画两次)
constexpr uint32_t kDepthBase = gpu::cfg::DDR_BASE + 0x100000u;   // 深度缓冲
constexpr uint32_t kVtxBytes  = 32;            // 8 × f32: x,y,z,w,r,g,b,a

// 3D 命令的长度(GFX.md §10.4)
constexpr int kLenSetReg = 4, kLenClear = 6, kLenDraw = 8;

struct V3 {
    double x = 0, y = 0, z = 0;
};

inline V3 operator+(const V3& a, const V3& b) { return {a.x + b.x, a.y + b.y, a.z + b.z}; }
inline V3 operator-(const V3& a, const V3& b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }
inline V3 operator*(const V3& a, double s) { return {a.x * s, a.y * s, a.z * s}; }
inline V3 cross(const V3& a, const V3& b) {
    return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x};
}
inline double dot(const V3& a, const V3& b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
inline double norm(const V3& a) { return std::sqrt(dot(a, a)); }
inline V3 unit(const V3& a) {
    const double n = norm(a);
    return n > 0 ? a * (1.0 / n) : a;
}

// 行主序 4×4(只用于生成模型矩阵; 相机只做平移, 所以没有一般化的视图矩阵)
struct Mat {
    double m[16];

    static Mat ident() {
        Mat r{};
        for (int i = 0; i < 4; ++i) r.m[i * 4 + i] = 1.0;
        return r;
    }
    Mat operator*(const Mat& o) const {
        Mat r{};
        for (int i = 0; i < 4; ++i)
            for (int j = 0; j < 4; ++j) {
                double s = 0;
                for (int k = 0; k < 4; ++k) s += m[i * 4 + k] * o.m[k * 4 + j];
                r.m[i * 4 + j] = s;
            }
        return r;
    }
    // 点(隐式 w=1)变换
    V3 point(const V3& p) const {
        return {m[0] * p.x + m[1] * p.y + m[2] * p.z + m[3],
                m[4] * p.x + m[5] * p.y + m[6] * p.z + m[7],
                m[8] * p.x + m[9] * p.y + m[10] * p.z + m[11]};
    }
    // 方向(隐式 w=0)变换 —— 法线用
    V3 dir(const V3& d) const {
        return {m[0] * d.x + m[1] * d.y + m[2] * d.z,
                m[4] * d.x + m[5] * d.y + m[6] * d.z,
                m[8] * d.x + m[9] * d.y + m[10] * d.z};
    }
};

inline Mat rot_x(double deg) {
    const double a = deg * M_PI / 180.0, c = std::cos(a), s = std::sin(a);
    Mat r = Mat::ident();
    r.m[5] = c;  r.m[6] = -s;
    r.m[9] = s;  r.m[10] = c;
    return r;
}
inline Mat rot_y(double deg) {
    const double a = deg * M_PI / 180.0, c = std::cos(a), s = std::sin(a);
    Mat r = Mat::ident();
    r.m[0] = c;  r.m[2] = s;
    r.m[8] = -s; r.m[10] = c;
    return r;
}
inline Mat rot_z(double deg) {
    const double a = deg * M_PI / 180.0, c = std::cos(a), s = std::sin(a);
    Mat r = Mat::ident();
    r.m[0] = c;  r.m[1] = -s;
    r.m[4] = s;  r.m[5] = c;
    return r;
}

// ─────────────────────────────── 相机 ───────────────────────────────

// 相机固定在 +z 轴上朝 −z 看: 视图变换 = 平移(0,0,−dist)。
// 投影按 GFX.md §10.5.2 的约定输出**裁剪空间**: w = −z_view(所以近处的点 w 小)。
struct Cam {
    double fov_deg = 60.0;
    double near_z = 1.0, far_z = 10.0;
    double dist = 4.0;              // 相机到世界原点的距离

    double f() const { return 1.0 / std::tan(fov_deg * M_PI / 360.0); }
    // GL 的深度映射: z_clip = A·z + B(把 [−near,−far] 映到 [−w,w])
    double A() const { return (far_z + near_z) / (near_z - far_z); }
    double B() const { return 2.0 * far_z * near_z / (near_z - far_z); }

    // 世界坐标 → 裁剪空间齐次坐标
    void project(const V3& w, double aspect, double* out) const {
        const double vz = w.z - dist;          // 视图空间 z(前方为负)
        const double f = this->f();
        out[0] = (f / aspect) * w.x;
        out[1] = f * w.y;
        out[2] = A() * vz + B();
        out[3] = -vz;                          // w = −z_view > 0
    }
};

inline uint32_t fbits(float v) {
    uint32_t u = 0;
    std::memcpy(&u, &v, 4);
    return u;
}

// ─────────────────────────────── 几何 ───────────────────────────────

struct Tri {
    V3 a, b, c;            // 世界坐标
    uint32_t color = 0xffffffffu;   // ARGB8888(格式由 Frame::fmt 决定)
};

struct Mesh {
    std::vector<Tri> tris;

    void quad(const V3& p0, const V3& p1, const V3& p2, const V3& p3, uint32_t color) {
        tris.push_back({p0, p1, p2, color});
        tris.push_back({p0, p2, p3, color});
    }
    // 轴对齐立方体(外向逆时针), faces 位掩码可选只画部分面: bit0 +x, 1 −x, 2 +y, 3 −y, 4 +z, 5 −z
    void box(const V3& c, double h, uint32_t color, uint32_t faces = 0x3f);
};

inline void Mesh::box(const V3& c, double h, uint32_t color, uint32_t faces) {
    const V3 lo{c.x - h, c.y - h, c.z - h}, hi{c.x + h, c.y + h, c.z + h};
    const V3 a{lo.x, lo.y, lo.z}, b{hi.x, lo.y, lo.z}, d{hi.x, hi.y, lo.z}, e{lo.x, hi.y, lo.z};
    const V3 f{lo.x, lo.y, hi.z}, g{hi.x, lo.y, hi.z}, j{hi.x, hi.y, hi.z}, k{lo.x, hi.y, hi.z};
    if (faces & (1u << 4)) quad(f, g, j, k, color);   // +z
    if (faces & (1u << 5)) quad(b, a, e, d, color);   // −z
    if (faces & (1u << 0)) quad(g, b, d, j, color);   // +x
    if (faces & (1u << 1)) quad(a, f, k, e, color);   // −x
    if (faces & (1u << 2)) quad(k, j, d, e, color);   // +y
    if (faces & (1u << 3)) quad(a, b, g, f, color);   // −y
}

// ─────────────────────────────── Frame ───────────────────────────────

// 引擎配置 + 每帧"上传顶点 → 清屏 → 画"。
class Frame {
public:
    Frame(gpu::api::Gpu& g, gpu::driver::CpPort& port, simu::CommandProcessor& cp, int w, int h)
        : g_(g), port_(port), cp_(cp), w_(w), h_(h) {}

    int w() const { return w_; }
    int h() const { return h_; }

    int      fmt = 0;              // 0 = ARGB8888, 1 = RGB565
    int      depth_test = 2;       // 0 ALWAYS / 1 LESS / 2 LEQUAL
    int      depth_write = 1;
    int      cull = 2;             // 0 不剔 / 1 丢 area<0 / 2 丢 area>0(屏幕 Y 向下时的正确背面剔除)
    int      blend = 0;            // 0 不混合 / 1 alpha / 2 相加
    bool     clip = false;         // 3D_DRAW 的 flags bit0: 用 SCISSOR_* 裁剪(§10.5.6)
    uint32_t clear_color = 0xff101018u;
    float    clear_depth = 1.0f;
    int      vp_x = 0, vp_y = 0, vp_w = 0, vp_h = 0;     // 0 = 全屏
    int      sc_x = 0, sc_y = 0, sc_w = 0, sc_h = 0;     // 0 = 全屏

    const std::string& error() const { return g_.error(); }

    // 13 条 3D_SET_REG(引擎复位值不是"能画"的状态, 所以每个 demo 都显式配一遍)
    bool configure() {
        if (!reg(0x00, uint32_t(w_)) || !reg(0x04, uint32_t(h_)) || !reg(0x08, 0) ||
            !reg(0x0c, uint32_t(fmt)) || !reg(0x10, kDepthBase) || !reg(0x14, uint32_t(depth_test)) ||
            !reg(0x18, uint32_t(depth_write)) || !reg(0x1c, uint32_t(cull)) ||
            !reg(0x20, uint32_t(blend)) || !reg(0x24, fbits(float(vp_x))) ||
            !reg(0x28, fbits(float(vp_y))) || !reg(0x2c, fbits(float(vp_w ? vp_w : w_))) ||
            !reg(0x30, fbits(float(vp_h ? vp_h : h_))))
            return false;
        if (!reg(0x34, uint32_t(sc_x)) || !reg(0x38, uint32_t(sc_y)) ||
            !reg(0x3c, uint32_t(sc_w ? sc_w : w_)) || !reg(0x40, uint32_t(sc_h ? sc_h : h_)))
            return false;
        return g_.flush_and_wait() == 0;
    }

    // 一帧: 顶点上传 → 3D_CLEAR → 3D_DRAW → flush。顶点已在裁剪空间。
    bool draw(const std::vector<uint32_t>& clip_verts) {
        if (!upload(clip_verts) || !clear()) return false;
        if (!draw_verts(uint32_t(clip_verts.size() / 8))) return false;
        return g_.flush_and_wait() == 0;
    }

    // 拆开的三步(分屏对比这类"一帧里换寄存器再画一遍"的场景要用)
    bool upload(const std::vector<uint32_t>& clip_verts, uint32_t addr = kVtxBase) {
        return g_.upload(clip_verts, addr);
    }
    bool clear() { return g_.push(gpu::cmd::three_d_clear(clear_color, fbits(clear_depth))); }
    bool draw_verts(uint32_t n, uint32_t addr = kVtxBase) {
        // 第 3 个参数是**顶点格式**(§10.2 只有 0 = 8×f32), 不是像素格式(像素格式在寄存器 0x0C)
        return g_.push(gpu::cmd::three_d_draw(addr, n, 0, 0, clip));
    }
    bool flush() { return g_.flush_and_wait() == 0; }

    // 只改寄存器(分屏对比时用: 同一帧里换 depth_test / scissor)
    bool reg(uint32_t off, uint32_t val) { return g_.push(gpu::cmd::three_d_set_reg(off, val)); }

    // 每像素字节数: ARGB8888 = 4, RGB565 = 2(GFX.md §2.2)
    uint32_t bpp() const { return fmt == 1 ? 2u : 4u; }
    size_t fb_words() const { return size_t(w_) * size_t(h_) * bpp() / 4u; }

    // 读回**原始帧缓冲字**(落盘/与参考模型对拍用: RGB565 时两个字装 4 个像素)
    void read_back_raw(std::vector<uint32_t>& words) const {
        words.resize(fb_words());
        for (size_t i = 0; i < words.size(); ++i) words[i] = port_.peek(kFbBase + uint32_t(i) * 4u);
    }

    // 读回成每像素一个 0xAARRGGBB(显示用; RGB565 就地展开, α 补 1.0)
    void read_back(std::vector<uint32_t>& px) const {
        std::vector<uint32_t> w;
        read_back_raw(w);
        px.resize(size_t(w_) * size_t(h_));
        for (size_t i = 0; i < px.size(); ++i) {
            if (fmt == 1) {
                const uint32_t word = w[i / 2];
                const uint32_t v = (i & 1) ? (word >> 16) : (word & 0xFFFFu);
                const uint32_t r5 = (v >> 11) & 0x1F, g6 = (v >> 5) & 0x3F, b5 = v & 0x1F;
                px[i] = 0xFF000000u | ((r5 * 255u / 31u) << 16) | ((g6 * 255u / 63u) << 8) | (b5 * 255u / 31u);
            } else {
                px[i] = w[i];
            }
        }
    }

    // 写一条等价的 cp-script(可喂 tests/gfx3d_ref.py 逐像素对拍)
    // 只写"13+4 条 3D_SET_REG"(分屏那种一帧里换寄存器再画一遍的脚本要自己拼)
    void write_regs(FILE* f) const {
        std::fprintf(f, "# %dx%d fmt=%d depth_test=%d depth_write=%d cull=%d blend=%d\n", w_, h_, fmt,
                     depth_test, depth_write, cull, blend);
        const struct { uint32_t off; uint32_t val; } regs[] = {
            {0x00, uint32_t(w_)}, {0x04, uint32_t(h_)}, {0x08, 0}, {0x0c, uint32_t(fmt)},
            {0x10, kDepthBase}, {0x14, uint32_t(depth_test)}, {0x18, uint32_t(depth_write)},
            {0x1c, uint32_t(cull)}, {0x20, uint32_t(blend)}, {0x24, fbits(float(vp_x))},
            {0x28, fbits(float(vp_y))}, {0x2c, fbits(float(vp_w ? vp_w : w_))},
            {0x30, fbits(float(vp_h ? vp_h : h_))}, {0x34, uint32_t(sc_x)}, {0x38, uint32_t(sc_y)},
            {0x3c, uint32_t(sc_w ? sc_w : w_)}, {0x40, uint32_t(sc_h ? sc_h : h_)}};
        for (const auto& r : regs) std::fprintf(f, "3dsetreg 0x%02x 0x%08x\n", r.off, r.val);
    }
    void write_clear(FILE* f) const {
        std::fprintf(f, "3dclear 0x%08x 0x%08x\n", clear_color, fbits(clear_depth));
    }
    void write_draw(FILE* f, const std::vector<uint32_t>& clip_verts, uint32_t addr = kVtxBase) const {
        std::fprintf(f, "mem 0x%08x", addr);
        for (uint32_t v : clip_verts) std::fprintf(f, " 0x%08x", v);
        std::fprintf(f, "\n3ddraw 0x%08x %u %d\n", addr, uint32_t(clip_verts.size() / 8), clip ? 1 : 0);
    }

    bool write_script(const std::string& path, const std::vector<uint32_t>& clip_verts,
                      uint32_t addr = kVtxBase) const {
        FILE* f = std::fopen(path.c_str(), "w");
        if (!f) return false;
        write_regs(f);
        write_clear(f);
        write_draw(f, clip_verts, addr);
        std::fprintf(f, "doorbell\n");
        std::fclose(f);
        return true;
    }

    const simu::G3Stats& stats() const { return cp_.gfx3().stats(); }

private:
    gpu::api::Gpu& g_;
    gpu::driver::CpPort& port_;
    simu::CommandProcessor& cp_;
    int w_, h_;
};

// ──────────────────────────── 顶点着色 → 顶点流 ────────────────────────────

// 把一个世界空间三角形变成 8 个 f32(裁剪空间 + 颜色), 追加到 out。
// 颜色按面法线做一点漫反射, 让 demo 的立体感来自几何本身(引擎只做插值)。
inline void emit_tri(const Tri& t, const Mat& model, const Cam& cam, double aspect, const V3& light,
                     std::vector<uint32_t>& out) {
    const V3 a = model.point(t.a), b = model.point(t.b), c = model.point(t.c);
    const V3 n = unit(cross(b - a, c - a));
    const double lam = 0.45 + 0.55 * std::fabs(dot(n, unit(light)));   // 双面光照, 0.45..1.0
    const uint32_t ca = uint32_t(t.color >> 24) & 0xFFu;
    const float r = float((t.color >> 16) & 0xFFu) / 255.0f * float(lam);
    const float g = float((t.color >> 8) & 0xFFu) / 255.0f * float(lam);
    const float bl = float(t.color & 0xFFu) / 255.0f * float(lam);
    for (const V3& p : {a, b, c}) {
        double cl[4];
        cam.project(p, aspect, cl);
        out.push_back(fbits(float(cl[0])));
        out.push_back(fbits(float(cl[1])));
        out.push_back(fbits(float(cl[2])));
        out.push_back(fbits(float(cl[3])));
        out.push_back(fbits(r));
        out.push_back(fbits(g));
        out.push_back(fbits(bl));
        out.push_back(fbits(float(ca) / 255.0f));
    }
}

inline void build(const Mesh& mesh, const Mat& model, const Cam& cam, double aspect, const V3& light,
                  std::vector<uint32_t>& out) {
    out.clear();
    for (const Tri& t : mesh.tris) emit_tri(t, model, cam, aspect, light, out);
}

// ─────────────────────────────── 显示 ───────────────────────────────

// --view / --ascii / --ppm-dir / 限速。与 demo.hpp 的其它 demo 保持同样的观感。
struct View {
    bool view = false, ascii = false;
    int scale = 6, fps = 30, ascii_cols = 64, ascii_rows = 24;
    std::string ppm_dir;
    int ppm_from = 0;                 // 从第几帧开始写 PPM(动画 demo 常常只想看后面几帧)

#if defined(SIMU_HAVE_SDL)
    SDLViewer sdl;
#endif
    std::vector<uint32_t> scaled;

    bool init(int w, int h, const char* who) {
        if (!ppm_dir.empty() && ::mkdir(ppm_dir.c_str(), 0755) != 0 && errno != EEXIST) {
            std::fprintf(stderr, "%s: 建目录 %s 失败\n", who, ppm_dir.c_str());
            return false;
        }
        if (ascii) std::printf("\033[2J\033[?25l");
#if defined(SIMU_HAVE_SDL)
        if (view) {
            if (!sdl.init(w * scale, h * scale)) {
                std::fprintf(stderr, "SDL 初始化失败: %s(无显示环境时改用 --ascii 或 --ppm-dir)\n",
                             sdl.error() ? sdl.error() : "未知");
                return false;
            }
            scaled.resize(size_t(w * scale) * size_t(h * scale));
        }
#else
        if (view) {
            std::fprintf(stderr, "--view 需要 SDL2(编译时未找到), 请用 --ascii/--ppm-dir\n");
            return false;
        }
#endif
        return true;
    }

    // 返回 false 表示用户关窗(调用方退出循环)
    bool show(const std::vector<uint32_t>& fb, int w, int h, int frame, const char* caption) {
        if (view) {
            for (int y = 0; y < h * scale; ++y)
                for (int x = 0; x < w * scale; ++x)
                    scaled[size_t(y) * size_t(w * scale) + size_t(x)] =
                        fb[size_t(y / scale) * size_t(w) + size_t(x / scale)];
#if defined(SIMU_HAVE_SDL)
            sdl.update(scaled);
            sdl.render();
            if (!sdl.poll()) return false;
#endif
        }
        if (ascii) {
            std::printf("\033[H%s%s\n", demo::detail::ascii_frame(fb, w, h, ascii_cols, ascii_rows).c_str(),
                        caption);
        }
        if (!ppm_dir.empty() && frame >= ppm_from) {
            char path[512];
            std::snprintf(path, sizeof path, "%s/frame_%04d.ppm", ppm_dir.c_str(), frame);
            if (!demo::detail::write_ppm(path, fb, w, h)) {
                std::fprintf(stderr, "写 %s 失败\n", path);
                return false;
            }
        }
        return true;
    }

    // 限速: 参考模型里引擎是即时的, 不限速会飞转
    void pace(std::chrono::steady_clock::time_point t0) const {
        if (fps <= 0) return;
        const double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
        const double target = 1000.0 / double(fps);
        if (ms < target)
            std::this_thread::sleep_for(std::chrono::duration<double, std::milli>(target - ms));
    }

    void close() const {
        if (ascii) std::printf("\033[?25h");
    }
};

// 写"地址 值"两列的帧缓冲转储(与 `simulator --dump` 同格式; 这里写原始字)
inline bool write_dump(const std::string& path, const std::vector<uint32_t>& words) {
    FILE* f = std::fopen(path.c_str(), "w");
    if (!f) return false;
    for (size_t i = 0; i < words.size(); ++i)
        std::fprintf(f, "0x%08x 0x%08x\n", kFbBase + uint32_t(i) * 4u, words[i]);
    std::fclose(f);
    return true;
}

// 3D demo 通用的"结果/统计"打印
inline void report(const Frame& fr, uint64_t cycles, bool quiet_extra) {
    const simu::G3Stats& s = fr.stats();
    std::printf("3D 引擎: %dx%d, 三角形 %llu(剔除 %llu, 丢弃 %llu), 像素 %llu(深度失败 %llu)\n",
                fr.w(), fr.h(), (unsigned long long)s.tris, (unsigned long long)s.tris_culled,
                (unsigned long long)s.tris_rejected, (unsigned long long)s.px_draw,
                (unsigned long long)s.px_zfail);
    if (!quiet_extra)
        std::printf("host 提交 %llu 条 3D 命令; engine 工作在引擎里, 不占 SM 发射槽; machine 周期 %llu\n",
                    (unsigned long long)s.commands, (unsigned long long)cycles);
}

}  // namespace d3d
