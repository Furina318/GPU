#pragma once
#include "driver/cp_port.h"
#include <fstream>
#include <stdexcept>

using Word = uint32_t;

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
    void frame(bool dump) { emit(3,dump ? 1 : 0); }
    void repeat_frame(Word parameter_address) { emit(5,parameter_address); }
    void close() { file.close(); }
};
