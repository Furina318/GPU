// sw/frontend/manifest.h —— .kmeta 测试清单的解析(两个前端共用)
#pragma once

#include "generated/gpu_config.h"

#include "cli.h"
#include "image_path.h"

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

namespace fe {

struct EngineCmd {
    uint8_t  op = 0;
    uint8_t  flags = 0;          // CMDS §2.3; bit3 = ASYNC_2D
    std::vector<uint32_t> args;
};

struct MemInit {
    uint32_t    addr = 0;
    std::string file;
};

struct Check {
    uint32_t    addr = 0;
    uint32_t    words = 0;      // 0 = 按文件长度推断
    std::string file;
};

// 一次内核调用(schema 2): image 行给镜像, param 行给常量区, launch 行提交。
struct KernelCall {
    std::string image;
    bool async = false;  // Header ASYNC_LAUNCH, independent of image flags.
    std::vector<std::pair<uint32_t, uint32_t>> params;   // (常量区字节偏移, 值)
    uint32_t    warps = 4;
    bool        has_flags = false;
    uint32_t    flags = 0;
};

// 清单里的一个动作, 按文件顺序执行: 铺数据 / 跑内核 / 提交引擎命令。
struct Action {
    enum Kind { kMem, kKernel, kCmd } kind = kCmd;
    MemInit   mem;
    KernelCall kern;
    EngineCmd  cmd;
};

struct View {
    bool     has = false;
    uint32_t fb_base = gpu::cfg::FB_BASE;
    uint32_t w = 0, h = 0;
};

struct Manifest {
    int         schema = 1;
    std::string name;
    std::string desc;
    std::string dir;            // 清单所在目录(末尾不带 '/')
    View        view;
    std::vector<Action>  actions;   // 按文件顺序执行: mem / kernel / engine cmd
    std::vector<Check>   checks;

    size_t cmd_count() const
    {
        size_t n = 0;
        for (const Action& a : actions) if (a.kind == Action::kCmd) ++n;
        return n;
    }
    size_t kernel_count() const
    {
        size_t n = 0;
        for (const Action& a : actions) if (a.kind == Action::kKernel) ++n;
        return n;
    }

    std::string path_of(const std::string& rel) const
    {
        if (rel.empty()) return rel;
        if (rel[0] == '/') return rel;
        return dir.empty() ? rel : dir + "/" + rel;
    }
};

// 清单路径解析: 先按用户给的相对/绝对路径找; 找不到再按"仓库根/<path>"找。
inline std::string resolve_manifest(const std::string& want, std::vector<std::string>* tried)
{
    std::vector<std::string> cands;
    cands.push_back(want);
    if (want.empty() || want[0] != '/') {
        const std::string ex = fe::exe_dir();
        if (!ex.empty()) cands.push_back(ex + "/../../" + want);
        cands.push_back("../../" + want);
    }
    for (const std::string& c : cands) {
        if (tried) tried->push_back(c);
        if (fe::file_readable(c)) {
            char canon[4096];
            if (realpath(c.c_str(), canon) != nullptr) return std::string(canon);
            return c;
        }
    }
    return {};
}

inline bool read_file_bytes(const std::string& path, std::vector<uint8_t>* out)
{
    FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) return false;
    std::fseek(f, 0, SEEK_END);
    const long n = std::ftell(f);
    std::fseek(f, 0, SEEK_SET);
    if (n < 0) { std::fclose(f); return false; }
    out->resize(size_t(n));
    const size_t got = n ? std::fread(out->data(), 1, size_t(n), f) : 0;
    std::fclose(f);
    return got == size_t(n);
}

inline bool write_file_bytes(const std::string& path, const std::vector<uint8_t>& data)
{
    FILE* f = std::fopen(path.c_str(), "wb");
    if (!f) return false;
    const size_t put = data.empty() ? 0 : std::fwrite(data.data(), 1, data.size(), f);
    std::fclose(f);
    return put == data.size();
}

inline void split_tokens(const std::string& line, std::vector<std::string>* out)
{
    std::string cur;
    for (char c : line) {
        if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
            if (!cur.empty()) { out->push_back(cur); cur.clear(); }
        } else {
            cur.push_back(c);
        }
    }
    if (!cur.empty()) out->push_back(cur);
}

