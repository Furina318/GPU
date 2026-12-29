#pragma once

#include "verify/kernel_case.h"

namespace gpu::verify {

// 独立维护 CPU 网格。逐代遍历八个方向，不从 GPU 的上一帧或像素颜色推断状态。
template<class Pixel>
std::string check_life(std::vector<uint8_t>& prev, uint32_t w, uint32_t h,
                       uint32_t frame, Pixel pixel) {
    if (!frame) prev.assign(w * h, 0);
    if (prev.size() != w * h) return "life 校验必须从第 0 帧开始，且尺寸保持不变";
    std::vector<uint8_t> next(w * h);
    std::string error;
    for (uint32_t y = 0; y < h; ++y) {
        for (uint32_t x = 0; x < w; ++x) {
            const uint32_t i = y * w + x;
            if (!frame) {
                uint32_t v = (i ^ (i >> 8)) * 0x9e3779b9u;
                v = (v ^ (v >> 16)) * 0x85ebca6bu;
                next[i] = (v >> 30) == 3;
            } else {
                unsigned count = 0;
                for (int dy = -1; dy <= 1; ++dy)
                    for (int dx = -1; dx <= 1; ++dx)
                        if (dx || dy) count += prev[((y + h + dy) % h) * w + (x + w + dx) % w];
                next[i] = count == 3 || (count == 2 && prev[i]);
            }
            const uint32_t want = next[i] ? (prev[i] ? 0xff61ebcau : 0xffffcd70u)
                                          : (prev[i] ? 0xff334b71u : 0xff0b1326u);
            const uint32_t got = pixel(i);
            if (error.empty() && got != want)
                error = fmt("life 第 %u 帧像素 (%u,%u) 得到 0x%08x，期望 0x%08x",
                            frame, x, y, got, want);
        }
    }
    prev.swap(next);
    return error;
}

}  // namespace gpu::verify
