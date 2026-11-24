// 3D 引擎的实现 —— 逐条对应 docs/GFX.md §10(见每处注释里的 "GFX §10.x")。
//
// 设计原则(与 2D 引擎同一套, 也是"能与 Python 参考模型逐像素对拍"的前提):
//   · 参数/几何校验在引擎里, 失败必须**报错而不是静默跳过**(GFX §10.7);
//   · 覆盖判定用 s32.16 定点 + top-left 规则(GFX §5.2/§5.3, 与 2D 共用);
//   · 颜色用**透视校正**的重心插值: 插的是 c/w 与 1/w, 再相除(GFX §10.5.5);
//   · 深度用 z/w 的线性插值(它在屏幕空间是仿射的), 存成 f32(GFX §10.5.4);
//   · 插值全部是 **FP32 确定性算法**(GFX §10.10): 每个乘/加/除都按 IEEE-754 单精度
//     舍入，运算顺序写死；不再用 double 中间量。参考模型(gfx3d_ref.py)用同一套顺序，
//     所以两边仍可逐位对拍，而 RTL 也能按同样的 FP32 数据通路实现。

#include "gfx3d.hpp"

#include "log.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>

namespace simu {

static const char* op_name(uint8_t op) {
    switch (op) {
    case G3_CMD_SET_REG: return "3D_SET_REG";
    case G3_CMD_CLEAR:   return "3D_CLEAR";
    case G3_CMD_DRAW:    return "3D_DRAW";
    default:             return "3D_未知";
    }
}

static inline uint32_t clamp_u8(double v) {          // GFX §6.3(与 2D 同一规则)
    if (!(v > 0.0)) return 0;                        // 同时挡住 NaN:非法插值不该变成白色
    if (v > 1.0) v = 1.0;
    return uint32_t(std::floor(v * 255.0 + 0.5));
}
static inline uint32_t clamp_bits(double v, int n) {
    if (!(v > 0.0)) return 0;
    if (v > 1.0) v = 1.0;
    return uint32_t(std::floor(v * double((1 << n) - 1) + 0.5));
}
static inline float bits_to_f32(uint32_t w) {        // 顶点/深度字段都是 4B 的 FP32(GFX §10.2)
    float f;
    std::memcpy(&f, &w, 4);
    return f;
}
static inline uint32_t f32_to_bits(float f) {
    uint32_t w;
    std::memcpy(&w, &f, 4);
    return w;
}
static std::string hex2(uint32_t v) {
    char b[16];
    std::snprintf(b, sizeof(b), "0x%02x", v & 0xFFu);
    return std::string(b);
}

// ──────────────────────────── 状态 / 错误 ────────────────────────────

bool Gfx3D::fail(GfxErr e, const std::string& why) {
    err_ = e;
    err_detail_ = why;
    LogE("3D 引擎错误 %s: %s(GFX.md §10.7)", gfx_err_name(e), why.c_str());
    return false;
}

uint32_t Gfx3D::status() const {
    uint32_t s = 0;
    if (busy_)                s |= 1u << 0;
    if (done_)                s |= 1u << 1;
    if (err_ != GfxErr::NONE) s |= 1u << 2;
    return s;
}

void Gfx3D::reset() {                                 // CMDS §7.3: CP_RESET 复位引擎
    fb_w_ = fb_h_ = fb_stride_ = 0;
    fb_fmt_ = GFX_FMT_ARGB8888;
    depth_base_ = 0;
    depth_test_ = G3_DEPTH_ALWAYS;
    depth_write_ = false;
    cull_mode_ = G3_CULL_NONE;
    blend_mode_ = 0;
    vp_x_ = vp_y_ = vp_w_ = vp_h_ = 0;
    scissor_x_ = scissor_y_ = scissor_w_ = scissor_h_ = 0;
    busy_ = done_ = false;
    err_ = GfxErr::NONE;
    err_detail_.clear();
}

// ─────────────────────── 帧缓冲 / 深度缓冲的地址 ───────────────────────

bool Gfx3D::in_fb(uint32_t addr, uint32_t bytes) const {
    if (!fb_size_ || !*fb_size_) return true;          // 驱动没配尺寸: 不做窗口检查(与 2D 一致)
    const uint32_t base = *fb_base_;
    return addr >= base && (addr - base) + bytes <= *fb_size_;
}

bool Gfx3D::clipped(uint32_t x, uint32_t y) const {    // GFX §5.5(与 2D 共用语义)
    if (!scissor_w_ || !scissor_h_) return false;
    return x < scissor_x_ || x >= uint32_t(scissor_x_) + scissor_w_ ||
           y < scissor_y_ || y >= uint32_t(scissor_y_) + scissor_h_;
}

// ─────────────────────── 像素: 混合 + 转换(§10.6) ───────────────────────

Gfx3D::Rgba Gfx3D::expand(uint32_t bits) const {
    Rgba c{};
    if (fb_fmt_ == GFX_FMT_RGB565) {
        c.r = float((bits >> 11) & 0x1F) / 31.0f;
        c.g = float((bits >> 5) & 0x3F) / 63.0f;
        c.b = float(bits & 0x1F) / 31.0f;
        c.a = 1.0f;                                    // §2.2: RGB565 无 alpha, 当 1.0
    } else {
        c.a = float((bits >> 24) & 0xFF) / 255.0f;     // ARGB8888(§2.2)
        c.r = float((bits >> 16) & 0xFF) / 255.0f;
        c.g = float((bits >> 8) & 0xFF) / 255.0f;
        c.b = float(bits & 0xFF) / 255.0f;
    }
    return c;
}

uint32_t Gfx3D::convert(const Rgba& c) const {
    if (fb_fmt_ == GFX_FMT_RGB565)
        return (clamp_bits(c.r, 5) << 11) | (clamp_bits(c.g, 6) << 5) | clamp_bits(c.b, 5);
    return (clamp_u8(c.a) << 24) | (clamp_u8(c.r) << 16) | (clamp_u8(c.g) << 8) | clamp_u8(c.b);
}

Gfx3D::Rgba Gfx3D::load_pixel(uint32_t addr) {
    if (fb_fmt_ == GFX_FMT_RGB565) {
        const uint32_t word = mem_.ld_global(addr & ~3u);
        return expand((addr & 2u) ? (word >> 16) : (word & 0xFFFFu));
    }
    return expand(mem_.ld_global(addr));
}

// 3D 的像素**直接落盘**, 不经过 2D 的 ROP 写缓冲: 深度测试要求"本三角形写下去的像素
// 立刻能被后续像素看到", 而写缓冲的语义是"命令结束时一起写"(GFX §10.6 第 3 条)。
void Gfx3D::emit_pixel(uint32_t addr, const Rgba& src) {
    if (!in_fb(addr, bpp())) { ++st_.px_clipped; return; }
    Rgba out = src;
    if (blend_mode_ != 0) {                             // §6.2 的混合规则(与 2D 共用)
        const Rgba d = load_pixel(addr);
        if (blend_mode_ == 1) {
            const float a = src.a;
            out.r = src.r * a + d.r * (1.0f - a);
            out.g = src.g * a + d.g * (1.0f - a);
            out.b = src.b * a + d.b * (1.0f - a);
            out.a = src.a * a + d.a * (1.0f - a);
        } else {
            out.r = std::min(src.r + d.r, 1.0f);
            out.g = std::min(src.g + d.g, 1.0f);
            out.b = std::min(src.b + d.b, 1.0f);
            out.a = std::min(src.a + d.a, 1.0f);
        }
    }
    const uint32_t bits = convert(out);
    if (bpp() == 4) {
        mem_.st_global(addr, bits);
    } else {
        const uint32_t wa = addr & ~3u;
        const uint32_t cur = mem_.ld_global(wa);
        mem_.st_global(wa, (addr & 2u) ? ((cur & 0x0000FFFFu) | (bits << 16))
                                       : ((cur & 0xFFFF0000u) | (bits & 0xFFFFu)));
    }
}

float Gfx3D::load_depth(uint32_t addr) {
    ++st_.depth_ops;
    return bits_to_f32(mem_.ld_global(addr));
}

void Gfx3D::store_depth(uint32_t addr, float d) {
    ++st_.depth_ops;
    mem_.st_global(addr, f32_to_bits(d));
}

// ──────────────────────── 3D_SET_REG(§10.4.1) ────────────────────────

bool Gfx3D::exec_set_reg(const uint32_t* w) {
    const uint32_t off = w[0] & 0xFFFFu, val = w[1];
    if (w[0] >> 16) return fail(GfxErr::BAD_PARAM, "3D_SET_REG 的 word2[31:16] 保留位必须为 0(§10.4.1)");
    auto in_1_4096 = [](uint32_t v) { return v >= 1 && v <= 4096; };
    switch (off) {
    case G3_REG_FB_WIDTH:
        if (val >> 16 || !in_1_4096(val)) return fail(GfxErr::BAD_REG, "FB_WIDTH 取值必须是 1..4096(§10.3)");
        fb_w_ = uint16_t(val); break;
    case G3_REG_FB_HEIGHT:
        if (val >> 16 || !in_1_4096(val)) return fail(GfxErr::BAD_REG, "FB_HEIGHT 取值必须是 1..4096(§10.3)");
        fb_h_ = uint16_t(val); break;
    case G3_REG_FB_STRIDE:
        if (val >> 16) return fail(GfxErr::BAD_REG, "FB_STRIDE 只有 16 位(§10.3)");
        if (val & 3u)  return fail(GfxErr::BAD_REG, "FB_STRIDE 必须 4B 对齐(§10.3)");
        if (val && fb_w_ && val < uint32_t(fb_w_) * bpp())
            return fail(GfxErr::BAD_REG, "FB_STRIDE 小于一行的字节数, 行会重叠(§10.3)");
        fb_stride_ = uint16_t(val); break;
    case G3_REG_FB_FORMAT:
        if (val > GFX_FMT_RGB565) return fail(GfxErr::BAD_FORMAT, "FB_FORMAT=" + std::to_string(val) + " 是保留值(§2.2)");
        fb_fmt_ = uint8_t(val); break;
    case G3_REG_DEPTH_BASE:
        if (val & 3u)         return fail(GfxErr::BAD_ALIGN, "DEPTH_BASE 必须 4B 对齐(§10.3)");
        if (val && val < MMIO_END) return fail(GfxErr::OUT_OF_RANGE, "DEPTH_BASE 落在 MMIO 窗口(§10.3)");
        depth_base_ = val; break;
    case G3_REG_DEPTH_TEST:
        if (val > G3_DEPTH_LEQUAL) return fail(GfxErr::BAD_REG, "DEPTH_TEST=" + std::to_string(val) + " 是保留值(§10.3)");
        depth_test_ = uint8_t(val); break;
    case G3_REG_DEPTH_WRITE:
        if (val > 1) return fail(GfxErr::BAD_REG, "DEPTH_WRITE 只有 1 位(§10.3)");
        depth_write_ = val != 0; break;
    case G3_REG_CULL_MODE:
        if (val > G3_CULL_POS) return fail(GfxErr::BAD_REG, "CULL_MODE=" + std::to_string(val) + " 是保留值(§10.3)");
        cull_mode_ = uint8_t(val); break;
    case G3_REG_BLEND_MODE:
        if (val > 2) return fail(GfxErr::BAD_REG, "BLEND_MODE=3 是保留值(§6.2)");
        blend_mode_ = uint8_t(val); break;
    case G3_REG_VP_X: vp_x_ = bits_to_f32(val); break;
    case G3_REG_VP_Y: vp_y_ = bits_to_f32(val); break;
    case G3_REG_VP_W:
        vp_w_ = bits_to_f32(val);
        if (!(vp_w_ > 0.0f)) return fail(GfxErr::BAD_REG, "VP_W 必须 > 0(§10.3)");
        break;
    case G3_REG_VP_H:
        vp_h_ = bits_to_f32(val);
        if (!(vp_h_ > 0.0f)) return fail(GfxErr::BAD_REG, "VP_H 必须 > 0(§10.3)");
        break;
    case G3_REG_SCISSOR_X: scissor_x_ = uint16_t(val & 0xFFFFu); break;
    case G3_REG_SCISSOR_Y: scissor_y_ = uint16_t(val & 0xFFFFu); break;
    case G3_REG_SCISSOR_W: scissor_w_ = uint16_t(val & 0xFFFFu); break;
    case G3_REG_SCISSOR_H: scissor_h_ = uint16_t(val & 0xFFFFu); break;
    default:
        return fail(GfxErr::BAD_REG, "3D_SET_REG 偏移 " + hex2(off) + " 未定义(§10.3)");
    }
    LogI("3D 寄存器 ← 0x%02x = 0x%x", off, val);
    return true;
}

// ────────────────────────── 3D_CLEAR(§10.4.2) ──────────────────────────

bool Gfx3D::exec_clear(const uint32_t* w) {
    const uint32_t color = w[0];
    const float d = bits_to_f32(w[1]);
    if (w[2] || w[3]) return fail(GfxErr::BAD_PARAM, "3D_CLEAR 的 word6/word7 必须为 0(§10.4.2)");
    if (!check_geom()) return fail(GfxErr::BAD_FORMAT, "FB_WIDTH/HEIGHT/FORMAT 未配置(§10.3)");
    const uint32_t stride = stride_of();
    const uint32_t bits = (fb_fmt_ == GFX_FMT_RGB565) ? (color & 0xFFFFu) : color;
    for (uint32_t y = 0; y < fb_h_; ++y)
        for (uint32_t x = 0; x < fb_w_; ++x) {
            const uint32_t addr = *fb_base_ + y * stride + x * bpp();
            if (!in_fb(addr, bpp())) continue;
            if (bpp() == 4) {
                mem_.st_global(addr, bits);
            } else {
                const uint32_t wa = addr & ~3u;
                const uint32_t cur = mem_.ld_global(wa);
                mem_.st_global(wa, (addr & 2u) ? ((cur & 0x0000FFFFu) | (bits << 16))
                                               : ((cur & 0xFFFF0000u) | (bits & 0xFFFFu)));
            }
        }
    if (depth_base_)                                    // 深度缓冲按 fb_w 紧密排布(§10.2)
        for (uint32_t i = 0; i < uint32_t(fb_w_) * fb_h_; ++i)
            store_depth(depth_base_ + i * 4u, d);
    LogI("3D_CLEAR   color=0x%08x depth=%.6f → %ux%u%s", color, double(d), fb_w_, fb_h_,
         depth_base_ ? " (+深度)" : "");
    return true;
}

// ────────────────────────── 3D_DRAW(§10.4.3) ──────────────────────────

bool Gfx3D::exec_draw(const uint32_t* w) {
    const uint32_t vtx_addr = w[0], vtx_count = w[1];
    const uint8_t vtx_fmt = uint8_t(w[2] & 0xFFu), prim = uint8_t((w[2] >> 8) & 0xFFu);
    const uint32_t flags = w[3];
    if (w[2] >> 16)        return fail(GfxErr::BAD_PARAM, "3D_DRAW 的 word4[31:16] 保留位必须为 0(§10.4.3)");
    if (w[4] || w[5])      return fail(GfxErr::BAD_PARAM, "3D_DRAW 的 word6/word7 必须为 0(§10.4.3)");
    if (flags & ~1u)       return fail(GfxErr::BAD_PARAM, "3D_DRAW flags 的保留位必须为 0(§10.4.3)");
    if (!check_geom())     return fail(GfxErr::BAD_FORMAT, "FB_WIDTH/HEIGHT/FORMAT 未配置(§10.3)");
    if (!(vp_w_ > 0.0f) || !(vp_h_ > 0.0f))
        return fail(GfxErr::BAD_REG, "视口 VP_W/VP_H 未配置(§10.3)");
    if (prim != G3_PRIM_TRI_LIST)
        return fail(GfxErr::BAD_PRIM, "prim=" + std::to_string(prim) + " 未实现(只支持 0=三角形列表, §10.4.3)");
    if (vtx_count < 3 || (vtx_count % 3))
        return fail(GfxErr::BAD_PRIM, "vtx_count 必须是 3 的倍数且 ≥ 3(§10.4.3)");
    if (vtx_fmt != G3_VTX_FMT_XYZWC)
        return fail(GfxErr::BAD_FORMAT, "vtx_format=" + std::to_string(vtx_fmt) + " 是保留值(本实现只有 0 = 8×f32, §10.2)");
    if (vtx_addr & 3u)     return fail(GfxErr::BAD_ALIGN, "vtx_addr 必须 4B 对齐(§10.4.3)");
    if (vtx_addr < MMIO_END) return fail(GfxErr::OUT_OF_RANGE, "vtx_addr 落在 MMIO 窗口(§10.4.3)");

    const bool clip_en = (flags & 1u) != 0;
    for (uint32_t t = 0; t + 2 < vtx_count; t += 3) {
        // ① 取顶点(GFX §10.2: {x, y, z, w, r, g, b, a}, 每个 f32)
        float p[3][4];
        SVert v[3];
        bool w_ok = true;
        for (int k = 0; k < 3; ++k) {
            const uint32_t a = vtx_addr + (t + uint32_t(k)) * G3_VTX_BYTES;
            for (int c = 0; c < 4; ++c) p[k][c] = bits_to_f32(mem_.ld_global(a + uint32_t(c) * 4u));
            v[k].r = bits_to_f32(mem_.ld_global(a + 16));
            v[k].g = bits_to_f32(mem_.ld_global(a + 20));
            v[k].b = bits_to_f32(mem_.ld_global(a + 24));
            v[k].a = bits_to_f32(mem_.ld_global(a + 28));
            if (!(p[k][3] > 0.0f)) w_ok = false;         // w<=0: 没有近平面裁剪, 整块丢弃(§10.5.1)
        }
        ++st_.tris;
        if (!w_ok) { ++st_.tris_rejected; continue; }

        // ② 透视除法 + 视口变换(GFX §10.5.2)。每个运算后都按 FP32 舍入；
        //    先乘后加、不加括号合并，顺序与 gfx3d_ref.py 一一对应(§10.10)。
        for (int k = 0; k < 3; ++k) {
            const float iw = 1.0f / p[k][3];
            const float ndc_x = p[k][0] * iw;
            const float ndc_y = p[k][1] * iw;
            const float ndc_z = p[k][2] * iw;
            const float tx = ndc_x * 0.5f + 0.5f;
            const float ty = 0.5f - ndc_y * 0.5f;
            v[k].x = vp_x_ + tx * vp_w_;
            v[k].y = vp_y_ + ty * vp_h_;                                    // 屏幕 Y 向下
            v[k].iw = iw;
            float z01 = ndc_z * 0.5f + 0.5f;                                // [-1,1] → [0,1]
            z01 = z01 < 0.0f ? 0.0f : (z01 > 1.0f ? 1.0f : z01);
            v[k].z = z01;
        }

        // ③ 光栅化(定点边方程 + top-left, 与 2D 同一套)
        raster_triangle(v[0], v[1], v[2], clip_en);
    }
    LogI("3D_DRAW    vtx=0x%08x count=%u(=%u 三角形) flags=0x%x → %llu 像素(剔除 %llu, 深度失败 %llu)",
         vtx_addr, vtx_count, vtx_count / 3, flags, (unsigned long long)st_.px_draw,
         (unsigned long long)st_.tris_culled, (unsigned long long)st_.px_zfail);
    return true;
}

// ──────────────── 光栅化: s32.16 边方程 + top-left + 透视校正(§10.5) ────────────────

void Gfx3D::raster_triangle(const SVert& v0, const SVert& v1, const SVert& v2, bool clip_en) {
    auto to_fx = [](float v) { return int64_t(std::llround(double(v) * 65536.0)); };
    const int64_t X0 = to_fx(v0.x), Y0 = to_fx(v0.y);
    const int64_t X1 = to_fx(v1.x), Y1 = to_fx(v1.y);
    const int64_t X2 = to_fx(v2.x), Y2 = to_fx(v2.y);
    auto edge = [](int64_t ax, int64_t ay, int64_t bx, int64_t by, int64_t px, int64_t py) {
        return (bx - ax) * (py - ay) - (by - ay) * (px - ax);
    };
    const int64_t area_raw = edge(X0, Y0, X1, Y1, X2, Y2);
    if (area_raw == 0) { ++st_.tris_rejected; return; }         // 退化三角形: 整块丢弃(§5.2)
    if ((cull_mode_ == G3_CULL_NEG && area_raw < 0) ||
        (cull_mode_ == G3_CULL_POS && area_raw > 0)) {
        ++st_.tris_culled;                                      // 背面剔除(§10.5.3)
        return;
    }
    const int64_t sgn = area_raw < 0 ? -1 : 1;
    const int64_t A = sgn * area_raw;

    const int64_t ea[3][4] = {{X0, Y0, X1, Y1}, {X1, Y1, X2, Y2}, {X2, Y2, X0, Y0}};
    bool tl[3];
    for (int i = 0; i < 3; ++i) {
        const int64_t dx = sgn * (ea[i][2] - ea[i][0]), dy = sgn * (ea[i][3] - ea[i][1]);
        tl[i] = (dy > 0) || (dy == 0 && dx < 0);                // top/left 判据(§5.3)
    }

    const double minx = std::min({v0.x, v1.x, v2.x}), maxx = std::max({v0.x, v1.x, v2.x});
    const double miny = std::min({v0.y, v1.y, v2.y}), maxy = std::max({v0.y, v1.y, v2.y});
    const int64_t bx0 = std::max<int64_t>(0, int64_t(std::floor(minx)));
    const int64_t bx1 = std::min<int64_t>(int64_t(fb_w_) - 1, int64_t(std::ceil(maxx)));
    const int64_t by0 = std::max<int64_t>(0, int64_t(std::floor(miny)));
    const int64_t by1 = std::min<int64_t>(int64_t(fb_h_) - 1, int64_t(std::ceil(maxy)));
    const uint32_t stride = stride_of();

    // §10.10 FP32 EXACT: setup 一次 1/A；颜色在顶点上预乘 1/w（cw）。
    // 逐像素只做乘加，不再做 e/A 或逐通道 /iw。
    const float invA = 1.0f / float(A);
    const float cw0[4] = {v0.r * v0.iw, v0.g * v0.iw, v0.b * v0.iw, v0.a * v0.iw};
    const float cw1[4] = {v1.r * v1.iw, v1.g * v1.iw, v1.b * v1.iw, v1.a * v1.iw};
    const float cw2[4] = {v2.r * v2.iw, v2.g * v2.iw, v2.b * v2.iw, v2.a * v2.iw};

    for (int64_t py = by0; py <= by1; ++py)
        for (int64_t px = bx0; px <= bx1; ++px) {
            const int64_t CX = px * 65536 + 32768, CY = py * 65536 + 32768;   // 像素中心(§5.1)
            const int64_t e0 = sgn * edge(X0, Y0, X1, Y1, CX, CY);
            const int64_t e1 = sgn * edge(X1, Y1, X2, Y2, CX, CY);
            const int64_t e2 = sgn * edge(X2, Y2, X0, Y0, CX, CY);
            if (!(e0 > 0 || (e0 == 0 && tl[0]))) continue;
            if (!(e1 > 0 || (e1 == 0 && tl[1]))) continue;
            if (!(e2 > 0 || (e2 == 0 && tl[2]))) continue;
            if (clip_en && clipped(uint32_t(px), uint32_t(py))) { ++st_.px_clipped; continue; }
            const float l0 = float(e1) * invA;
            const float l1 = float(e2) * invA;
            const float l2 = float(e0) * invA;

            // 深度: z/w 在屏幕空间是仿射的 ⇒ 线性插值即可(§10.5.4)
            const float zsum = (l0 * v0.z + l1 * v1.z) + l2 * v2.z;
            const float depth = zsum;
            const uint32_t paddr = *fb_base_ + uint32_t(py) * stride + uint32_t(px) * bpp();
            if (depth_base_ && depth_test_ != G3_DEPTH_ALWAYS) {
                const float old = load_depth(depth_base_ + (uint32_t(py) * fb_w_ + uint32_t(px)) * 4u);
                const bool pass = (depth_test_ == G3_DEPTH_LESS) ? (depth < old) : (depth <= old);
                if (!pass) { ++st_.px_zfail; continue; }
            }

            // 透视校正插值: 插 c/w 与 1/w，再乘一次 1/iw(§10.5.5/§10.10)
            const float iw_px = (l0 * v0.iw + l1 * v1.iw) + l2 * v2.iw;
            const float invIw = 1.0f / iw_px;
            Rgba c;
            c.r = ((l0 * cw0[0] + l1 * cw1[0]) + l2 * cw2[0]) * invIw;
            c.g = ((l0 * cw0[1] + l1 * cw1[1]) + l2 * cw2[1]) * invIw;
            c.b = ((l0 * cw0[2] + l1 * cw1[2]) + l2 * cw2[2]) * invIw;
            c.a = ((l0 * cw0[3] + l1 * cw1[3]) + l2 * cw2[3]) * invIw;

            if (depth_base_ && depth_write_)
                store_depth(depth_base_ + (uint32_t(py) * fb_w_ + uint32_t(px)) * 4u, depth);
            emit_pixel(paddr, c);
            ++st_.px_draw;
        }
}

// ──────────────────────────── 命令分发(§10.4) ────────────────────────────

bool Gfx3D::exec(uint8_t opcode, const uint32_t* w, uint16_t len, std::string* why) {
    if (err_ != GfxErr::NONE) {                    // 出错后引擎停机(§10.7: 不假装继续)
        if (why) *why = "3D 引擎处于错误态(" + std::string(gfx_err_name(err_)) + "), 需写 3D_ERROR 清零";
        return false;
    }
    busy_ = true;
    bool ok = false;
    switch (opcode) {
    case G3_CMD_SET_REG:
        ok = (len == 4) ? exec_set_reg(w) : fail(GfxErr::BAD_PARAM, "3D_SET_REG 的 length_words 必须是 4(§10.4.1)");
        break;
    case G3_CMD_CLEAR:
        ok = (len == 6) ? exec_clear(w) : fail(GfxErr::BAD_PARAM, "3D_CLEAR 的 length_words 必须是 6(§10.4.2)");
        break;
    case G3_CMD_DRAW:
        ok = (len == 8) ? exec_draw(w) : fail(GfxErr::BAD_PARAM, "3D_DRAW 的 length_words 必须是 8(§10.4.3)");
        break;
    default:
        ok = fail(GfxErr::BAD_PARAM, "未知的 3D opcode " + hex2(opcode));
        break;
    }
    if (ok) {
        done_ = true;
        ++st_.commands;
        LogD("%s 完成: 累计 %llu 三角形 / %llu 像素",
             op_name(opcode), (unsigned long long)st_.tris, (unsigned long long)st_.px_draw);
    }
    busy_ = false;
    if (why) *why = err_detail_;
    return ok;
}

}  // namespace simu
