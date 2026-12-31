// Compile a fixed prompt and single-SM schedule. No reference data or
// generated IDs are read. Branches in this schedule depend on shape only.
#include "ai/sm_forward.hpp"
#include "plan.hpp"
namespace sm = tinygpt::sm;

int main(int argc, char** argv) try {
    if (argc != 3) throw std::invalid_argument("usage: pack REQUEST_DIR OUTPUT.bin");
    const sm::fs::path dir = argv[1];
    sm::Request req(dir);
    if (req.attention != sm::AttentionMode::Multi || req.ops != sm::OpMode::Multi ||
        req.norm != sm::NormMode::Strict || sm::fs::exists(dir/"sampling.txt") ||
        sm::fs::exists(dir/"pipeline") || !sm::fs::exists(dir/"batch"))
        throw std::invalid_argument("expected a tiny multi/multi batch greedy request");
    const auto model = sm::read_model(dir,req.cfg);
    Plan plan(argv[2]);
    uint64_t ticks = 0;
    std::ofstream trace("/dev/null"), raw, hidden;
    sm::Forward forward(dir,model,plan,100000000,ticks,trace,raw,req,true);
    const bool hdmi = sm::fs::exists(dir/"chat.bin");
    constexpr Word overlay = gpu::cmd::IMG_BASE + 0x3000;
    gpu::driver::ImageHeader image{};
    if (hdmi) {
        if (gpu::driver::load_image(plan,overlay,(dir/"chat.bin").string(),&image)
                != gpu::driver::ImageError::kOk ||
            gpu::driver::upload_file(plan,0x80380000,(dir/"grid.bin").string()) != 4096+4800 ||
            gpu::driver::upload_file(plan,0x80390000,(dir/"labels.bin").string()) != 1024*68)
            throw std::runtime_error("invalid HDMI assets");
        plan.poke(0x80383000,0);
        forward.draw_overlay(overlay,image,false);
    }
    for (int i=0; i<req.steps; ++i) {
        forward.step(req.ids,hidden);
        plan.sample();
        if (hdmi) forward.draw_overlay(overlay,image,true);
        req.ids.assign(1,0); // shape placeholder, never serialized
    }
    if (hdmi) plan.frame(false);
    plan.close();
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
