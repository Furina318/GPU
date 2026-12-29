#pragma once

#include "generated/gpu_config.h"

#include <cstdint>
#include <vector>

namespace gpu::sg {

// gpu_system.sv 的 loc_addr 将 FB 映射到 [1,16) MiB，DDR 从 16 MiB 开始。
// 保留连续三张单字平面。先用 64 位检查，避免越界后覆盖其他地址区。
inline bool fits(uint32_t w, uint32_t h) {
    constexpr uint32_t bytes = 15u << 20;
    return w && h && uint64_t(w) * h <= bytes / 12 &&
           uint64_t(w) * h * 12 <= cfg::DDR_BASE - cfg::FB_BASE;
}

// 帧号从零开始。上一帧同步 LAUNCH 结束后才提交本帧，无需复制状态。
inline std::vector<uint32_t> frame_params(uint32_t w, uint32_t h, uint32_t lanes, uint32_t frame) {
    const uint32_t bytes = w * h * 4;
    const uint32_t a = cfg::FB_BASE + bytes, b = a + bytes;
    return {w, h, lanes, frame, frame & 1 ? b : a, frame & 1 ? a : b};
}

}  // namespace gpu::sg
