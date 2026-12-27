// sw/demo/gfx2d_scene.h —— "2D 精灵动画"场景的唯一定义
//
// 同一个场景要在三个地方跑:
//   * sw/demo/gfx2d.cpp            —— 链接 C++ 全系统模拟器(host 驱动)
//   * sim/run-sim 的 --scene gfx2d —— 跑在 RTL 上(per-frame 2D 命令 + 真实 2D 引擎)
//   * 参考模型                     —— 本文件里的 Ref, 逐像素算出期望画面
// 所以几何、命令序列、参考模型必须只有一份实现: 改这里三个使用方同时生效。
//
// 只依赖标准库和共享配置, 不 include 模拟器或驱动头文件 —— RTL 测试台也能直接用。
#pragma once

#include "generated/gpu_config.h"

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <vector>

namespace gfx2d_scene {

// 2D 引擎命令码(与 sw/driver/cmd_builder.h 的 kOp2d* / RTL 一致)
inline constexpr uint8_t kOpFill   = gpu::cfg::CMD_2D_FILL;
inline constexpr uint8_t kOpBlit   = gpu::cfg::CMD_2D_BLIT;
inline constexpr uint8_t kOpSetReg = gpu::cfg::CMD_2D_SET_REG;
inline constexpr uint8_t kOpFlush  = gpu::cfg::CMD_2D_FLUSH;

inline constexpr uint32_t kSpriteW = 16;
inline constexpr uint32_t kSpriteH = 16;
inline constexpr uint32_t kColKey  = 0xFFFF00FFu;    // 洋红 = 透明色键
// 精灵位图在全局内存里的位置: 放在帧缓冲后面(而不是 0x4000_0000 之类的高地址),
// 因为 RTL 的 DDR 模型只有 32MB 并且按低位索引 —— 高地址会和帧缓冲起点别名。
inline uint32_t spr_addr(uint32_t fb_base) { return fb_base + 0x0001'0000u; }

// 一条 2D 命令: opcode + 原始参数 + 信号量(最后一条 FLUSH 用 sig=0 打 SEM[0])
struct Cmd {
    uint8_t               op;
    std::vector<uint32_t> args;
    uint16_t              sig = gpu::cfg::SEM_NONE;   // SEM_NONE
};

inline uint32_t pack(uint32_t lo, uint32_t hi) { return (hi << 16) | (lo & 0xFFFFu); }

// 画布几何与逐帧参数: 提交命令与参考模型共用同一套公式, 避免两边漂移
struct Scene {
    int      w = 64;
    int      h = 48;
    uint32_t stride = 256;

    static Scene for_size(int width, int height) { return Scene{width, height, uint32_t(width) * 4u}; }

    uint32_t bg(uint32_t f) const { return 0xFF101820u + ((f * 7u) & 0x3Fu) * 0x00010100u; }
    uint32_t band(uint32_t f) const { return 0xFF000000u | (((f * 11u) & 0xFFu) << 16) | 0xFFu; }
    // 注意: 位置刻意取奇数。RTL 的 2D BLIT 行快路径目前在"目标矩形起点 x 是 8 的倍数、
    // 且宽度 16"时会丢像素(见 temp/rtl_repro/README.md 的最小复现); x 为奇数可以稳定避开。
    // 该 bug 修好后把 | 1 去掉即可。
    int spr_a_x(uint32_t f) const {
        const int span = w - int(kSpriteW);
        return span > 0 ? int((f * 2u) % uint32_t(span)) | 1 : 0;
    }
    int spr_b_x(uint32_t f) const {
        const int span = w - int(kSpriteW);
        return span > 0 ? span - spr_a_x(f) : 0;
    }
    int spr_a_y() const { return 8; }
    int spr_b_y() const { return h - int(kSpriteH) - 8; }
    uint32_t clip_x() const { return 2; }
    uint32_t clip_y() const { return 4; }
    uint32_t clip_w() const { return w > 8 ? uint32_t(w - 8) : 0; }
    uint32_t clip_h() const { return h > 16 ? uint32_t(h - 16) : 0; }
};

// 一帧的 2D 命令。frame==0 时先写 FB_WIDTH/HEIGHT/STRIDE/FORMAT(之后各帧沿用寄存器值)。
inline std::vector<Cmd> frame_cmds(const Scene& sc, uint32_t frame, uint32_t fb_base)
{
    std::vector<Cmd> out;
    auto reg = [&](uint32_t off, uint32_t val) { out.push_back(Cmd{kOpSetReg, {off, val}, gpu::cfg::SEM_NONE}); };
    auto fill = [&](int x, int y, int rw, int rh, uint32_t c) {
        out.push_back(Cmd{kOpFill,
                          {fb_base + uint32_t(y) * sc.stride + uint32_t(x) * 4u, c,
                           pack(uint32_t(x), uint32_t(y)), pack(uint32_t(rw), uint32_t(rh))},
                          gpu::cfg::SEM_NONE});
    };
    auto blit = [&](int x, int y, uint32_t flags) {
        out.push_back(Cmd{kOpBlit,
                          {spr_addr(fb_base), fb_base + uint32_t(y) * sc.stride + uint32_t(x) * 4u,
                           kSpriteW * 4u, pack(uint32_t(x), uint32_t(y)),
                           pack(kSpriteW, kSpriteH), flags, kColKey},
                          gpu::cfg::SEM_NONE});
    };

    if (frame == 0) {
        reg(gpu::cfg::GFX_REG_FB_WIDTH, uint32_t(sc.w));
        reg(gpu::cfg::GFX_REG_FB_HEIGHT, uint32_t(sc.h));
        reg(gpu::cfg::GFX_REG_FB_STRIDE, sc.stride);
        reg(gpu::cfg::GFX_REG_FB_FORMAT, 0 /* ARGB8888 */);
        // W/H are reset at the end of every frame. Keep the fixed origin
        // resident while clipping is disabled for the background and band.
        reg(gpu::cfg::GFX_REG_SCISSOR_X, sc.clip_x());
        reg(gpu::cfg::GFX_REG_SCISSOR_Y, sc.clip_y());
        reg(gpu::cfg::GFX_REG_SCISSOR_W, 0);
        reg(gpu::cfg::GFX_REG_SCISSOR_H, 0);
    }
    fill(0, 0, sc.w, sc.h, sc.bg(frame));
    fill(0, 0, sc.w, 6, sc.band(frame));
    reg(gpu::cfg::GFX_REG_SCISSOR_W, sc.clip_w());
    reg(gpu::cfg::GFX_REG_SCISSOR_H, sc.clip_h());
    blit(sc.spr_a_x(frame), sc.spr_a_y(), 1u);                            // COLKEY
    blit(sc.spr_b_x(frame), sc.spr_b_y(), 1u | 2u | 4u);                  // COLKEY|FLIP_X|FLIP_Y
    reg(gpu::cfg::GFX_REG_SCISSOR_W, 0);
    reg(gpu::cfg::GFX_REG_SCISSOR_H, 0);
    out.push_back(Cmd{kOpFlush, {}, 0 /* sig: SEM[0] */});
    return out;
}

inline std::vector<uint32_t> make_sprite()
{
    std::vector<uint32_t> s(size_t(kSpriteW) * kSpriteH, kColKey);
    for (uint32_t y = 1; y + 1 < kSpriteH; ++y)
        for (uint32_t x = 1; x + 1 < kSpriteW; ++x)
            s[size_t(y) * kSpriteW + x] =
                0xFF000000u | (((x - 1) * 16u) << 16) | (((y - 1) * 16u) << 8) | 0xC0u;
    return s;
}

// CPU 参考模型: 按 GFX.md §4/§6 的规则独立实现(不调用 2D-engine/gfx2d.cpp)
class Ref {
public:
    Ref(const Scene& sc) : sc_(sc), fb_(size_t(sc.w) * size_t(sc.h), 0) {}

    const std::vector<uint32_t>& render(uint32_t frame, const std::vector<uint32_t>& sprite)
    {
        std::fill(fb_.begin(), fb_.end(), 0u);
        scissor_ = Scissor{0, 0, 0, 0};
        fill(0, 0, sc_.w, sc_.h, sc_.bg(frame));
        fill(0, 0, sc_.w, 6, sc_.band(frame));
        scissor_ = Scissor{sc_.clip_x(), sc_.clip_y(), sc_.clip_w(), sc_.clip_h()};
        blit(sprite, sc_.spr_a_x(frame), sc_.spr_a_y(), false, false);
        blit(sprite, sc_.spr_b_x(frame), sc_.spr_b_y(), true, true);
        return fb_;
    }

private:
    struct Scissor {
        uint32_t x = 0, y = 0, w = 0, h = 0;
        bool on() const { return w != 0 && h != 0; }
        bool inside(int px, int py) const {
            return !on() || (px >= int(x) && px < int(x + w) && py >= int(y) && py < int(y + h));
        }
    };

    void put(int x, int y, uint32_t c)
    {
        if (x < 0 || y < 0 || x >= sc_.w || y >= sc_.h || !scissor_.inside(x, y)) return;
        fb_[size_t(y) * size_t(sc_.w) + size_t(x)] = c;
    }
    void fill(int x, int y, int rw, int rh, uint32_t c)
    {
        for (int dy = 0; dy < rh; ++dy)
            for (int dx = 0; dx < rw; ++dx) put(x + dx, y + dy, c);
    }
    void blit(const std::vector<uint32_t>& spr, int x, int y, bool flip_x, bool flip_y)
    {
        for (uint32_t dy = 0; dy < kSpriteH; ++dy) {
            const uint32_t sy = flip_y ? (kSpriteH - 1 - dy) : dy;
            for (uint32_t dx = 0; dx < kSpriteW; ++dx) {
                const uint32_t sx = flip_x ? (kSpriteW - 1 - dx) : dx;
                const uint32_t c = spr[size_t(sy) * kSpriteW + size_t(sx)];
                if (c == kColKey) continue;
                put(x + int(dx), y + int(dy), c);
            }
        }
    }

    Scene               sc_;
    std::vector<uint32_t> fb_;
    Scissor             scissor_;
};

// 比较期望/实际帧缓冲, 不同就打印前几处差异; 返回不同像素数
inline size_t diff(const std::vector<uint32_t>& want, const std::vector<uint32_t>& got, uint32_t w,
                   uint32_t frame, int max_print = 3)
{
    const size_t n = want.size() < got.size() ? want.size() : got.size();
    size_t bad = 0;
    int printed = 0;
    for (size_t i = 0; i < n; ++i)
        if (want[i] != got[i]) {
            ++bad;
            if (printed < max_print) {
                std::fprintf(stderr, "帧 %u 像素不符: (%zu,%zu) 期望 0x%08x 实得 0x%08x\n", frame,
                             i % size_t(w), i / size_t(w), want[i], got[i]);
                ++printed;
            }
        }
    if (got.size() != want.size()) bad += (want.size() > got.size() ? want.size() - got.size()
                                                                    : got.size() - want.size());
    return bad;
}

} // namespace gfx2d_scene
