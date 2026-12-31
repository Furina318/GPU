// Package a trusted local SGK1 image for the single-SM board.
#include <iostream>
#include "api/gpu_api.h"
#include "plan.hpp"

static Word number(const char* s) {
    size_t pos;
    auto n = std::stoull(s,&pos,0);
    if (s[pos] || n > UINT32_MAX) throw std::invalid_argument("invalid u32");
    return Word(n);
}

int main(int argc, char** argv) try {
    if (argc < 7) throw std::invalid_argument(
        "kernel IMAGE PLAN FRAMES WARPS FRAME_WORD_OR_NONE DUMP_LAST [PARAM ...]");
    Word frames = number(argv[3]), warps = number(argv[4]);
    const bool animate = std::string(argv[5]) != "none";
    const Word index = animate ? number(argv[5]) : 0;
    const bool dump = number(argv[6]) != 0;
    std::vector<Word> params;
    for (int i=7;i<argc;++i) params.push_back(number(argv[i]));
    if (frames>4096 || (!frames && dump) || !warps || warps>4 || (animate && index>=params.size()))
        throw std::invalid_argument("invalid frame count, warp count or frame index");
    Plan plan(argv[2]);
    gpu::api::Gpu device(plan);
    device.set_warps(warps);
    if (!device.load_kernel(argv[1],gpu::cmd::IMG_BASE,1))
        throw std::runtime_error(device.error());
    // Zero is the internal streaming mode. Keep a single launch in the ring.
    for (Word i=0;i<(frames ? frames : 1);++i) {
        Word head = device.tail();
        if (!device.launch(params) || device.flush_and_wait())
            throw std::runtime_error(device.error());
        if (!frames) {
            if (device.tail() <= head) throw std::runtime_error("streaming launch wraps ring");
            // PARAMS precedes LAUNCH and has four header words (cmd_builder.h).
            plan.repeat_frame(animate ? head + 4*(4+index) : 0);
            break;
        }
        plan.frame(dump && i+1==frames);
        if (animate) ++params[index];
    }
    plan.close();
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
