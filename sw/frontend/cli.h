// sw/frontend/cli.h —— 两个仿真前端(sim/simulator 与 sim/run-sim)共用的命令行契约
//
// 目标: 同一套选项名、同一套默认值、同一套帮助文本、同一套退出码。
// 后端只保留真正专属的开关(simu: 调试器/CP 脚本; rtl: 波形/ASCII), 用 backends 位掩码标注。
//
// 统一退出码(与 sw/frontend/README 一致):
//   0 = 通过
//   1 = 用法 / 配置 / IO / 命令 / CP 错误(含 LOAD_KERNEL 失败、TIMEOUT)
//   2 = SM / 引擎架构错误
//   3 = 结果校验不符
#pragma once

#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <map>
#include <vector>

namespace fe {

constexpr int kSimu = 1;    // sim/simulator 后端(参考模型)
constexpr int kRtl  = 2;    // sim/run-sim 后端(Verilator RTL)
constexpr int kBoth = kSimu | kRtl;

// 逐像素内核随画布面积增长。保留小任务的超时保护，自动预算不超过 CP 的 32 位寄存器。
inline uint32_t canvas_cycles(uint32_t base, uint32_t w, uint32_t h)
{
    constexpr uint32_t per_pixel = 128;
    const uint64_t pixels = uint64_t(w) * h;
    if (pixels > UINT32_MAX / per_pixel) return UINT32_MAX;
    const uint32_t budget = uint32_t(pixels) * per_pixel;
    return budget > base ? budget : base;
}

constexpr int kOk      = 0;
constexpr int kUsage   = 1;
constexpr int kArch    = 2;
constexpr int kCheck   = 3;

struct OptSpec {
    const char* name;      // 规范名(不带 --)
    char        short_name;// 0 = 无短名
    bool        takes_value;
    int         backends;  // kSimu / kRtl / kBoth
    const char* metavar;   // 值占位符, 帮助里显示
    const char* help;
    const char* group;
    const char* alias_of;  // 非空 = 旧名/别名, 解析时映射到规范名并告警
};

// 组的打印顺序
inline const char* const kGroups[] = {
    "运行", "参数与校验", "输出", "清单测试", "后端专属", "其它",
};

inline const OptSpec* option_table(size_t* n)
{
    static const OptSpec kOpts[] = {
        // ---- 运行 ----
        {"help", 'h', false, kBoth, nullptr,
         "显示本帮助", "运行", nullptr},
        {"image", 0, true, kBoth, "FILE|NAME",
         "内核镜像; 只给名字时按 build/<名字>.bin 查找(默认 clear)", "运行", nullptr},
        {"scene", 0, true, kRtl, "NAME",
         "在 RTL 上跑 2D 应用场景(目前: gfx2d 纯 2D 精灵动画; 与 sw/demo/gfx2d 同一份实现)", "运行", nullptr},
        {"tinygpt-sm", 0, true, kRtl, "DIR",
         "运行 SM 与矩阵引擎前向，读取 sm-request.txt、sm.bin 和 weights.f32", "运行", nullptr},
        {"tinygpt", 0, true, kRtl, "DIR",
         "读取 DIR 中的 request.txt 和 weights.f32，使用 RTL 投影联合生成并写入 DIR/rtl/", "运行", nullptr},
        {"kernel", 0, true, kBoth, "NAME",
         "内核预设名(参数布局/期望值); 省略时按镜像名推断, 推断不出来就只跑不校验", "运行", nullptr},
        {"warps", 0, true, kBoth, "N",
         "启动的 warp 数(1..8); 默认按内核给", "运行", nullptr},
        {"frames", 0, true, kBoth, "N",
         "运行帧数，simu 只跑一帧，RTL 的 sunset 和 weave 窗口默认保留静帧", "运行", nullptr},
        {"fps", 0, true, kRtl, "N",
         "逐帧限速(0 = 不限); 仅带 --view 时有意义", "运行", nullptr},
        {"view", 0, false, kBoth, nullptr,
         "用 SDL2 窗口显示帧缓冲(编译时没找到 SDL2 则不可用)", "运行", nullptr},
        {"debug", 'd', false, kSimu, nullptr,
         "进入交互式调试器(si 单步 / c 继续 / x 看内存 / help)", "运行", nullptr},
        {"param", 0, true, kBoth, "OFF=VAL",
         "覆盖常量区参数: OFF=VAL 是字节偏移(可重复)", "参数与校验", nullptr},
        {"params", 0, true, kBoth, "a,b,c",
         "旧写法: 逗号分隔的值, 依次赋给第 0,1,2... 个字(会换算成字节偏移)", "参数与校验", "param"},
        {"check", 0, false, kBoth, nullptr,
         "做结果校验(默认开)", "参数与校验", nullptr},
        {"verify", 0, false, kBoth, nullptr,
         "同 --check", "参数与校验", "check"},
        {"no-check", 0, false, kBoth, nullptr,
         "不做结果校验", "参数与校验", nullptr},
        {"no-verify", 0, false, kBoth, nullptr,
         "同 --no-check", "参数与校验", "no-check"},
        {"init", 0, false, kBoth, nullptr,
         "预置输入缓冲(默认开, 仅内核模式)", "参数与校验", nullptr},
        {"no-init", 0, false, kBoth, nullptr,
         "不预置输入缓冲(A/B/顶点缓冲保持 0)", "参数与校验", nullptr},
        {"max-cycles", 0, true, kBoth, "N",
         "指定单次等待周期上限并写入 CP，大画布默认按像素数增加预算", "参数与校验", nullptr},
        {"cycles", 0, true, kBoth, "N",
         "同 --max-cycles(兼容旧命令)", "参数与校验", "max-cycles"},
        {"fb", 0, true, kBoth, "WxH",
         "帧缓冲尺寸(等价 --w W --h H)", "参数与校验", nullptr},
        {"w", 0, true, kBoth, "N",
         "帧缓冲宽度", "参数与校验", nullptr},
        {"h", 0, true, kBoth, "N",
         "帧缓冲高度", "参数与校验", nullptr},
        {"fb-base", 0, true, kBoth, "ADDR",
         "帧缓冲基址(默认使用硬件 FB_BASE)", "参数与校验", nullptr},
        {"box", 0, true, kRtl, "N",
         "anim 的方块像素尺寸(旧选项, 仅 anim 预设用)", "参数与校验", nullptr},
        {"div-cost", 0, true, kSimu, "N",
         "div/rem 占用周期(覆盖 Kconfig 默认值)", "后端专属", nullptr},
        {"strict-mem", 0, false, kSimu, nullptr,
         "开启严格访存检查，越出已知内存区即报错", "后端专属", nullptr},

        // ---- 输出 ----
        {"fb-out", 0, true, kBoth, "FILE",
         "把帧缓冲导出为 PPM(尺寸由 --fb/--w/--h 决定)", "输出", nullptr},
        {"ppm-dir", 0, true, kRtl, "DIR",
         "逐帧导出 PPM 到目录(<dir>/frame_0000.ppm ...)", "输出", nullptr},
        {"dump", 0, true, kBoth, "A,L[,FILE]",
         "把全局内存 [A, A+L) 按字导出(可重复)", "输出", nullptr},
        {"dump-regs", 0, false, kSimu, nullptr,
         "运行结束后打印每个 warp 的寄存器堆", "输出", nullptr},
        {"json", 0, true, kBoth, "FILE",
         "把运行结果写成 JSON(清单模式; 字段固定)", "输出", nullptr},
        {"quiet", 0, false, kBoth, nullptr,
         "只打印错误", "输出", nullptr},
        {"verbose", 0, false, kSimu, nullptr,
         "控制台也打印 debug 级日志", "输出", nullptr},
        {"log", 0, true, kSimu, "FILE",
         "运行信息写入日志文件(结构化, 可 grep)", "输出", nullptr},
        {"log-level", 0, true, kSimu, "L",
         "写文件的日志级别: trace|debug|info|warn|error(默认 debug)", "输出", nullptr},
        {"trace", 0, false, kBoth, nullptr,
         "旧名: simu = 逐条指令日志; rtl = CP/SM 状态周期打印", "输出", nullptr},
        {"trace-instr", 0, false, kSimu, nullptr,
         "逐条指令日志(含 cycle/warp/pc)", "输出", "trace"},
        {"trace-rtl", 0, false, kRtl, nullptr,
         "周期打印 CP/SM 状态(比波形轻, 适合定位挂死)", "输出", "trace"},
        {"perf", 0, false, kRtl, nullptr,
         "开启 RTL 软件性能计数(默认开启)", "输出", nullptr},
        {"no-perf", 0, false, kRtl, nullptr,
         "关闭 RTL 软件性能采样和日志", "输出", nullptr},
        {"perf-log", 0, true, kRtl, "FILE",
         "仿真结束后追加性能表格(默认在可执行文件旁的 perf/ 目录)", "输出", nullptr},
        {"ascii", 0, false, kRtl, nullptr,
         "在终端用 ASCII 字符画显示每一帧", "输出", nullptr},
        {"ascii-cols", 0, true, kRtl, "N",
         "ASCII 显示的列数(默认 64)", "输出", nullptr},
        {"ascii-rows", 0, true, kRtl, "N",
         "ASCII 显示的行数(默认按画面比例)", "输出", nullptr},
        {"scale", 0, true, kRtl, "N",
         "SDL 窗口的放大倍数(默认 6)", "输出", nullptr},
        {"vsync", 0, false, kRtl, nullptr,
         "SDL 窗口开启垂直同步", "输出", nullptr},
        {"fst", 0, true, kRtl, "FILE",
         "导出 FST 波形(编译时 TRACE=fst)", "后端专属", nullptr},
        {"vcd", 0, true, kRtl, "FILE",
         "导出 VCD 波形(编译时 TRACE=vcd)", "后端专属", nullptr},

        // ---- 清单测试 ----
        {"manifest", 0, true, kBoth, "FILE",
         "运行 .kmeta 测试清单(与后端无关的同一份用例)", "清单测试", nullptr},
        {"update-golden", 0, false, kBoth, nullptr,
         "不比较, 把清单里 check 指向的黄金文件用实际结果覆盖(生成/更新用)", "清单测试", nullptr},

        // ---- simu 专属的内部开关(保留, 帮助里单列) ----
        {"direct", 0, false, kSimu, nullptr,
         "绕过命令流, 直接 load_img + LAUNCH(对照用)", "后端专属", nullptr},
        {"cp-script", 0, true, kSimu, "FILE",
         "用文本脚本定义整条命令流(CP 边界测试用)", "后端专属", nullptr},
        {"cp-demo", 0, false, kSimu, nullptr,
         "命令流尾部追加 SIGNAL/WAIT/READ_REG/FENCE/NOP/IRQ 自检", "后端专属", nullptr},
        {"cp-fill", 0, true, kSimu, "N",
         "先塞 N 条 8 字 NOP, 用来测队列回绕填充", "后端专属", nullptr},
        {"write-word", 0, true, kSimu, "ADDR=VAL",
         "host 预置一个 32 位字(可重复)", "后端专属", nullptr},
        {"load-extra", 0, true, kSimu, "PATH@ADDR",
         "把原始文件写进全局内存(可重复)", "后端专属", nullptr},
    };
    *n = sizeof(kOpts) / sizeof(kOpts[0]);
    return kOpts;
}

inline const OptSpec* find_long(const std::string& name)
{
    size_t n = 0;
    const OptSpec* t = option_table(&n);
    for (size_t i = 0; i < n; ++i)
        if (name == t[i].name) return &t[i];
    return nullptr;
}

inline const OptSpec* find_short(char c)
{
    size_t n = 0;
    const OptSpec* t = option_table(&n);
    for (size_t i = 0; i < n; ++i)
        if (t[i].short_name == c) return &t[i];
    return nullptr;
}

struct Parsed {
    std::vector<std::pair<std::string, std::string>> items;   // 规范名 -> 值(按出现顺序)
    std::vector<std::string> orig;   // 与 items 平行: 用户实际写的选项名(不含 --)
    std::vector<std::string> positional;

