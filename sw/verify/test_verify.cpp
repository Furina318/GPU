// sw/verify/test_verify.cpp —— 用例表的自检(零依赖, 不需要 GPU/RTL)
//
// 编译运行:
//   g++ -std=c++17 -Wall -I sw sw/verify/test_verify.cpp -o build/test_verify && ./build/test_verify
//
// 它检查两件最容易坏的事:
//   1. sw/kernels/kernel_specs.h 里的每个内核都有对应的 Case(名字对得上), 反之亦然;
//   2. 每个 Case 的 verify 真的会"报错"—— 给一块没跑过内核的内存, 必须判失败,
//      不能因为参考模型写得太宽松而永远通过(那种校验比没有更糟)。
#include "kernels/kernel_specs.h"
#include "verify/cases_builtin.h"

#include <cstdio>
#include <map>
#include <string>
#include <vector>

namespace {

int g_fail = 0;

void check(bool ok, const std::string& what)
{
    std::printf("  %s %s\n", ok ? "\x1b[32m✓\x1b[0m" : "\x1b[31m✗\x1b[0m", what.c_str());
    if (!ok) ++g_fail;
}

// 一块稀疏内存: 没写过的地址读出来是 0(和真实全局内存的"预清零"一致)
struct FakeMem final : gpu::verify::Mem {
    uint32_t read(uint32_t addr) override {
        auto it = mem.find(addr);
        return it == mem.end() ? 0u : it->second;
    }
    void write(uint32_t addr, uint32_t v) override { mem[addr] = v; }
    std::map<uint32_t, uint32_t> mem;
};

struct FakeLog final : gpu::verify::LogSink {
    void info(const std::string& msg) override {
        ++infos;
        if (msg.find("校验通过") != std::string::npos) ++passed_msgs;
    }
    void error(const std::string& msg) override { ++errors; last = msg; }
    int infos = 0, errors = 0, passed_msgs = 0;
    std::string last;
};

const gpu::kernels::Spec* find_spec(const char* name)
{
    return gpu::kernels::find(name);
}

size_t spec_count()
{
    return sizeof(gpu::kernels::kSpecs) / sizeof(gpu::kernels::kSpecs[0]);
}

}  // namespace

int main()
{
    std::printf("== 用例表与参数表一致 ==\n");
    {
        size_t n = 0;
        const gpu::verify::Case* table = gpu::verify::case_table(&n);
        check(n > 0, "用例表非空");
        for (size_t i = 0; i < n; ++i) {
            const char* name = table[i].name;
            check(find_spec(name) != nullptr,
                  std::string("用例 ") + name + " 在 kernel_specs 里有参数表");
            check(gpu::verify::find(name) == &table[i], std::string("find(") + name + ") 能查到");
        }
        for (size_t i = 0; i < spec_count(); ++i) {
            const char* name = gpu::kernels::kSpecs[i].name;
            check(gpu::verify::find(name) != nullptr,
                  std::string("内核 ") + name + " 有对应的 Case(输入/校验)");
        }
    }

    std::printf("\n== 参考模型必须真的会报错(未跑内核的内存) ==\n");
    {
        size_t n = 0;
        const gpu::verify::Case* table = gpu::verify::case_table(&n);
        for (size_t i = 0; i < n; ++i) {
            const gpu::verify::Case& c = table[i];
            if (!c.verify) continue;
            FakeMem mem;
            FakeLog log;
            gpu::verify::Ctx ctx{mem, log};
            ctx.lanes = 32;
            ctx.fb_w = 64;
            ctx.fb_h = 64;
            // 先用参数表把常量区填好(和两个前端做的事一样), 再初始化输入缓冲
            if (const gpu::kernels::Spec* s = find_spec(c.name)) {
                gpu::kernels::Env env;
                env.fb_w = ctx.fb_w;
                env.fb_h = ctx.fb_h;
                env.warps = 4;
                gpu::kernels::fill(*s, env, ctx.params);
            }
            gpu::verify::view(c.name, ctx);
            gpu::verify::init(c.name, ctx);
            gpu::verify::frame_params(c.name, ctx);
            // 输出区一个字节都没跑过 ⇒ 校验必须失败(并留下诊断)
            const int rc = gpu::verify::verify(c.name, ctx);
            check(rc != 0, std::string(c.name) + ": 未跑内核时判定失败");
            check(log.errors > 0, std::string(c.name) + ": 失败时有错误诊断");
            check(log.passed_msgs == 0, std::string(c.name) + ": 失败时不打「校验通过」");
        }
    }

    std::printf("\n== 未知内核: 不校验、也不报错 ==\n");
    {
        FakeMem mem;
        FakeLog log;
        gpu::verify::Ctx ctx{mem, log};
        check(!gpu::verify::has_case("no_such_kernel"), "has_case 对未知内核返回 false");
        check(gpu::verify::verify("no_such_kernel", ctx) == 0, "未知内核的 verify 视为通过");
        check(!gpu::verify::init("no_such_kernel", ctx), "未知内核的 init 什么都不做");
    }

    std::printf("\n%s 共 %d 项失败\n", g_fail ? "\x1b[31mFAILED\x1b[0m" : "\x1b[32mPASSED\x1b[0m", g_fail);
    return g_fail ? 1 : 0;
}
