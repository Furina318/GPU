// sw/kernels/kernel_specs.h —— 内核的"常量区参数表"
//
// 参数怎么进 GPU(CMDS §6.10): 常量区在 CONST_BASE(0x0200_0000), PARAMS 命令把
// 命令字里的若干 32 位字搬进去, 偏移就是这里的 off(字节)。内核约定的布局写在
// 各自 sw/kernels/*.S 的文件头注释里。
//
// 表达式的三种来源:
//   kImm        常数(地址、颜色、整数)
//   kF32        以 FP32 位模式写入(内核用 fld 读)
//   kFbPixels   fb_w * fb_h(像素数)
//   kFbW / kFbWm1 / kLog2FbW   帧宽及其派生量(掩码、移位)
//   kWarpsLanes warps * 8(lane 数; 驱动契约: N 按 lane 切分)

#pragma once

#include <cmath>
#include <cstdint>
#include <cstring>
#include <map>
#include <string>

namespace gpu {
namespace kernels {

constexpr uint32_t kLanesPerWarp = 8;

enum class Src : uint8_t {
    kImm = 0,
    kF32,
    kFbPixels,
    kFbW,
    kFbWm1,
    kLog2FbW,
    kWarpsLanes,
};

struct Param {
    uint32_t off;   // 常量区内的字节偏移
    Src      src;
    uint32_t imm;   
};

struct Spec {
    const char*  name;
    int          warps;    // 默认并发 warp 数(--warps 可覆盖)
    const Param* params;
    size_t       n;
};

// 求值环境: 画面尺寸 + 生效的 warp 数
struct Env {
    uint32_t fb_w = 1;
    uint32_t fb_h = 1;
    uint32_t warps = 4;
};

inline uint32_t fbits(float f)
{
    uint32_t u = 0;
    std::memcpy(&u, &f, sizeof u);
    return u;
}

// 一个 32 位常量表达式: 常数 / FP32 / 由 Env 派生
inline uint32_t eval(const Param& p, const Env& e)
{
    switch (p.src) {
    case Src::kImm:       return p.imm;
    case Src::kF32:       return p.imm;
    case Src::kFbPixels:  return e.fb_w * e.fb_h;
    case Src::kFbW:       return e.fb_w;
    case Src::kFbWm1:     return e.fb_w - 1u;
    case Src::kLog2FbW:   return uint32_t(std::log2(double(e.fb_w ? e.fb_w : 1u)));
    case Src::kWarpsLanes:return e.warps * kLanesPerWarp;
    }
    return 0;
}

// 按下标求值(便于自检: 同一张表在 host 侧算一遍再和 GPU 读回比对)
inline uint32_t eval_index(const Spec& s, size_t i, uint32_t fb_w, uint32_t fb_h, uint32_t warps)
{
    Env e{fb_w, fb_h, warps};
    return eval(s.params[i], e);
}

// 把一张表填进 {字节偏移 -> 值}
inline void fill(const Spec& s, const Env& e, std::map<uint32_t, uint32_t>& out)
{
    for (size_t i = 0; i < s.n; ++i) out[s.params[i].off] = eval(s.params[i], e);
}

// 内核表

static const Param kClearParams[] = {
    { 0, Src::kFbPixels,  0 },                    // N = 像素数
    { 4, Src::kImm,       0xFF00FF00u },          // color = ARGB8888(不透明绿)
    { 8, Src::kWarpsLanes, 0 },                   // stride_elems(驱动契约: 等于 lane 数)
};

static const Param kGouraudParams[] = {
    {  0, Src::kImm, 0x1000'0000u },              // in_base(顶点输入缓冲)
    {  4, Src::kImm, 0x1000'1000u },              // out_base(顶点输出缓冲)
    {  8, Src::kImm, 32 },                        // N ≤ num_warps*8
    { 12, Src::kF32, fbits(1.5f) },               // m00
    { 16, Src::kF32, fbits(0.25f) },              // m01
    { 20, Src::kF32, fbits(-0.5f) },              // m10
    { 24, Src::kF32, fbits(2.0f) },               // m11
    { 28, Src::kF32, fbits(3.0f) },               // tx
    { 32, Src::kF32, fbits(-1.0f) },              // ty
    { 36, Src::kImm, 24 },                        // stride_bytes
};

static const Param kAbsParams[] = {
    { 0, Src::kImm, 0x1000'0000u },               // base(输入缓冲, 结果原地写回)
    { 4, Src::kImm, 32 },                         // N
};

static const Param kAnimParams[] = {
    {  0, Src::kFbPixels, 0 },                    // N
    {  4, Src::kWarpsLanes, 0 },                  // stride_elems(驱动契约)
    {  8, Src::kImm, 0x1000'0000u },              // fb_base
    { 12, Src::kImm, 0 },                         // frame(host 每帧改这一个字)
    { 16, Src::kFbWm1, 0 },                       // W_mask
    { 20, Src::kLog2FbW, 0 },                     // H_shift
    { 24, Src::kImm, 12 },                        // box_size(菱形半径)
    { 28, Src::kImm, 0xFF102040u },               // bg0
    { 32, Src::kImm, 0xFF2060A0u },               // bg1
    { 36, Src::kImm, 0xFFFFC040u },               // box_color
};

static const Param kCarVtxParams[] = {
    {  0, Src::kImm, 0x1000'0000u },              // vtx_base
    {  4, Src::kF32, fbits(24.0f) },              // car_x
    {  8, Src::kF32, fbits(12.0f) },              // car_y
    { 12, Src::kF32, fbits(40.0f) },              // body_w
    { 16, Src::kF32, fbits(18.0f) },              // body_h
    { 20, Src::kF32, fbits(0.25f) },              // shear(高光随手绘轮廓倾斜)
    { 24, Src::kF32, fbits(0.75f) }, { 28, Src::kF32, fbits(0.90f) },   // 顶边 rgba
    { 32, Src::kF32, fbits(1.00f) }, { 36, Src::kF32, fbits(0.35f) },   // 顶边 rgba
    { 40, Src::kF32, fbits(0.30f) }, { 44, Src::kF32, fbits(0.55f) },   // 底边 rgba
    { 48, Src::kF32, fbits(0.95f) }, { 52, Src::kF32, fbits(0.15f) },   // 底边 rgba
};

static const Param kCarParams[] = {
    {  0, Src::kImm, 128u * 64u },                // N(逐像素版固定 128x64 画布)
    {  4, Src::kWarpsLanes, 0 },                  // stride_elems(驱动契约)
    {  8, Src::kImm, 0x1000'0000u },              // fb_base
    { 12, Src::kImm, 16 },                        // car_x
    { 16, Src::kImm, 26 },                        // car_y
    { 20, Src::kImm, 127 },                       // W_mask
    { 24, Src::kImm, 7 },                         // H_shift = log2(128)
    { 28, Src::kImm, 0x8000'0000u },              // sprite_base
    { 32, Src::kImm, 24 }, { 36, Src::kImm, 12 }, // sprite_w/h
    { 40, Src::kImm, 0xFF1E4A1Eu },               // grass
    { 44, Src::kImm, 0xFF4A4A4Au },               // road
    { 48, Src::kImm, 0xFFD8D8D8u },               // dash
    { 52, Src::kImm, 20 }, { 56, Src::kImm, 24 }, // road_top/h
    { 60, Src::kImm, 31 }, { 64, Src::kImm, 2 },  // dash_y/h
};

static const Param kMatmulParams[] = {
    {  0, Src::kImm, 0x1000'0000u },              // a_base(A 列主序, M×K)
    {  4, Src::kImm, 0x1000'1000u },              // b_base(B 行主序, K×N)
    {  8, Src::kImm, 0x1000'2000u },              // c_base(C 行主序, M×N)
    { 12, Src::kImm, 32 },                        // M
    { 16, Src::kImm, 32 },                        // N(内核要求 32)
    { 20, Src::kImm, 32 },                        // K
};

#define GPU_SPEC(name, warps, arr) { name, warps, arr, sizeof(arr) / sizeof(arr[0]) }

static const Spec kSpecs[] = {
    GPU_SPEC("clear",   4, kClearParams),
    GPU_SPEC("gouraud", 4, kGouraudParams),
    GPU_SPEC("abs",     4, kAbsParams),
    GPU_SPEC("anim",    4, kAnimParams),
    GPU_SPEC("car_vtx", 1, kCarVtxParams),
    GPU_SPEC("car",     4, kCarParams),
    GPU_SPEC("matmul",  4, kMatmulParams),
};

#undef GPU_SPEC

inline const Spec* find(const std::string& name)
{
    for (const Spec& s : kSpecs)
        if (name == s.name) return &s;
    return nullptr;
}

}  // namespace kernels
}  // namespace gpu