    bool has(const std::string& name) const {
        for (const auto& kv : items) if (kv.first == name) return true;
        return false;
    }
    int count(const std::string& name) const {
        int n = 0;
        for (const auto& kv : items) if (kv.first == name) ++n;
        return n;
    }
    std::string get(const std::string& name, const std::string& def = "") const {
        std::string v = def;
        for (const auto& kv : items) if (kv.first == name) v = kv.second;
        return v;
    }
    std::vector<std::string> all(const std::string& name) const {
        std::vector<std::string> v;
        for (const auto& kv : items) if (kv.first == name) v.push_back(kv.second);
        return v;
    }
};

inline uint64_t parse_u64(const std::string& s, bool* ok = nullptr)
{
    if (s.empty()) { if (ok) *ok = false; return 0; }
    char* end = nullptr;
    errno = 0;
    const unsigned long long v = std::strtoull(s.c_str(), &end, 0);
    const bool good = (end && *end == '\0' && errno == 0);
    if (ok) *ok = good;
    return uint64_t(v);
}

inline bool parse_bool_word(const std::string& s, int* out)
{
    bool ok = false;
    const uint64_t v = parse_u64(s, &ok);
    if (!ok) return false;
    *out = int(v);
    return true;
}

// 解析一行 argv。backend 决定哪些选项可用; 未知/不适用/缺值都返回 false 并填 err。
inline bool parse(int argc, char** argv, int backend, Parsed* out, std::string* err)
{
    bool endopts = false;
    std::vector<std::string> warned;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (!endopts && a == "--") { endopts = true; continue; }
        if (endopts || a.empty() || a[0] != '-' || a == "-") {
            out->positional.push_back(a);
            continue;
        }
        std::string name, val;
        bool has_val = false;
        bool long_form = false;
        if (a.rfind("--", 0) == 0) {
            long_form = true;
            const size_t eq = a.find('=');
            if (eq == std::string::npos) name = a.substr(2);
            else { name = a.substr(2, eq - 2); val = a.substr(eq + 1); has_val = true; }
        } else {
            name = a.substr(1);
        }
        // --h 是"高度", -h 是"帮助": 长选项只查长名, 短选项只查短名, 两者互不吞并。
        const OptSpec* spec = long_form ? find_long(name) : find_short(name[0]);
        if (!spec) { *err = "未知选项 " + a + "(用 --help)"; return false; }
        // 短选项(-d/-h)归一化成规范名, 下游统一按 --debug/--help 取
        if (!long_form && name.size() == 1) name = spec->name;
        if (!(spec->backends & backend)) {
            *err = "选项 " + a + " 不适用于当前后端";
            return false;
        }
        const std::string raw = name;   // 别名解析前: 区分 --param 与旧名 --params
        if (spec->alias_of) {
            bool seen = false;
            for (const auto& w : warned) if (w == name) seen = true;
            if (!seen) {
                std::fprintf(stderr, "提示: %s 是旧名, 已统一为 --%s\n", a.c_str(), spec->alias_of);
                warned.push_back(name);
            }
            name = spec->alias_of;
            spec = find_long(name);
        }
        if (spec->takes_value) {
            if (!has_val) {
                if (i + 1 >= argc) { *err = "--" + name + " 缺少参数"; return false; }
                val = argv[++i];
                has_val = true;
            }
        } else if (has_val) {
            *err = "--" + name + " 不接受参数";
            return false;
        }
        out->items.emplace_back(name, has_val ? val : std::string());
        out->orig.push_back(raw);
    }
    return true;
}

