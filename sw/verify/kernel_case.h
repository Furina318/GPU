// sw/verify/kernel_case.h —— 内核共性知识的注册表(L4 之上的"内核用例"层)
//
// 解决的问题: "跑一个内核"除了命令流, 还有三份**每个内核都不一样的**知识:
//   1. 输入缓冲怎么初始化(矩阵 A/B、顶点数组、带 NaN 的测试向量…)
//   2. 常量区参数怎么随帧变化(anim 的 frame 与配色)
//   3. 结果怎么校验(参考模型逐像素/逐元素重算)
// 这些以前散落在 sim/simulator/src/main.cpp 与 sim/run-sim/tb_main.cpp 两份拷贝里,
// 加一个内核就要在两个 main 里各写一遍。本文件把它们收成一张表: 加内核 = 在
// cases_builtin.h 里加一个 Case 项, 两个前端**都不用改**。
//
// 使用方式(两个前端都在用同一段):
//     Ctx ctx{mem, log, ...};            // mem/log 是前端各写一份的适配器
//     ctx.params = 常量区参数;
//     verify::init(name, ctx);           // 1. 铺输入缓冲(没有就跳过)
//     verify::frame_params(name, ctx);   // 2. 每帧覆盖动态参数
//     ... 下发 PARAMS/LAUNCH/WAIT ...
//     if (verify::verify(name, ctx)) ... // 3. 校验结果(没有参考模型就返回 0)
//
// 约定: header-only, C++17, 只依赖标准库与硬件配置。
#pragma once

#include "generated/gpu_config.h"

#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <string>
#include <vector>

namespace gpu::verify {

// ---------------------------------------------------------------------------
//  两个注入点: 前端把"读内存/写内存"和"打日志"接到自己的实现上
// ---------------------------------------------------------------------------
struct Mem {
    virtual ~Mem() = default;
    virtual uint32_t read(uint32_t addr) = 0;
    virtual void write(uint32_t addr, uint32_t word) = 0;
};

struct LogSink {
    virtual ~LogSink() = default;
    virtual void info(const std::string& msg) = 0;   // 成功/进度
    virtual void error(const std::string& msg) = 0;  // 失败诊断
};

// FP32 位模式 <-> 浮点(内核结果按位比较, 所以这两步不能省)
inline uint32_t fbits(float f) {
    uint32_t u = 0;
    std::memcpy(&u, &f, 4);
    return u;
}
inline float as_fp(uint32_t u) {
    float f = 0.0f;
    std::memcpy(&f, &u, 4);
    return f;
}

// ---------------------------------------------------------------------------
//  一次校验的上下文: 谁的内存、往哪打日志、画面多大、第几帧、常量区是什么
// ---------------------------------------------------------------------------
struct Ctx {
    Ctx(Mem& m, LogSink& l) : mem(m), log(l) {}

    Mem& mem;
    LogSink& log;

    uint32_t fb_base = gpu::cfg::FB_BASE;   // 帧缓冲基址(前端按 --fb-base / 内核预设填)
    uint32_t fb_w = 0, fb_h = 0;       // 画面尺寸; 0 = 还没定, 由 Case::view 补
    uint32_t lanes = 0;                // 本配置的总 lane 数 = warps * 8
    uint32_t frame = 0;                // 第几帧(逐帧内核用)
    bool fb_base_given = false;        // 前端是否显式指定过(显式就不覆盖)
    bool w_given = false, h_given = false;

    std::map<uint32_t, uint32_t> params;   // 常量区: 字节偏移 → 值
    std::vector<uint8_t> reference;        // 当前请求的逐帧 CPU 参考状态

    // 参数查询(带默认值): 与内核自己的 gp(off, def) 语义一致
    uint32_t p(uint32_t off, uint32_t def) const {
        auto it = params.find(off);
        return it == params.end() ? def : it->second;
    }
    float pf(uint32_t off, float def = 0.0f) const { return as_fp(p(off, fbits(def))); }
    uint32_t r(uint32_t addr) { return mem.read(addr); }
    void w(uint32_t addr, uint32_t v) { mem.write(addr, v); }
};

// 拼一条消息(内核用例里要打带数字的诊断, 但不想依赖 printf 族)
inline std::string fmt(const char* f, ...) {
    char buf[512];
    va_list ap;
    va_start(ap, f);
    std::vsnprintf(buf, sizeof(buf), f, ap);
    va_end(ap);
    return std::string(buf);
}

// ---------------------------------------------------------------------------
//  一个内核 = 一张表项。四个钩子都可空。
// ---------------------------------------------------------------------------
struct Case {
    const char* name;                     // 与镜像同名: build/<name>.bin
    // 画布约束: 内核只支持某些尺寸时在这里改 *w/*h(并往 log 说一句)
    void (*canvas)(uint32_t* w, uint32_t* h, LogSink& log);
    void (*view)(Ctx&);                   // 画面默认视口(不写帧缓冲的内核把输出区当画面)
    void (*init)(Ctx&);                   // 输入缓冲初始化
    void (*frame_params)(Ctx&);           // 每帧覆盖常量区里会变的项
    int (*verify)(Ctx&);                  // 参考模型: 0 通过, 非 0 失败
};

// 用例表由 cases_builtin.h 定义; 这里只做声明, 保证"加内核不用改本文件"
const Case* case_table(size_t* n);

inline const Case* find(const char* name) {
    if (!name) return nullptr;
    size_t n = 0;
    const Case* t = case_table(&n);
    for (size_t i = 0; i < n; ++i)
        if (t[i].name && std::strcmp(t[i].name, name) == 0) return &t[i];
    return nullptr;
}

// 三个调用点: 找不到对应的 Case 就"什么都不做"(未知内核只跑不校验)
inline void canvas(const char* name, uint32_t* w, uint32_t* h, LogSink& log) {
    if (const Case* c = find(name); c && c->canvas) c->canvas(w, h, log);
}
inline bool init(const char* name, Ctx& ctx) {
    const Case* c = find(name);
    if (!c || !c->init) return false;
    c->init(ctx);
    return true;
}
inline void view(const char* name, Ctx& ctx) {
    if (const Case* c = find(name); c && c->view) c->view(ctx);
}
inline void frame_params(const char* name, Ctx& ctx) {
    if (const Case* c = find(name); c && c->frame_params) c->frame_params(ctx);
}
inline int verify(const char* name, Ctx& ctx) {
    const Case* c = find(name);
    if (!c || !c->verify) return 0;      // 没有参考模型: 视为通过
    return c->verify(ctx);
}
inline bool has_verifier(const char* name) {
    const Case* c = find(name);
    return c && c->verify;
}
inline bool has_case(const char* name) { return find(name) != nullptr; }

}  // namespace gpu::verify
