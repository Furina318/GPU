#pragma once
#include "api/gpu_api.h"

#include <cstdio>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace tinygpt::sm {

// A single tile is enough: the host never touches it between BLIT and FLUSH.
// Each label is 1..16 characters, six columns per character, eight rows high.
class TokenDisplay {
    using Word = uint32_t;
    static constexpr Word fb = gpu::cfg::FB_BASE, width = 480, stride = width*4;
    Word height = 256, margin = 0, first_row = 0, line_height = 8;
    std::filesystem::path snapshot;
    std::vector<Word> pixels;
    std::vector<bool> newline;
    bool page = false;
    static constexpr Word ink = 0xff80efcb, paper = 0xff102a31;
    std::vector<std::string> labels;
    bool async = false;
    int index = 0, id = -1;
    Word x = 0, y = 0;

    Word dst() const { return fb + y*stride + x*4; }

public:
    explicit TokenDisplay(const std::filesystem::path& dir, gpu::driver::CpPort& port) {
        auto file = dir/"display.bin";
        if (!std::filesystem::exists(file)) return;
        std::ifstream in(file, std::ios::binary);
        const int mode = in.get();
        if (mode != 1 && mode != 2) throw std::invalid_argument("invalid display mode");
        async = mode == 2;
        for (int i=0; i<1024; ++i) {
            int n = in.get();
            if (n < 0) throw std::invalid_argument("missing label");
            newline.push_back(n & 128);
            n &= 127;
            if (n <= 0 || n > 96 || n%6) throw std::invalid_argument("invalid label width");
            labels.emplace_back(n, '\0');
            if (!in.read(labels.back().data(), n)) throw std::invalid_argument("truncated label");
        }
        // Optional monitor layout. Keep the existing headless benchmark free
        // of the one-time prompt and background upload.
        if (in.peek() < 0) return;
        height = 270;
        margin = 18;
        line_height = 10;
        snapshot = dir/"device"/"screen.argb";
        restart(dir,port);
    }

    void restart(const std::filesystem::path& dir, gpu::driver::CpPort& port) {
        index = 0;
        id = -1;
        x = y = 0;
        page = false;
        if (snapshot.empty()) return;
        // The font and mode are constant for a session. Only the last byte
        // (output origin) and the prompt framebuffer change between requests.
        std::ifstream in(dir/"display.bin",std::ios::binary);
        in.seekg(-1,std::ios::end);
        int top = in.get();
        if (top < 48 || top > 200) throw std::invalid_argument("invalid output origin");
        y = first_row = top;
        x = margin;
        std::ifstream image(dir/"prompt.argb", std::ios::binary);
        std::vector<Word> next(width*height);
        if (!image.read(reinterpret_cast<char*>(next.data()), height*stride) ||
            image.peek() != std::char_traits<char>::eof())
            throw std::invalid_argument("invalid monitor image");
        for (Word i=0; i<next.size(); ++i)
            if (pixels.empty() || pixels[i] != next[i]) port.poke(fb+4*i,next[i]);
        pixels.swap(next);
    }

    void save(gpu::driver::CpPort& port) {
        if (snapshot.empty()) return;
        for (Word i=0; i<pixels.size(); ++i) pixels[i] = port.peek(fb+4*i);
        std::ofstream out(snapshot,std::ios::binary);
        out.exceptions(std::ios::badbit | std::ios::failbit);
        out.write(reinterpret_cast<const char*>(pixels.data()),height*stride);
        out.close();
    }

    void queue(int token) {
        if (!labels.empty()) id = token;
    }

    bool pending() const { return id >= 0; }

    template<class Submit>
    void begin(gpu::driver::CpPort& port, Submit submit, bool with_sm) {
        using namespace gpu::cmd;
        if (!index) {
            submit(two_d(kOp2dSetReg,{gpu::cfg::GFX_REG_FB_WIDTH,width}));
            submit(two_d(kOp2dSetReg,{gpu::cfg::GFX_REG_FB_HEIGHT,height}));
            submit(two_d(kOp2dSetReg,{gpu::cfg::GFX_REG_FB_STRIDE,stride}));
            submit(two_d(kOp2dSetReg,{gpu::cfg::GFX_REG_FB_FORMAT,0}));
        }
        const auto& mask = labels.at(id);
        const Word w = mask.size();
        if (x+w > width-margin) { x = margin; y += line_height; }
        if (y+8 > height) {
            if (!first_row) throw std::length_error("display overflow");
            // Start another output page without erasing the prompt.
            x = margin;
            y = first_row;
            page = true;
            submit(two_d(kOp2dFill,{fb+y*stride,paper,y<<16,((height-y)<<16)|width}));
        }
        const Word tile = fb + height*stride;
        for (Word row=0; row<8; ++row)
            for (Word col=0; col<w; ++col)
                port.poke(tile+4*(row*w+col), (mask[col] & (1<<row)) ? ink : paper);
        submit(two_d(kOp2dBlit,{tile,dst(),w*4,(y<<16)|x,(8u<<16)|w,0,0},
                     SEM_NONE,SEM_NONE,async && with_sm ? kFlagAsync2d : 0));
    }

    // Publish only the dirty rectangle, reconstructed from device pixels.
    void publish(gpu::driver::CpPort& port) {
        const auto& expected = labels.at(id);
        std::string bits;
        for (Word col=0; col<expected.size(); ++col) {
            unsigned mask = 0;
            for (Word row=0; row<8; ++row) {
                Word pixel = port.peek(dst() + row*stride + col*4);
                if (pixel == ink) mask |= 1u<<row;
                else if (pixel != paper) throw std::runtime_error("invalid 2D pixel");
            }
            if (mask != uint8_t(expected[col])) throw std::runtime_error("2D BLIT mismatch");
            constexpr auto hex = "0123456789abcdef";
            bits += hex[mask>>4];
            bits += hex[mask&15];
        }
        if (page) {
            std::printf("Clear y=%u\n",first_row);
            page = false;
        }
        std::printf("Frame %d id=%d x=%u y=%u bits=%s\n",index,id,x,y,bits.c_str());
        std::fflush(stdout);
        if (newline[id]) { x = margin; y += line_height; }
        else x += expected.size();
        ++index;
        id = -1;
    }
};

} // namespace tinygpt::sm