// 参数表: --param 只接受字节偏移 OFF=VAL; 旧名 --params 接受 a,b,c 字下标列表。
// 两处 main 都调这个, 语义只写一遍。
inline bool collect_params(const Parsed& p, std::map<uint32_t, uint32_t>* out, std::string* err)
{
    for (size_t i = 0; i < p.items.size(); ++i) {
        if (p.items[i].first != "param") continue;
        const std::string& s = p.items[i].second;
        const std::string raw = (i < p.orig.size()) ? p.orig[i] : std::string("param");
        const size_t eq = s.find('=');
        if (raw == "params") {
            uint64_t v = 0;
            std::string cur;
            uint32_t idx = 0;
            for (size_t k = 0; k <= s.size(); ++k) {
                if (k == s.size() || s[k] == ',') {
                    if (!cur.empty()) {
                        bool okv = false;
                        v = parse_u64(cur, &okv);
                        if (!okv) {
                            *err = "--params 里有非数字: " + cur;
                            return false;
                        }
                        (*out)[idx * 4] = uint32_t(v);
                        ++idx;
                    }
                    cur.clear();
                } else {
                    cur.push_back(s[k]);
                }
            }
            continue;
        }
        if (eq == std::string::npos) { *err = "--param 需要 OFF=VAL: " + s; return false; }
        bool ok1 = false, ok2 = false;
        const uint64_t off = parse_u64(s.substr(0, eq), &ok1);
        const uint64_t val = parse_u64(s.substr(eq + 1), &ok2);
        if (!ok1 || !ok2) { *err = "--param 需要 OFF=VAL: " + s; return false; }
        if (off % 4) { *err = "--param 的字节偏移必须是 4 的倍数: " + s; return false; }
        (*out)[uint32_t(off)] = uint32_t(val);
    }
    return true;
}

