// sw/verify/cases_builtin.h —— 内置内核用例表(输入初始化 + 每帧参数 + 参考模型)
//
// 加一个内核: 在 sw/kernels/kernel_specs.h 里加常量区参数表(数据), 再在下面
// kCases[] 里加一项(行为)。两个前端(sim/simulator 与 sim/run-sim)都不用改。
//
// 这里的公式都是**按位**对齐内核实现的: 用同样的运算顺序(含单次舍入的 fma)、
// 同样的无符号比较(setp.ltu 语义)、同样的 lane 上限(idx = tid + wid*8 ⇒ 只有
// 前 warps*8 个元素会被写)。改公式前先看对应 .S 的指令序列, 否则尾位/边界会对不上。
#pragma once

#include "generated/gpu_config.h"
#include "kernels/sg_frame.h"
#include "verify/life.h"

#include "verify/kernel_case.h"

namespace gpu::verify::builtin {

constexpr uint32_t kMmN = 32;          // matmul 要求的方阵边长(与 matmul.S 一致)
constexpr uint32_t kLanesPerWarp = gpu::cfg::WARP_SIZE;  // 驱动契约: 每 warp 8 lane(defines.vh: WARP_SIZE)

// 内核按下标 i 并行: 只有前 warps*8 个元素有人写, 所以校验也只该查这么多
inline uint32_t active_count(uint32_t want, const Ctx& c) {
    if (c.lanes == 0) return want;
    return want < c.lanes ? want : c.lanes;
}

// ---------------------------------------------------------------------------
//  clear: 逐帧用"随时间变色"的颜色填满 N 个像素(没有输入缓冲);
//    第 0 帧颜色 = base_color,之后三通道以不同速度推进(见 clear_color)
// ---------------------------------------------------------------------------
inline void view_clear(Ctx& c) {
    if (c.fb_w == 0) c.fb_w = c.lanes ? c.lanes : 32;   // 一排 lanes 个像素
    if (c.fb_h == 0) c.fb_h = 1;
}

// clear 的逐帧颜色: 三通道各自走相位差为 base_ch 的三角波(与 clear.S 的整数运算逐位一致)
inline uint32_t clear_tri(uint32_t x) {
    const uint32_t s = ((x >> 8) & 1u) ? 0xFFu : 0u;   // 下降沿用 ~x&0xFF
    return (x ^ s) & 0xFFu;
}
inline uint32_t clear_color(uint32_t base, uint32_t frame, uint32_t speed) {
    const uint32_t t = frame * speed;
    const uint32_t r = clear_tri(t + ((base >> 16) & 0xFFu));
    const uint32_t g = clear_tri(2u * t + ((base >> 8) & 0xFFu));
    const uint32_t b = clear_tri(3u * t + (base & 0xFFu));
    return (base & 0xFF000000u) | (r << 16) | (g << 8) | b;
}

inline void frame_clear(Ctx& c) {
    c.params[12] = c.frame;   // host 每帧只改这一个字
}

inline int verify_clear(Ctx& c) {
    const uint32_t N = c.p(0, c.fb_w * c.fb_h);
    const uint32_t color = clear_color(c.p(4, 0xFF00FF00u), c.p(12, 0), c.p(16, 6));
    // clear 的内核里有跨 lane 的 stride 循环 ⇒ 全部 N 个像素都会被写, 校验全部
    const uint32_t n = N;
    uint32_t bad = 0, first = 0;
    for (uint32_t i = 0; i < n; ++i) {
        if (c.r(c.fb_base + i * 4) != color) {
            if (!bad) first = i;
            ++bad;
        }
    }
    if (bad) {
        c.log.error(fmt("clear 校验失败: %u/%u 个像素不符; 首个 @ 像素 %u(地址 0x%08x) = 0x%08x, 期望 0x%08x",
                        bad, n, first, c.fb_base + first * 4, c.r(c.fb_base + first * 4), color));
        return 1;
    }
    c.log.info(fmt("clear 校验通过: 帧缓冲 %u 个像素全部 = 0x%08x (frame %u)", n, color, c.p(12, 0)));
    return 0;
}

// ---------------------------------------------------------------------------
//  gouraud: 32 个顶点的仿射变换 + 颜色透传
//    输入顶点 {x=0.5i, y=0.25i, r=i, g=255-i, b=2i, a=255}, 每顶点 24 字节
// ---------------------------------------------------------------------------
inline void view_gouraud(Ctx& c) {
    if (!c.fb_base_given) c.fb_base = c.p(4, gpu::cfg::FB_BASE + 0x1000u);   // 输出顶点数组当画面看
    if (c.fb_w == 0) c.fb_w = 6;                              // 6 个字 = 一个顶点
    if (c.fb_h == 0) c.fb_h = active_count(kMmN, c);
}

inline void init_gouraud(Ctx& c) {
    const uint32_t in = c.p(0, gpu::cfg::FB_BASE);
    for (uint32_t i = 0; i < kMmN; ++i) {
        const uint32_t v[6] = {fbits(float(i) * 0.5f), fbits(float(i) * 0.25f), fbits(float(i)),
                               fbits(float(255 - i)), fbits(float(i * 2)), fbits(255.0f)};
        for (uint32_t j = 0; j < 6; ++j) c.w(in + (i * 6 + j) * 4, v[j]);
    }
    c.log.info(fmt("初始化顶点输入缓冲 0x%08x: 32 个顶点 {x=0.5i, y=0.25i, r=i, g=255-i, b=2i, a=255}", in));
}

inline int verify_gouraud(Ctx& c) {
    const uint32_t in = c.p(0, gpu::cfg::FB_BASE), out = c.p(4, gpu::cfg::FB_BASE + 0x1000u);
    const uint32_t N = active_count(c.p(8, kMmN), c);
    const float m00 = c.pf(12), m01 = c.pf(16), m10 = c.pf(20);
    const float m11 = c.pf(24), tx = c.pf(28), ty = c.pf(32);
    uint32_t bad = 0, first = 0;
    for (uint32_t i = 0; i < N; ++i) {
        const float x = as_fp(c.r(in + i * 24)), y = as_fp(c.r(in + i * 24 + 4));
        // 与内核完全相同的运算顺序(含单次舍入的 fma), 否则尾位对不上
        const float xe = std::fma(x, m00, y * m01) + tx;
        const float ye = std::fma(y, m11, x * m10) + ty;
        bool ok = c.r(out + i * 24) == fbits(xe) && c.r(out + i * 24 + 4) == fbits(ye);
        for (int ch = 2; ch < 6 && ok; ++ch)   // 颜色 4 个分量透传
            ok = c.r(out + i * 24 + uint32_t(ch) * 4) == c.r(in + i * 24 + uint32_t(ch) * 4);
        if (!ok) {
            if (!bad) first = i;
            ++bad;
        }
    }
    if (bad) {
        const uint32_t i = first;
        const float x = as_fp(c.r(in + i * 24)), y = as_fp(c.r(in + i * 24 + 4));
        c.log.error(fmt("gouraud 校验失败: %u/%u 个顶点不符; 首个顶点 %u: 输入 (%.6g, %.6g) "
                        "期望 (%.6g, %.6g), 得到 (0x%08x, 0x%08x)",
                        bad, N, i, double(x), double(y),
                        double(std::fma(x, m00, y * m01) + tx), double(std::fma(y, m11, x * m10) + ty),
                        c.r(out + i * 24), c.r(out + i * 24 + 4)));
        return 1;
    }
    c.log.info(fmt("gouraud 校验通过: %u 个顶点的仿射变换与颜色透传全部按位一致", N));
    return 0;
}

// ---------------------------------------------------------------------------
//  abs: 逐 lane 取绝对值。输入特意含 -0.0/+0.0/NaN 与正负交替 ⇒ 必然发散
// ---------------------------------------------------------------------------
inline void init_abs(Ctx& c) {
    const uint32_t base = c.p(0, gpu::cfg::FB_BASE);
    for (uint32_t i = 0; i < kMmN; ++i) {
        float x;
        if (i == 0)      x = -0.0f;
        else if (i == 1) x = 0.0f;
        else if (i == 2) x = std::numeric_limits<float>::quiet_NaN();
        else             x = float(int(i % 7) - 3) * (i & 1 ? -1.0f : 1.0f) + 0.25f;
        c.w(base + i * 4, fbits(x));
    }
    c.log.info(fmt("初始化 abs 输入缓冲 0x%08x: 32 个 FP32(含 -0.0/+0.0/NaN/正负交替 ⇒ 必然发散)", base));
}

inline int verify_abs(Ctx& c) {
    const uint32_t base = c.p(0, gpu::cfg::FB_BASE), N = active_count(c.p(4, kMmN), c);
    uint32_t bad = 0, first = 0;
    for (uint32_t i = 0; i < N; ++i) {
        const float x = as_fp(c.r(base + i * 4));
        const float e = (x < 0.0f) ? -x : x;   // 与内核的 setp.flt(x, +0.0f) 语义一致
        if (c.r(base + i * 4) != fbits(e)) {
            if (!bad) first = i;
            ++bad;
        }
    }
    if (bad) {
        c.log.error(fmt("abs 校验失败: %u/%u 个元素不符; 首个 i=%u 得到 0x%08x(%.6g)",
                        bad, N, first, c.r(base + first * 4), double(as_fp(c.r(base + first * 4)))));
        return 1;
    }
    c.log.info(fmt("abs 校验通过: %u 个元素与逐 lane 条件一致(-0.0 不算负、NaN 不被取负; "
                   "发散块只以完整 mask 写回一次)", N));
    return 0;
}

// ---------------------------------------------------------------------------
//  anim: 逐帧动画, 每帧只改 frame 与三种颜色(其余参数由 kernel_specs 给)
// ---------------------------------------------------------------------------
inline uint32_t hsv(double h, double s, double v) {
    h = std::fmod(h, 360.0);
    if (h < 0) h += 360.0;
    const double cc = v * s, x = cc * (1 - std::fabs(std::fmod(h / 60.0, 2.0) - 1)), m = v - cc;
    double r = 0, g = 0, b = 0;
    if (h < 60)       { r = cc; g = x; }
    else if (h < 120) { r = x; g = cc; }
    else if (h < 180) { g = cc; b = x; }
    else if (h < 240) { g = x; b = cc; }
    else if (h < 300) { r = x; b = cc; }
    else              { r = cc; b = x; }
    const uint32_t R = uint32_t((r + m) * 255.0 + 0.5);
    const uint32_t G = uint32_t((g + m) * 255.0 + 0.5);
    const uint32_t B = uint32_t((b + m) * 255.0 + 0.5);
    return 0xFF000000u | R << 16 | G << 8 | B;
}

inline void view_anim(Ctx& c) {
    if (c.fb_w == 0) c.fb_w = 32;
    if (c.fb_h == 0) c.fb_h = 32;
}

// anim 用 and/srl 从像素号里取 x/y ⇒ 必须方形且边长是 2 的幂
inline void canvas_anim(uint32_t* w, uint32_t* h, LogSink& log) {
    const auto pow2 = [](uint32_t v) { return v > 0 && (v & (v - 1)) == 0; };
    if (*w == *h && pow2(*w)) return;
    log.info(fmt("anim 内核要求方形、边长为 2 的幂的画布(用 and/srl 从像素号取 x/y);"
                 "把画布从 %ux%u 调整为 64x64(需要别的尺寸用 --fb 128x128 这类)", *w, *h));
    *w = *h = 64;
}

inline void frame_anim(Ctx& c) {
    const uint32_t w = c.fb_w ? c.fb_w : 32, h = c.fb_h ? c.fb_h : 32;
    // 注意: 键是**字节偏移**(与 PARAMS 命令的 dst 一致), 不是字下标
    c.params[0]  = w * h;                                  // N
    c.params[4]  = c.lanes ? c.lanes : 32;                 // stride_elems
    c.params[16] = w - 1;                                  // W_mask
    c.params[20] = uint32_t(std::log2(double(w)));         // H_shift
    c.params[12] = c.frame;                                // frame
    c.params[28] = hsv(double(c.frame % 360), 0.55, 0.22); // bg0
    c.params[32] = hsv(double((c.frame + 45) % 360), 0.80, 0.55);  // bg1
    c.params[36] = hsv(double((c.frame + 180) % 360), 0.90, 1.00); // box_color
    if (c.params.count(8) == 0) c.params[8] = c.fb_base;   // fb_base
}

inline int verify_anim(Ctx& c) {
    const uint32_t N = c.p(0, c.fb_w * c.fb_h), fb = c.p(8, c.fb_base);
    const uint32_t frame = c.p(12, 0), mask = c.p(16, 63), shift = c.p(20, 6), box = c.p(24, 12);
    const uint32_t bg0 = c.p(28, 0), bg1 = c.p(32, 0), boxc = c.p(36, 0);
    const uint32_t bx = (frame * 3) & mask, by = (frame * 2) & mask;
    uint32_t bad = 0, first = 0, first_exp = 0;
    for (uint32_t i = 0; i < N; ++i) {
        const uint32_t x = i & mask, y = i >> shift;
        uint32_t e = ((((x + y + frame * 4) >> 5) & 1) ? bg1 : bg0);
        if (((x - bx) & mask) + ((y - by) & mask) < box) e = boxc;
        if (c.r(fb + i * 4) != e) {
            if (!bad) { first = i; first_exp = e; }
            ++bad;
        }
    }
    if (bad) {
        c.log.error(fmt("anim 校验失败: %u/%u 个像素不符; 首个 像素 %u (x=%u y=%u) = 0x%08x, 期望 0x%08x",
                        bad, N, first, first & mask, first >> shift, c.r(fb + first * 4), first_exp));
        return 1;
    }
    c.log.info(fmt("anim 校验通过: %u 个像素与参考模型一致(帧 %u; 条纹 32 像素 + 半径 %u 的菱形块)",
                   N, frame, box));
    return 0;
}

// ---------------------------------------------------------------------------
//  matmul: A(列主序) × B(行主序) ⇒ C(行主序), 输入是小整数 ⇒ 结果可按位比较
// ---------------------------------------------------------------------------
inline void view_matmul(Ctx& c) {
    if (!c.fb_base_given) c.fb_base = c.p(8, gpu::cfg::FB_BASE + 0x2000u);   // C 当画面看
    if (c.fb_w == 0) c.fb_w = kMmN;
    if (c.fb_h == 0) c.fb_h = kMmN;
}

inline void init_matmul(Ctx& c) {
    const uint32_t A = c.p(0, gpu::cfg::FB_BASE), B = c.p(4, gpu::cfg::FB_BASE + 0x1000u);
    for (uint32_t kk = 0; kk < kMmN; ++kk) {
        for (uint32_t i = 0; i < kMmN; ++i) {      // A[k][i], 列主序 ⇒ 偏移 (k*M + i)
            const float a = float((i * 7 + kk * 3) % 5) - 2.0f;
            c.w(A + (kk * kMmN + i) * 4, fbits(a));
        }
        for (uint32_t j = 0; j < kMmN; ++j) {      // B[k][j], 行主序 ⇒ 偏移 (k*N + j)
            const float b = float((j * 5 + kk * 2) % 7) - 3.0f;
            c.w(B + (kk * kMmN + j) * 4, fbits(b));
        }
    }
    c.log.info(fmt("初始化 A(列主序 0x%08x)与 B(行主序 0x%08x): 输入是小整数 ⇒ 参考结果可按位比较",
                   A, B));
}

inline int verify_matmul(Ctx& c) {
    const uint32_t A = c.p(0, gpu::cfg::FB_BASE), B = c.p(4, gpu::cfg::FB_BASE + 0x1000u), C = c.p(8, gpu::cfg::FB_BASE + 0x2000u);
    const uint32_t rows = active_count(kMmN, c);
    uint32_t bad = 0, first = 0;
    for (uint32_t i = 0; i < rows; ++i) {
        for (uint32_t j = 0; j < kMmN; ++j) {
            float acc = 0.0f;
            for (uint32_t kk = 0; kk < kMmN; ++kk)
                acc = std::fma(as_fp(c.r(A + (kk * kMmN + i) * 4)),
                               as_fp(c.r(B + (kk * kMmN + j) * 4)), acc);
            if (c.r(C + (i * kMmN + j) * 4) != fbits(acc)) {
                if (!bad) first = i * kMmN + j;
                ++bad;
            }
        }
    }
    if (bad) {
        c.log.error(fmt("matmul 校验失败: %u/%u 个元素不符; 首个 C[%u][%u] = 0x%08x(%.6g)",
                        bad, rows * kMmN, first / kMmN, first % kMmN, c.r(C + first * 4),
                        double(as_fp(c.r(C + first * 4)))));
        return 1;
    }
    c.log.info(fmt("matmul 校验通过: C=A×B 的 %u 个元素全部按位一致(%u×%u×%u = %u 次 MAC)",
                   rows * kMmN, rows, kMmN, kMmN, rows * kMmN * kMmN));
    return 0;
}

inline void canvas_sg(uint32_t* w, uint32_t* h, LogSink&) {
    if (!*w) *w = 64;
    if (!*h) *h = 40;
}

inline void frame_sg(Ctx& c) {
    const auto words = gpu::sg::frame_params(c.fb_w, c.fb_h, c.lanes, c.frame);
    for (uint32_t i = 0; i < words.size(); ++i) c.params[i * 4] = words[i];
}

inline int verify_life(Ctx& c) {
    const auto error = check_life(c.reference, c.fb_w, c.fb_h, c.frame,
                                  [&](uint32_t i) { return c.r(c.fb_base + i * 4); });
    if (!error.empty()) { c.log.error(error); return 1; }
    c.log.info(fmt("life 校验通过，第 %u 帧 %u×%u 个像素逐字一致", c.frame, c.fb_w, c.fb_h));
    return 0;
}

// 用整数坐标直接判定经纬交错顺序，独立检查 SG 的矩阵变换和颜色字段。
inline int verify_weave(Ctx& c) {
    const uint32_t w = c.fb_w, h = c.fb_h;
    if (!w || !h || w != c.p(0, w) || h != c.p(4, h)) {
        c.log.error("weave 的 width 和 height 需要与 --fb 一致");
        return 1;
    }
    const auto ribbon = [](uint32_t d, uint32_t color) {
        const uint32_t half = (color >> 1) & 0x007f7f7fu;
        if (d == 1) return half | 0xff808080u;
        if (d == 0 || d >= 10) return half | 0xff000000u;
        return color;
    };
    const uint32_t warp = c.p(12, 0), weft = c.p(16, 0), ground = c.p(20, 0);
    for (uint32_t y = 0; y < h; ++y) {
        for (uint32_t x = 0; x < w; ++x) {
            const uint32_t u = x + y, v = y - x;
            const bool over = (u / 16 + v / 16) % 2 == 0;
            uint32_t expected = ground;
            if (v % 16 < 12) expected = ribbon(v % 16, weft);
            if (u % 16 < 12 && (over || v % 16 >= 12)) expected = ribbon(u % 16, warp);
            const uint32_t actual = c.r(c.fb_base + (y * w + x) * 4);
            if (actual != expected) {
                c.log.error(fmt("weave 校验失败，像素 (%u,%u) 得到 0x%08x，期望 0x%08x",
                                x, y, actual, expected));
                return 1;
            }
        }
    }
    c.log.info(fmt("weave 校验通过，%u×%u 个像素逐字一致", w, h));
    return 0;
}

// SG 落日示例。用标量公式独立复算圆边、颜色插值和 ARGB8888 打包。
inline int verify_sunset(Ctx& c) {
    const uint32_t w = c.p(0, c.fb_w), h = c.p(4, c.fb_h);
    if (!w || !h || w != c.fb_w || h != c.fb_h) {
        c.log.error("sunset 的 width 和 height 需要与 --fb 一致");
        return 1;
    }
    auto mix = [](float x, float y, float t) { return x + (y - x) * t; };
    auto byte = [](float x) { return uint32_t(x * 255.0f + 0.5f); };
    const float radius = h * 0.28f;
    const float lo = radius - 0.5f, hi = radius + 0.5f;
    for (uint32_t y = 0; y < h; ++y) {
        const float t = (y + 0.5f) / h;
        const float dy = y + 0.5f - h * 0.47f;
        const float r = mix(0.13f, 1.0f, t), g = mix(0.08f, 0.31f, t), b = mix(0.35f, 0.28f, t);
        const bool water = t > 0.62f;
        for (uint32_t x = 0; x < w; ++x) {
            const float dx = x + 0.5f - w * 0.5f;
            const float u = (std::sqrt(dx * dx + dy * dy) - lo) / (hi - lo);
            const float edge = std::fmin(1.0f, std::fmax(0.0f, u));
            const float mask = water && y % 3 ? 0.0f : 1.0f - edge * edge * (3.0f - 2.0f * edge);
            const uint32_t red = byte(mix(water ? b * 0.42f : r, 1.0f, mask));
            const uint32_t green = byte(mix(water ? g * 0.48f : g, 0.9f - t * 0.4f, mask));
            const uint32_t blue = byte(mix(water ? r * 0.65f : b, 0.32f, mask));
            const uint32_t expected = 0xff000000u | (red << 16) | (green << 8) | blue;
            const uint32_t actual = c.r(c.fb_base + (y * w + x) * 4);
            if (actual != expected) {
                c.log.error(fmt("sunset 校验失败，像素 (%u,%u) 得到 0x%08x，期望 0x%08x",
                                x, y, actual, expected));
                return 1;
            }
        }
    }
    c.log.info(fmt("sunset 校验通过，%u×%u 个像素逐字一致", w, h));
    return 0;
}

// ---------------------------------------------------------------------------
//  表: 名字与镜像同名(build/<name>.bin)
// ---------------------------------------------------------------------------
inline const Case kCases[] = {
    {"sg_frame", canvas_sg,    nullptr,      nullptr,      frame_sg,    nullptr},
    {"life",     canvas_sg,    nullptr,      nullptr,      frame_sg,    verify_life},
    {"ripple",   canvas_sg,    nullptr,      nullptr,      frame_sg,    nullptr},
    {"sunset",   canvas_sg,    nullptr,      nullptr,      nullptr,     verify_sunset},
    {"weave",    canvas_sg,    nullptr,      nullptr,      nullptr,     verify_weave},
    {"clear",    nullptr,      view_clear,   nullptr,      frame_clear, verify_clear},
    {"gouraud",  nullptr,      view_gouraud, init_gouraud, nullptr,     verify_gouraud},
    {"abs",      nullptr,      nullptr,      init_abs,     nullptr,     verify_abs},
    {"anim",     canvas_anim,  view_anim,    nullptr,      frame_anim,  verify_anim},
    {"matmul",   nullptr,      view_matmul,  init_matmul,  nullptr,     verify_matmul},
};

}  // namespace gpu::verify::builtin

namespace gpu::verify {

inline bool is_sg_frame(const char* name) {
    const Case* c = find(name);
    return c && c->frame_params == builtin::frame_sg;
}

inline const Case* case_table(size_t* n) {
    if (n) *n = sizeof(builtin::kCases) / sizeof(builtin::kCases[0]);
    return builtin::kCases;
}

}  // namespace gpu::verify
