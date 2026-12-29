// 通用 SG 帧内核。镜像只装载一次，命令环、SDL 和图像导出复用 demo 驱动。
#include "demo.hpp"
#include "kernels/sg_frame.h"
#include "verify/life.h"

int main(int argc, char** argv) {
    demo::Spec spec;
    spec.about = "SG 帧内核";
    spec.image = "build/sg/life.bin";
    spec.warps = gpu::cfg::MAX_WARPS;
    spec.static_words = 3;
    spec.check_canvas = [](int w, int h) -> std::string {
        return gpu::sg::fits(w, h) ? "" : "画布与两块状态缓冲需放入 15 MiB 帧缓冲区";
    };
    spec.params_for = [](const demo::FrameCtx& c) {
        return gpu::sg::frame_params(c.w, c.h, c.warps * gpu::cfg::WARP_SIZE, c.frame);
    };
    std::vector<uint8_t> reference;
    spec.extra_usage = "  --ref life          逐帧与生命游戏 CPU 参考对比\n";
    spec.custom_opt = [&](const std::string& opt, const std::string& value) {
        if (opt != "--ref" || value != "life") return 0;
        spec.verify = [&](const std::vector<uint32_t>& pixels, const std::vector<uint32_t>&,
                          const demo::FrameCtx& c) {
            const auto error = gpu::verify::check_life(reference, c.w, c.h, c.frame,
                                                       [&](uint32_t i) { return pixels[i]; });
            if (!error.empty()) std::fprintf(stderr, "%s\n", error.c_str());
            return error.empty();
        };
        return 1;
    };
    return demo::run(argc, argv, spec);
}
