// sw/verify/cases_builtin.h —— 内置内核用例表(输入初始化 + 每帧参数 + 参考模型)
//
// 加一个内核: 在 sw/kernels/kernel_specs.h 里加常量区参数表(数据), 再在下面
// kCases[] 里加一项(行为)。两个前端(sim/simulator 与 sim/run-sim)都不用改。
//
// 这里的公式都是**按位**对齐内核实现的: 用同样的运算顺序(含单次舍入的 fma)、
// 同样的无符号比较(setp.ltu 语义)、同样的 lane 上限(idx = tid + wid*8 ⇒ 只有
// 前 warps*8 个元素会被写)。改公式前先看对应 .S 的指令序列, 否则尾位/边界会对不上。
#pragma once

#include "verify/kernel_case.h"

namespace gpu::verify::builtin {

constexpr uint32_t kMmN = 32;          // matmul 要求的方阵边长(与 matmul.S 一致)
constexpr uint32_t kLanesPerWarp = 8;  // 驱动契约: 每 warp 8 lane(defines.vh: WARP_SIZE)

// 内核按下标 i 并行: 只有前 warps*8 个元素有人写, 所以校验也只该查这么多
inline uint32_t active_count(uint32_t want, const Ctx& c) {
    if (c.lanes == 0) return want;
    return want < c.lanes ? want : c.lanes;
}

// ---------------------------------------------------------------------------
//  clear: 把 N 个像素写成同一个颜色(纯 memset, 没有输入缓冲)
// ---------------------------------------------------------------------------
inline void view_clear(Ctx& c) {
    if (c.fb_w == 0) c.fb_w = c.lanes ? c.lanes : 32;   // 一排 lanes 个像素
    if (c.fb_h == 0) c.fb_h = 1;
}

inline int verify_clear(Ctx& c) {
    const uint32_t N = c.p(0, c.fb_w * c.fb_h), color = c.p(4, 0xFF00FF00u);
    // N 是"应当被写成该颜色"的像素数; 但内核按下标并行, 只有前 lanes 个有人写
    const uint32_t n = active_count(N, c);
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
    c.log.info(fmt("clear 校验通过: 帧缓冲 %u 个像素全部 = 0x%08x", n, color));
    return 0;
}

// ---------------------------------------------------------------------------
//  gouraud: 32 个顶点的仿射变换 + 颜色透传
//    输入顶点 {x=0.5i, y=0.25i, r=i, g=255-i, b=2i, a=255}, 每顶点 24 字节
// ---------------------------------------------------------------------------
inline void view_gouraud(Ctx& c) {
    if (!c.fb_base_given) c.fb_base = c.p(4, 0x1000'1000u);   // 输出顶点数组当画面看
    if (c.fb_w == 0) c.fb_w = 6;                              // 6 个字 = 一个顶点
    if (c.fb_h == 0) c.fb_h = active_count(kMmN, c);
}

inline void init_gouraud(Ctx& c) {
    const uint32_t in = c.p(0, 0x1000'0000u);
    for (uint32_t i = 0; i < kMmN; ++i) {
        const uint32_t v[6] = {fbits(float(i) * 0.5f), fbits(float(i) * 0.25f), fbits(float(i)),
                               fbits(float(255 - i)), fbits(float(i * 2)), fbits(255.0f)};
        for (uint32_t j = 0; j < 6; ++j) c.w(in + (i * 6 + j) * 4, v[j]);
    }
    c.log.info(fmt("初始化顶点输入缓冲 0x%08x: 32 个顶点 {x=0.5i, y=0.25i, r=i, g=255-i, b=2i, a=255}", in));
}

inline int verify_gouraud(Ctx& c) {
    const uint32_t in = c.p(0, 0x1000'0000u), out = c.p(4, 0x1000'1000u);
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
    const uint32_t base = c.p(0, 0x1000'0000u);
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
    const uint32_t base = c.p(0, 0x1000'0000u), N = active_count(c.p(4, kMmN), c);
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
//  car_vtx: 车顶点生成(6 个顶点, 每顶点 24 字节: x,y + RGBA)
// ---------------------------------------------------------------------------
inline void view_car_vtx(Ctx& c) {
    if (!c.fb_base_given) c.fb_base = c.p(0, 0x1000'0000u);
    if (c.fb_w == 0) c.fb_w = 6;
    if (c.fb_h == 0) c.fb_h = 6;
}

inline int verify_car_vtx(Ctx& c) {
    const uint32_t base = c.p(0, 0x1000'0000u);
    const float cx = c.pf(4), cy = c.pf(8);
    const float bw = c.pf(12), bh = c.pf(16), sh = c.pf(20);
    const float top[4] = {c.pf(24), c.pf(28), c.pf(32), c.pf(36)};
    const float bot[4] = {c.pf(40), c.pf(44), c.pf(48), c.pf(52)};
    // 三角形列表顺序, 与 car_vtx.S 的 dx/dy 选取规则一一对应
    const int DX[6] = {0, 1, 0, 1, 1, 0}, DY[6] = {0, 0, 1, 0, 1, 1};
    uint32_t bad = 0, first = 0;
    for (int i = 0; i < 6; ++i) {
        const float dx = DX[i] ? bw : 0.0f, dy = DY[i] ? bh : 0.0f;
        // 与内核相同的运算顺序: fma(shear, dy, dx) 再 + car_x(单次舍入的 fma)
        const float xe = std::fma(sh, dy, dx) + cx;
        const float ye = dy + cy;
        const float* col = DY[i] ? bot : top;
        bool ok = c.r(base + uint32_t(i) * 24) == fbits(xe) &&
                  c.r(base + uint32_t(i) * 24 + 4) == fbits(ye);
        for (int j = 0; j < 4 && ok; ++j)
            ok = c.r(base + uint32_t(i) * 24 + 8 + uint32_t(j) * 4) == fbits(col[j]);
        if (!ok) {
            if (!bad) first = uint32_t(i);
            ++bad;
        }
    }
    if (bad) {
        c.log.error(fmt("car_vtx 校验失败: %u/6 个顶点不符; 首个顶点 %u", bad, first));
        return 1;
    }
    c.log.info("car_vtx 校验通过: 6 个顶点(x'=fma(shear,dy,dx)+car_x)与颜色选择全部按位一致");
    return 0;
}

// ---------------------------------------------------------------------------
//  car: 逐像素版(背景公式 + 精灵颜色键合成)。精灵图由前端预先铺进 sprite_base
// ---------------------------------------------------------------------------
inline int verify_car(Ctx& c) {
    const uint32_t N = c.p(0, c.fb_w * c.fb_h), fb = c.p(8, c.fb_base);
    const uint32_t carx = c.p(12, 16), cary = c.p(16, 26);
    const uint32_t wmask = c.p(20, 127), hshift = c.p(24, 7);
    const uint32_t spr = c.p(28, 0x8000'0000u), sw = c.p(32, 24), sh = c.p(36, 12);
    const uint32_t grass = c.p(40, 0xFF1E4A1Eu), road = c.p(44, 0xFF4A4A4Au), dash = c.p(48, 0xFFD8D8D8u);
    const uint32_t rtop = c.p(52, 20), rh = c.p(56, 24), dtop = c.p(60, 31), dh = c.p(64, 2);
    uint32_t bad = 0, first = 0, first_exp = 0;
    // 与内核相同的逐像素公式(注意: 判断用无符号减法, 与 ISA 的 setp.ltu 一致)
    for (uint32_t i = 0; i < N; ++i) {
        const uint32_t x = i & wmask, y = i >> hshift;
        uint32_t want = grass;
        if ((y - rtop) < rh) want = road;
        if (((y - dtop) < dh) && (((x >> 3) & 1u) != 0)) want = dash;
        const uint32_t dx = x - carx, dy = y - cary;
        if (dy < sh && dx < sw) {
            const uint32_t pix = c.r(spr + (dy * sw + dx) * 4);
            if (pix != 0) want = pix;      // 0 = 透明键 ⇒ 保留背景
        }
        if (c.r(fb + i * 4) != want) {
            if (!bad) { first = i; first_exp = want; }
            ++bad;
        }
    }
    if (bad) {
        c.log.error(fmt("car 校验失败: %u/%u 个像素不符; 首个 idx=%u (x=%u y=%u) 期望 0x%08x 得到 0x%08x",
                        bad, N, first, first & wmask, first >> hshift, first_exp, c.r(fb + first * 4)));
        return 1;
    }
    c.log.info(fmt("car 校验通过: %u 个像素与逐像素参考公式一致(背景 + 精灵颜色键; stride_elems=%u)",
                   N, c.p(4, 32)));
    return 0;
}

// ---------------------------------------------------------------------------
//  matmul: A(列主序) × B(行主序) ⇒ C(行主序), 输入是小整数 ⇒ 结果可按位比较
// ---------------------------------------------------------------------------
inline void view_matmul(Ctx& c) {
    if (!c.fb_base_given) c.fb_base = c.p(8, 0x1000'2000u);   // C 当画面看
    if (c.fb_w == 0) c.fb_w = kMmN;
    if (c.fb_h == 0) c.fb_h = kMmN;
}

inline void init_matmul(Ctx& c) {
    const uint32_t A = c.p(0, 0x1000'0000u), B = c.p(4, 0x1000'1000u);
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
    const uint32_t A = c.p(0, 0x1000'0000u), B = c.p(4, 0x1000'1000u), C = c.p(8, 0x1000'2000u);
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

// ---------------------------------------------------------------------------
//  表: 名字与镜像同名(build/<name>.bin)
// ---------------------------------------------------------------------------
inline const Case kCases[] = {
    {"clear",    nullptr,      view_clear,   nullptr,      nullptr,     verify_clear},
    {"gouraud",  nullptr,      view_gouraud, init_gouraud, nullptr,     verify_gouraud},
    {"abs",      nullptr,      nullptr,      init_abs,     nullptr,     verify_abs},
    {"anim",     canvas_anim,  view_anim,    nullptr,      frame_anim,  verify_anim},
    {"car_vtx",  nullptr,      view_car_vtx, nullptr,      nullptr,     verify_car_vtx},
    {"car",      nullptr,      nullptr,      nullptr,      nullptr,     verify_car},
    {"matmul",   nullptr,      view_matmul,  init_matmul,  nullptr,     verify_matmul},
};

}  // namespace gpu::verify::builtin

namespace gpu::verify {

inline const Case* case_table(size_t* n) {
    if (n) *n = sizeof(builtin::kCases) / sizeof(builtin::kCases[0]);
    return builtin::kCases;
}

}  // namespace gpu::verify
