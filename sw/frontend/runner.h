// sw/frontend/runner.h —— 清单执行器(两个前端共用的同一段控制流)
//
// 流程固定: 建视图 → 铺输入 → 逐条引擎命令 → 跑 → 读回比较 → 汇总/JSON。
// 后端只实现 Backend 的接口(simu: Machine+CommandProcessor; rtl: Gpu+RtlPort),
// 所以同一份 .kmeta 在两个后端上走的代码路径完全一致。
#pragma once

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "driver/cmd_builder.h"
#include "frontend/cli.h"
#include "frontend/manifest.h"

namespace fe {

struct RunOptions {
    bool update_golden = false;
    bool quiet = false;
};

struct RunResult {
    int      exit_code = kOk;
    uint64_t cycles = 0;
    int      commands = 0;
    int      checks = 0;
    int      failed = 0;
    std::string error;
};

struct Backend {
    virtual ~Backend() = default;
    virtual const char* name() const = 0;
    virtual void begin() {}                       // 清命令环等(rtl 的 rewind)
    virtual void poke(uint32_t addr, uint32_t word) = 0;
    virtual uint32_t peek(uint32_t addr) = 0;
    virtual void set_view(const View& v) = 0;      // 设 fb_base / 画布尺寸
    virtual bool submit_gemm(const gpu::cmd::Cmd& cmd, std::string* err) = 0;
    virtual bool submit_2d(uint8_t op, const std::vector<uint32_t>& args, uint8_t flags, std::string* err) = 0;
    // schema 2: 装镜像 + 写常量区 + 提交 LAUNCH(后端各自实现, 语义一致)
    virtual bool kernel_image(const KernelCall& k, const std::string& resolved_path, std::string* err) = 0;
    virtual bool run(uint64_t max_cycles, std::string* err) = 0;
    virtual uint64_t cycles() const { return 0; }
};

inline std::string hex32(uint32_t v)
{
    char b[16];
    std::snprintf(b, sizeof(b), "0x%08x", v);
    return b;
}

inline void json_escape(const std::string& s, std::string* out)
{
    for (char c : s) {
        switch (c) {
        case '"':  *out += "\\\""; break;
        case '\\': *out += "\\\\"; break;
        case '\n': *out += "\\n";  break;
        default:   *out += c;      break;
        }
    }
}

inline bool write_json(const std::string& path, const Manifest& m, const char* backend,
                       const RunResult& r)
{
    std::string j = "{\n";
    j += "  \"schema\": 1,\n";
    j += "  \"backend\": \""; json_escape(backend, &j); j += "\",\n";
    j += "  \"name\": \""; json_escape(m.name, &j); j += "\",\n";
    j += "  \"commands\": " + std::to_string(r.commands) + ",\n";
    j += "  \"cycles\": " + std::to_string(r.cycles) + ",\n";
    j += "  \"checks\": " + std::to_string(r.checks) + ",\n";
    j += "  \"failed\": " + std::to_string(r.failed) + ",\n";
    j += "  \"ok\": ";
    j += (r.exit_code == kOk ? "true" : "false");
    j += ",\n  \"exit_code\": " + std::to_string(r.exit_code) + "\n}\n";
    FILE* f = std::fopen(path.c_str(), "wb");
    if (!f) return false;
    const bool ok = std::fwrite(j.data(), 1, j.size(), f) == j.size();
    std::fclose(f);
    return ok;
}

// 返回统一退出码(0/1/3), 并填 res。
inline int run_manifest(const Manifest& m, Backend& be, const RunOptions& opt,
                        uint64_t max_cycles, RunResult* res)
{
    res->commands = int(m.cmd_count());
    res->checks = int(m.checks.size());
    if (m.checks.empty() && !opt.update_golden) {
        res->error = "清单没有任何 check(拒绝静默通过; 生成黄金请用 --update-golden)";
        res->exit_code = kUsage;
        return res->exit_code;
    }
    if (!opt.quiet)
        std::printf("[manifest] %s: %zu 条命令, %zu 次内核, %zu 项校验, 后端 %s\n",
                    m.name.c_str(), m.cmd_count(), m.kernel_count(), m.checks.size(), be.name());

    be.begin();
    be.set_view(m.view);

    // 两个后端都在 host 侧直接写数据和镜像，CP 在敲门后才读取它们。
    // 后续 mem 或复用镜像槽之前提交前一批，独立的 2D 与内核仍可一起提交。
    auto drain = [&]() {
        std::string err;
        if (be.run(max_cycles, &err)) return true;
        res->error = "运行失败: " + err;
        res->exit_code = kUsage;
        return false;
    };
    bool pending = false, image_pending = false;
    for (const Action& a : m.actions) {
        if ((pending && a.kind == Action::kMem) || (image_pending && a.kind == Action::kKernel)) {
            if (!drain()) return res->exit_code;
            be.begin();
            pending = image_pending = false;
        }
        if (a.kind == Action::kMem) {
            std::vector<uint8_t> bytes;
            const std::string p = m.path_of(a.mem.file);
            if (!read_file_bytes(p, &bytes)) {
                res->error = "读不到输入文件 " + p;
                res->exit_code = kUsage;
                return res->exit_code;
            }
            if (bytes.size() % 4) {
                res->error = "输入文件 " + p + " 长度不是 4 的倍数";
                res->exit_code = kUsage;
                return res->exit_code;
            }
            for (size_t i = 0; i < bytes.size(); i += 4) {
                uint32_t w = uint32_t(bytes[i]) | (uint32_t(bytes[i + 1]) << 8) |
                             (uint32_t(bytes[i + 2]) << 16) | (uint32_t(bytes[i + 3]) << 24);
                be.poke(a.mem.addr + uint32_t(i), w);
            }
            if (!opt.quiet)
                std::printf("[manifest] 输入 %s → 0x%08x (%zu 字)\n", p.c_str(), a.mem.addr, bytes.size() / 4);
        } else if (a.kind == Action::kKernel) {
            pending = image_pending = true;
            const std::string p = m.path_of(a.kern.image);
            std::string err;
            if (!be.kernel_image(a.kern, p, &err)) {
                res->error = "内核 " + p + " 失败: " + err;
                res->exit_code = kUsage;
                return res->exit_code;
            }
            if (!opt.quiet)
                std::printf("[manifest] 内核 %s: warps=%u%s\n", p.c_str(), a.kern.warps,
                            a.kern.has_flags ? " (flags 显式)" : "");
        } else {
            pending = true;
            std::string err;
            if (a.cmd.op == gpu::cfg::CMD_GEMM) {
                if (a.cmd.args.size() != 14) {
                    res->error = "GEMM 需要 word2..15";
                    return res->exit_code = kUsage;
                }
                uint32_t desc[16] = {uint32_t(a.cmd.flags) << 8};
                for (size_t i = 0; i < 14; ++i) desc[i+2] = a.cmd.args[i];
                if (!be.submit_gemm(gpu::cmd::gemm(desc), &err)) {
                    res->error = "提交 GEMM 失败: " + err;
                    return res->exit_code = kUsage;
                }
            } else if (!be.submit_2d(a.cmd.op, a.cmd.args, a.cmd.flags, &err)) {
                res->error = "提交 2D 命令 " + hex32(a.cmd.op) + " 失败: " + err;
                res->exit_code = kUsage;
                return res->exit_code;
            }
        }
    }

    if (!drain()) return res->exit_code;
    res->cycles = be.cycles();

    // 4. 逐项校验
    for (const Check& c : m.checks) {
        const std::string p = m.path_of(c.file);
        std::vector<uint8_t> expect;
        uint32_t words = c.words;
        if (!opt.update_golden) {
            if (!read_file_bytes(p, &expect)) {
                res->error = "读不到黄金文件 " + p + "(生成: 加 --update-golden 跑一遍)";
                res->exit_code = kUsage;
                return res->exit_code;
            }
            if (!words) words = uint32_t(expect.size() / 4);
            if (expect.size() != size_t(words) * 4) {
                res->error = "黄金文件 " + p + " 长度(" + std::to_string(expect.size()) +
                             "B)与 words=" + std::to_string(words) + " 不符";
                res->exit_code = kUsage;
                return res->exit_code;
            }
        } else if (!words) {
            res->error = "更新黄金需要 check 行写出 words=N: " + p;
            res->exit_code = kUsage;
            return res->exit_code;
        }
        std::vector<uint8_t> got(size_t(words) * 4);
        for (uint32_t i = 0; i < words; ++i) {
            const uint32_t w = be.peek(c.addr + i * 4);
            got[size_t(i) * 4 + 0] = uint8_t(w);
            got[size_t(i) * 4 + 1] = uint8_t(w >> 8);
            got[size_t(i) * 4 + 2] = uint8_t(w >> 16);
            got[size_t(i) * 4 + 3] = uint8_t(w >> 24);
        }
        if (opt.update_golden) {
            if (!write_file_bytes(p, got)) {
                res->error = "写不了黄金文件 " + p;
                res->exit_code = kUsage;
                return res->exit_code;
            }
            if (!opt.quiet) std::printf("[check] 0x%08x %u 字 → 已更新 %s\n", c.addr, words, p.c_str());
            continue;
        }
        bool ok = (got == expect);
        if (!ok) {
            ++res->failed;
            uint32_t first = 0;
            for (uint32_t i = 0; i < words; ++i) {
                if (std::memcmp(&got[size_t(i) * 4], &expect[size_t(i) * 4], 4) != 0) { first = i; break; }
            }
            const uint32_t a = uint32_t(got[size_t(first) * 4]) |
                               (uint32_t(got[size_t(first) * 4 + 1]) << 8) |
                               (uint32_t(got[size_t(first) * 4 + 2]) << 16) |
                               (uint32_t(got[size_t(first) * 4 + 3]) << 24);
            const uint32_t e = uint32_t(expect[size_t(first) * 4]) |
                               (uint32_t(expect[size_t(first) * 4 + 1]) << 8) |
                               (uint32_t(expect[size_t(first) * 4 + 2]) << 16) |
                               (uint32_t(expect[size_t(first) * 4 + 3]) << 24);
            std::fprintf(stderr,
                         "[check] 0x%08x %u 字: 不符(首个差异 +%u: 得到 %s, 期望 %s)\n",
                         c.addr, words, first, hex32(a).c_str(), hex32(e).c_str());
        } else if (!opt.quiet) {
            std::printf("[check] 0x%08x %u 字: 通过\n", c.addr, words);
        }
    }

    res->exit_code = res->failed ? kCheck : kOk;
    if (!opt.quiet) {
        if (res->failed)
            std::printf("[manifest] 校验失败: %d/%d 项\n", res->failed, res->checks);
        else if (!opt.update_golden)
            std::printf("[manifest] 校验通过: %d/%d 项\n", res->checks, res->checks);
    }
    return res->exit_code;
}

}  // namespace fe
