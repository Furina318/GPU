// Compile a fixed prompt and single-SM schedule. No reference data or
// generated IDs are read. Branches in this schedule depend on shape only.
#include "ai/sm_forward.hpp"
#include <cstdint>

using Word = uint32_t;
namespace sm = tinygpt::sm;

class Plan final : public gpu::driver::CpPort {
    std::ofstream file;
    Word tail = 0;
    bool decode = false;
    void emit(Word op, Word value) {
        Word pair[] = {op,value};
        file.write(reinterpret_cast<const char*>(pair),sizeof pair);
    }
public:
    explicit Plan(const char* path) {
        file.exceptions(std::ios::badbit | std::ios::failbit);
        file.open(path,std::ios::binary);
    }
    void poke(Word a, Word value) override {
        if (a >= 0x80000000 && a < 0x80400000) a -= 0x68000000;
        if (decode && a == 0x18361000) return; // ARM supplies the previous argmax.
        emit(a,value);
    }
    Word peek(Word a) override {
        if (a < 0x80362000 || a >= 0x80363000) throw std::logic_error("unexpected read");
        return 0; // Forward::step output is discarded when compiling the schedule.
    }
    void mmio_write(Word off, Word v) override {
        using namespace gpu::driver;
        if (off == kRegCmdTail) tail = v;
        else if (off == kRegDoorbell && v == 1 && tail) emit(1,tail);
        else if (off != kRegTimeoutCycles) throw std::logic_error("unexpected MMIO write");
    }
    Word mmio_read(Word off) override {
        if (off != gpu::driver::kRegStatus) throw std::logic_error("unexpected MMIO read");
        return gpu::driver::kStatusIdle; // Each SUBMIT includes the wait at runtime.
    }
    void sample() { emit(2,1024); decode = true; }
    void close() { file.close(); }
};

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
    for (int i=0; i<req.steps; ++i) {
        forward.step(req.ids,hidden);
        plan.sample();
        req.ids.assign(1,0); // shape placeholder, never serialized
    }
    plan.close();
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