inline void print_help(std::FILE* f, const char* prog, int backend, const char* usage_extra)
{
    std::fprintf(f, "用法: %s [选项]%s\n", prog, usage_extra ? usage_extra : "");
    std::fprintf(f, "\n后端: %s\n", backend == kRtl ? "rtl (sim/run-sim, Verilator)" : "simu (sim/simulator)");
    size_t n = 0;
    const OptSpec* t = option_table(&n);
    for (const char* g : kGroups) {
        bool head = false;
        for (size_t i = 0; i < n; ++i) {
            if (!(t[i].backends & backend) || t[i].alias_of) continue;
            if (std::strcmp(t[i].group, g) != 0) continue;
            if (!head) { std::fprintf(f, "\n%s:\n", g); head = true; }
            char left[96];
            if (t[i].short_name)
                std::snprintf(left, sizeof(left), "  -%c, --%s%s%s", t[i].short_name, t[i].name,
                              t[i].takes_value ? " " : "", t[i].takes_value ? t[i].metavar : "");
            else
                std::snprintf(left, sizeof(left), "  --%s%s%s", t[i].name,
                              t[i].takes_value ? " " : "", t[i].takes_value ? t[i].metavar : "");
            std::fprintf(f, "%-34s %s\n", left, t[i].help);
        }
    }
    std::fprintf(f, "\n退出码: 0 通过; 1 用法/配置/IO/命令/CP 错误; 2 SM/引擎架构错误; 3 结果校验不符\n");
    std::fprintf(f, "清单模式: --manifest FILE 跑后端无关的 2D/命令测试用例(见 sw/frontend/README.md)\n");
}

}  // namespace fe
