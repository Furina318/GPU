#pragma once

// 3D 引擎(固定功能): 顶点变换(透视除法 + 视口) / 背面剔除 / 深度测试 / 透视校正插值 / 混合。
// 规格的唯一权威是 docs/GFX.md §10 —— 本文件的每个常量、每条校验、每条舍入规则都能在那里
// 找到对应的行(§10.2 顶点与深度格式、§10.3 寄存器、§10.4 命令、§10.5 光栅化、§10.6 混合、§10.7 错误)。
//
// 与 2D 引擎的关系(GFX.md §10.1):
//   · 2D 引擎吃**屏幕空间**顶点(6×f32, 不做事变换), 3D 引擎吃**裁剪空间**齐次顶点(8×f32),
//     自己做透视除法与视口变换 —— 这是两者唯一的语义分界;
//   · 光栅化(定点边方程 + top-left 规则)与混合/格式转换规则**完全复用** 2D 的那一套,
//     否则同一幅三角形经两条路径画出来会在接缝处对不平(GFX.md §5/§6 是共用的权威)。
//
// 与 CP 的关系: CP 只按 length_words 取走命令并转交(CMDS.md §6.12), 参数/几何校验由本引擎做,
// 失败时引擎报错 ⇒ CP 置 CP_ERROR = ENGINE_FAULT, 且不释放信号量(GFX.md §10.7)。

#include "gfx2d.hpp"   // 复用 GfxErr/gfx_err_name/帧缓冲格式常量(VTX/像素规则同源, GFX.md §10.1 第 4 条)
#include "memory.hpp"

#include <cstdint>
#include <string>

namespace simu {

// ── GFX.md §10.3: 引擎寄存器(只能经 3D_SET_REG 写) ──
enum : uint16_t {
    G3_REG_FB_WIDTH   = 0x00,  G3_REG_FB_HEIGHT  = 0x04,
    G3_REG_FB_STRIDE  = 0x08,  G3_REG_FB_FORMAT  = 0x0C,
    G3_REG_DEPTH_BASE = 0x10,  // 0 = 不做深度(既不测也不写)
    G3_REG_DEPTH_TEST = 0x14,  // 0 ALWAYS(等于关), 1 LESS, 2 LEQUAL
    G3_REG_DEPTH_WRITE= 0x18,  // 0 不写, 1 写
    G3_REG_CULL_MODE  = 0x1C,  // 0 不剔除, 1 丢 area<0, 2 丢 area>0
    G3_REG_BLEND_MODE = 0x20,  // 0 NONE, 1 SRC_OVER, 2 ADD(与 2D 同编码)
    G3_REG_VP_X       = 0x24,  // 以下四个是 f32 位型(视口左上角与宽高)
    G3_REG_VP_Y       = 0x28,  G3_REG_VP_W = 0x2C, G3_REG_VP_H = 0x30,
    G3_REG_SCISSOR_X  = 0x34,  G3_REG_SCISSOR_Y = 0x38,
    G3_REG_SCISSOR_W  = 0x3C,  G3_REG_SCISSOR_H = 0x40,
};

// ── GFX.md §10.4: 命令 opcode(长度=字, 参数从 word2 起) ──
enum : uint8_t {
    G3_CMD_SET_REG = gpu::cfg::CMD_3D_SET_REG,  // 4 字: {offset, value}
    G3_CMD_CLEAR   = gpu::cfg::CMD_3D_CLEAR,  // 6 字: {color, depth_bits, 0, 0}
    G3_CMD_DRAW    = gpu::cfg::CMD_3D_DRAW,  // 8 字: {vtx_addr, vtx_count, fmt|prim<<8, flags, 0, 0}
};

// 顶点格式(GFX.md §10.2): 8×f32 = 32B = {x, y, z, w, r, g, b, a}
constexpr uint32_t G3_VTX_BYTES = 32;
constexpr uint8_t  G3_VTX_FMT_XYZWC = 0;   // 本实现唯一的顶点格式

constexpr uint8_t G3_PRIM_TRI_LIST = 0;    // 三角形列表(每 3 个顶点一个三角形)

constexpr uint8_t G3_DEPTH_ALWAYS = 0, G3_DEPTH_LESS = 1, G3_DEPTH_LEQUAL = 2;
constexpr uint8_t G3_CULL_NONE = 0, G3_CULL_NEG = 1, G3_CULL_POS = 2;

// 运行统计(测试的断言来源)
struct G3Stats {
    uint64_t commands = 0;       // 成功执行的命令数
    uint64_t tris = 0;           // 送进光栅化的三角形(含被剔除/退化)
    uint64_t tris_culled = 0;    // 背面剔除掉
    uint64_t tris_rejected = 0;  // w<=0 或退化(面积 0)
    uint64_t px_draw = 0;        // 通过深度测试并写出的像素
    uint64_t px_zfail = 0;       // 深度测试失败
    uint64_t px_clipped = 0;     // 裁剪框/帧缓冲边界外
    uint64_t depth_ops = 0;      // 深度缓冲读+写次数
};

class Gfx3D {
public:
    Gfx3D(Memory& mem, uint32_t* fb_base, uint32_t* fb_size)
        : mem_(mem), fb_base_(fb_base), fb_size_(fb_size) {}