inline bool parse_manifest(const std::string& path, Manifest* m, std::string* err)
{
    std::vector<uint8_t> bytes;
    std::vector<std::string> tried;
    const std::string resolved = resolve_manifest(path, &tried);
    if (resolved.empty() || !read_file_bytes(resolved, &bytes)) {
        *err = "读不到清单 " + path;
        for (const std::string& t : tried) *err += "\n  尝试: " + t;
        return false;
    }
    std::string text(bytes.begin(), bytes.end());
    // 用解析后的路径(可能是仓库根/绝对路径)算基准目录, 清单里的相对文件才对得上。
    const size_t slash = resolved.find_last_of('/');
    m->dir = (slash == std::string::npos) ? std::string(".") : resolved.substr(0, slash);

    KernelCall pending;              // schema 2: image 行之后、launch 行之前的暂存
    bool       pending_image = false;

    size_t pos = 0;
    int lineno = 0;
    while (pos <= text.size()) {
        size_t eol = text.find('\n', pos);
        if (eol == std::string::npos) eol = text.size();
        const std::string line = text.substr(pos, eol - pos);
        pos = eol + 1;
        ++lineno;
        const size_t hash = line.find('#');
        std::vector<std::string> tok;
        split_tokens(hash == std::string::npos ? line : line.substr(0, hash), &tok);
        if (tok.empty()) continue;

        const std::string& key = tok[0];
        auto fail = [&](const std::string& why) {
            *err = path + ":" + std::to_string(lineno) + ": " + why;
            return false;
        };
        if (key == "schema") {
            if (tok.size() != 2) return fail("schema 需要 1 个值");
            m->schema = int(std::strtol(tok[1].c_str(), nullptr, 0));
            if (m->schema != 1 && m->schema != 2)
                return fail("不支持的 schema " + tok[1] + "(本工具支持 1/2)");
        } else if (key == "name") {
            if (tok.size() != 2) return fail("name 需要 1 个值");
            m->name = tok[1];
        } else if (key == "desc") {
            m->desc = line.substr(line.find("desc") + 4);
            while (!m->desc.empty() && (m->desc[0] == ' ' || m->desc[0] == '\t')) m->desc.erase(0, 1);
        } else if (key == "image") {
            if (m->schema < 2) return fail("image 行需要 schema 2");
            if (tok.size() < 2) return fail("image 需要文件路径");
            if (pending_image) return fail("上一个 image 还没有对应的 launch");
            pending.image = tok[1];
            pending_image = true;
        } else if (key == "param") {
            if (m->schema < 2) return fail("param 行需要 schema 2");
            if (!pending_image) return fail("param 必须写在 image 之后");
            if (tok.size() != 3) return fail("param 需要 OFF VALUE");
            const uint32_t off = uint32_t(std::strtoul(tok[1].c_str(), nullptr, 0));
            const uint32_t val = uint32_t(std::strtoul(tok[2].c_str(), nullptr, 0));
            if (off % 4) return fail("param 偏移必须 4 字节对齐");
            // 两个后端都从偏移 0 开始下发单条 PARAMS，最多 256 个数据字。
            if (off >= gpu::cfg::PARAMS_MAX_WORDS * 4) return fail("param 超出单条 PARAMS 的 256 字范围");
            pending.params.emplace_back(off, val);
        } else if (key == "launch") {
            if (m->schema < 2) return fail("launch 行需要 schema 2");
            if (!pending_image) return fail("launch 没有对应的 image");
            for (size_t i = 1; i < tok.size(); ++i) {
                if (tok[i] == "async") { pending.async = true; continue; }
                const size_t eq = tok[i].find('=');
                if (eq == std::string::npos) return fail("launch 需要 k=v 形式");
                const std::string k = tok[i].substr(0, eq);
                const uint32_t v = uint32_t(std::strtoul(tok[i].c_str() + eq + 1, nullptr, 0));
                if (k == "warps") pending.warps = v;
                else if (k == "flags") { pending.has_flags = true; pending.flags = v; }
                else return fail("未知的 launch 字段 " + k);
            }
            if (pending.warps < 1 || pending.warps > gpu::cfg::MAX_WARPS) return fail("launch warps 必须在 1..8");
            Action a; a.kind = Action::kKernel; a.kern = pending;
            m->actions.push_back(a);
            pending = KernelCall{};
            pending_image = false;
        } else if (key == "view") {
            m->view.has = true;
            for (size_t i = 1; i < tok.size(); ++i) {
                const size_t eq = tok[i].find('=');
                if (eq == std::string::npos) return fail("view 需要 k=v 形式");
                const std::string k = tok[i].substr(0, eq);
                const uint32_t v = uint32_t(std::strtoul(tok[i].c_str() + eq + 1, nullptr, 0));
                if (k == "fb_base") m->view.fb_base = v;
                else if (k == "w") m->view.w = v;
                else if (k == "h") m->view.h = v;
                else return fail("未知的 view 字段 " + k);
            }
        } else if (key == "mem") {
            if (tok.size() < 3) return fail("mem 需要 ADDR file=PATH");
            MemInit mi;
            mi.addr = uint32_t(std::strtoul(tok[1].c_str(), nullptr, 0));
            for (size_t i = 2; i < tok.size(); ++i) {
                if (tok[i].rfind("file=", 0) == 0) mi.file = tok[i].substr(5);
                else return fail("mem 只接受 file=PATH");
            }
            if (mi.file.empty()) return fail("mem 缺少 file=");
            Action a; a.kind = Action::kMem; a.mem = mi;
            m->actions.push_back(a);
        } else if (key == "cmd") {
            if (tok.size() < 2) return fail("cmd 缺少操作码");
            EngineCmd c;
            const std::string& op = tok[1];
            if      (op == "gemm")   c.op = gpu::cfg::CMD_GEMM;
            else if (op == "fill")   c.op = gpu::cfg::CMD_2D_FILL;
            else if (op == "blit")   c.op = gpu::cfg::CMD_2D_BLIT;
            else if (op == "draw")   c.op = gpu::cfg::CMD_2D_DRAW;
            else if (op == "setreg") c.op = gpu::cfg::CMD_2D_SET_REG;
            else if (op == "flush")  c.op = gpu::cfg::CMD_2D_FLUSH;
            else if (op.rfind("0x", 0) == 0) {
                bool ok;
                const uint64_t v = parse_u64(op, &ok);
                if (!ok || v > UINT8_MAX) return fail("无效的引擎操作码 " + op);
                c.op = uint8_t(v);
            } else return fail("未知的引擎操作码 " + op + "(fill|blit|draw|setreg|flush|gemm)");
            for (size_t i = 2; i < tok.size(); ++i) {
                if (tok[i] == "async") {
                    if (c.op == gpu::cfg::CMD_GEMM) return fail("GEMM 不支持 async");
                    c.flags |= 1u << gpu::cfg::CFLAG_ASYNC_2D;
                    continue;
                }
                bool ok;
                if (tok[i].rfind("flags=", 0) == 0) {
                    const uint64_t v = parse_u64(tok[i].substr(6), &ok);
                    if (!ok || v > UINT8_MAX) return fail("无效的命令标记 " + tok[i]);
                    c.flags = uint8_t(v);
                    continue;
                }
                const uint64_t v = parse_u64(tok[i], &ok);
                // 保留 2D 负坐标的低 32 位。GEMM 的 14 个载荷字均为无符号数。
                if (!ok || (c.op == gpu::cfg::CMD_GEMM && v > UINT32_MAX))
                    return fail("无效的命令字 " + tok[i]);
                c.args.push_back(uint32_t(v));
            }
            size_t want = c.args.size();
            switch (c.op) {
            case gpu::cfg::CMD_GEMM:
                if (c.flags & ~3u) return fail("GEMM 不支持异步命令标记");
                want = 14;  // word2..15
                break;
            case gpu::cfg::CMD_2D_FILL:
            case gpu::cfg::CMD_2D_DRAW:    want = 4; break;
            case gpu::cfg::CMD_2D_BLIT:    want = 7; break;
            case gpu::cfg::CMD_2D_SET_REG: want = 2; break;
            case gpu::cfg::CMD_2D_FLUSH:   want = 0; break;
            }
            if (c.args.size() != want)
                return fail("引擎操作码 " + std::to_string(c.op) + " 需要 " + std::to_string(want) +
                            " 个参数, 实际 " + std::to_string(c.args.size()));
            Action a; a.kind = Action::kCmd; a.cmd = c;
            m->actions.push_back(a);
        } else if (key == "check") {
            if (tok.size() < 2) return fail("check 需要 ADDR");
            Check c;
            c.addr = uint32_t(std::strtoul(tok[1].c_str(), nullptr, 0));
            for (size_t i = 2; i < tok.size(); ++i) {
                if (tok[i].rfind("file=", 0) == 0) c.file = tok[i].substr(5);
                else if (tok[i].rfind("words=", 0) == 0) c.words = uint32_t(std::strtoul(tok[i].c_str() + 6, nullptr, 0));
                else return fail("check 只接受 words=N file=PATH");
            }
            if (c.file.empty()) return fail("check 缺少 file=");
            m->checks.push_back(c);
        } else {
            return fail("未知的行首 " + key);
        }
    }
    if (pending_image) { *err = path + ": image 之后缺少 launch"; return false; }
    if (m->name.empty()) m->name = path;
    if (m->actions.empty()) { *err = path + ": 清单是空的(没有 mem/cmd/image/launch)"; return false; }
    return true;
}

}  // namespace fe
