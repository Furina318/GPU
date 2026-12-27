// sw/frontend/image_path.h —— 镜像定位的唯一样式(两个前端共用)
//
// 规约: --image 只给名字(clear)时, 依次尝试
//   1. 当前目录(原样 / 名字.bin)
//   2. <可执行文件目录>/../../simulator/build/
//   3. sim/run-sim/build/<配置>/ 下的可执行文件按构建目录定位
//   4. <当前目录>/sim/simulator/build/(站在仓库根目录时)
// 每个目录先试 <名字>.bin, 再试裸名字(避免撞上 build/ 里同名的 ELF demo)。
// 有 '/' 的路径按原样/当前目录解析, 不再拼 .bin。
#pragma once

#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include <unistd.h>

namespace fe {

inline bool file_readable(const std::string& path)
{
    FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) return false;
    std::fclose(f);
    return true;
}

inline std::string exe_dir()
{
    char buf[4096] = {0};
    const ssize_t n = ::readlink("/proc/self/exe", buf, sizeof(buf) - 1);
    if (n <= 0) return {};
    std::string p(buf, size_t(n));
    const size_t slash = p.find_last_of('/');
    return (slash == std::string::npos) ? std::string{} : p.substr(0, slash);
}

inline std::string strip_bin(std::string name)
{
    if (name.size() > 4 && name.compare(name.size() - 4, 4, ".bin") == 0)
        name.resize(name.size() - 4);
    return name;
}

// 返回空串 = 没找到; tried 用于报错时列出路径
inline std::string resolve_image(const std::string& want, std::vector<std::string>* tried)
{
    std::string base = want;
    if (base.find('/') == std::string::npos) base = strip_bin(base);
    std::vector<std::string> dirs;
    dirs.push_back("");
    const std::string ex = fe::exe_dir();
    if (!ex.empty()) dirs.push_back(ex + "/../../simulator/build");
    const auto nested = ex.rfind("/run-sim/build/");
    if (nested != std::string::npos) dirs.push_back(ex.substr(0, nested) + "/simulator/build");
    dirs.push_back("sim/simulator/build");
    for (const std::string& d : dirs) {
        const std::string prefix = d.empty() ? std::string() : d + "/";
        for (const char* ext : {".bin", ""}) {
            const std::string cand = prefix + base + ext;
            if (tried) tried->push_back(cand);
            if (file_readable(cand)) {
                char canon[4096];
                if (realpath(cand.c_str(), canon) != nullptr) return std::string(canon);
                return cand;
            }
        }
    }
    return {};
}

inline std::string base_name(std::string path)
{
    const size_t slash = path.find_last_of("/\\");
    if (slash != std::string::npos) path = path.substr(slash + 1);
    const size_t dot = path.find_last_of('.');
    return (dot == std::string::npos) ? path : path.substr(0, dot);
}

}  // namespace fe