    // 执行一条 3D 命令(参数 w 指向 word2, len 是 length_words)。
    bool exec(uint8_t opcode, const uint32_t* w, uint16_t len, std::string* why);

    void reset();                                  // CP_RESET(CMDS.md §7.3)
    uint32_t status() const;                       // §10.7: bit0 BUSY, bit1 DONE, bit2 ERROR
    uint32_t error() const { return uint32_t(err_); }
    GfxErr   error_code() const { return err_; }
    const std::string& error_detail() const { return err_detail_; }
    void clear_error() { err_ = GfxErr::NONE; err_detail_.clear(); }

    const G3Stats& stats() const { return st_; }
    uint16_t fb_w() const { return fb_w_; }
    uint16_t fb_h() const { return fb_h_; }
    uint8_t  fb_fmt() const { return fb_fmt_; }

private:
    // 光栅化用的屏幕空间顶点: 位置 + 1/w + 颜色(GFX.md §10.5)。
    // 全部是 FP32：§10.10 的 EXACT 级别要求模型与 RTL 用同一套 FP32 运算顺序，
    // 不再用 double 中间量（那会把"可逐位对拍"绑死在参考实现上，RTL 无法复现）。
    struct SVert { float x, y, iw, r, g, b, a, z; };
    struct Rgba { float r = 0, g = 0, b = 0, a = 1; };

    bool fail(GfxErr e, const std::string& why);
    uint32_t bpp() const { return fb_fmt_ == GFX_FMT_RGB565 ? 2u : 4u; }
    uint32_t stride_of() const { return fb_stride_ ? fb_stride_ : uint32_t(fb_w_) * bpp(); }
    bool check_geom() const { return fb_w_ > 0 && fb_h_ > 0 && fb_fmt_ <= GFX_FMT_RGB565; }
    bool clipped(uint32_t x, uint32_t y) const;
    bool in_fb(uint32_t addr, uint32_t bytes) const;

    // 像素流水(复用 2D 的规则, 但 3D 直接写内存: 深度测试要求立即看到本三角形的写入)
    Rgba   expand(uint32_t bits) const;
    uint32_t convert(const Rgba& c) const;
    Rgba   load_pixel(uint32_t addr);
    void   emit_pixel(uint32_t addr, const Rgba& c);
    float  load_depth(uint32_t addr);
    void   store_depth(uint32_t addr, float d);

    bool exec_set_reg(const uint32_t* w);
    bool exec_clear(const uint32_t* w);
    bool exec_draw(const uint32_t* w);
    void raster_triangle(const SVert& v0, const SVert& v1, const SVert& v2, bool clip_en);

    // 寄存器(§10.3)
    uint16_t fb_w_ = 0, fb_h_ = 0, fb_stride_ = 0;
    uint8_t  fb_fmt_ = GFX_FMT_ARGB8888;
    uint32_t depth_base_ = 0;
    uint8_t  depth_test_ = G3_DEPTH_ALWAYS;
    bool     depth_write_ = false;
    uint8_t  cull_mode_ = G3_CULL_NONE;
    uint8_t  blend_mode_ = 0;
    float    vp_x_ = 0, vp_y_ = 0, vp_w_ = 0, vp_h_ = 0;
    uint16_t scissor_x_ = 0, scissor_y_ = 0, scissor_w_ = 0, scissor_h_ = 0;

    Memory&   mem_;
    uint32_t* fb_base_;
    uint32_t* fb_size_;

    bool   busy_ = false, done_ = false;
    GfxErr err_ = GfxErr::NONE;
    std::string err_detail_;
    G3Stats st_;
};

}  // namespace simu
