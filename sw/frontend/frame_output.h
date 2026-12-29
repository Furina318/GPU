#pragma once

#include <cstdint>
#include <cstdio>
#include <sys/stat.h>
#include <string>
#include <vector>

namespace fe {

inline bool write_ppm(const std::string& path, const std::vector<uint32_t>& px, int w, int h) {
    FILE* file = std::fopen(path.c_str(), "wb");
    if (!file) return false;
    bool ok = std::fprintf(file, "P6\n%d %d\n255\n", w, h) > 0;
    for (uint32_t c : px) {
        const uint8_t rgb[] = {uint8_t(c >> 16), uint8_t(c >> 8), uint8_t(c)};
        if (std::fwrite(rgb, 1, 3, file) != 3) { ok = false; break; }
    }
    return std::fclose(file) == 0 && ok;
}

inline bool write_frame(const std::string& dir, uint32_t frame,
                        const std::vector<uint32_t>& px, int w, int h) {
    for (size_t i = 1; i <= dir.size(); ++i)
        if (i == dir.size() || dir[i] == '/') ::mkdir(dir.substr(0, i).c_str(), 0777);
    char name[32];
    std::snprintf(name, sizeof(name), "frame_%04u.ppm", frame);
    const std::string path = dir + "/" + name;
    if (write_ppm(path, px, w, h)) return true;
    std::fprintf(stderr, "写 %s 失败\n", path.c_str());
    return false;
}

}  // namespace fe
