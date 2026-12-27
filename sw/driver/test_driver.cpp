// sw/driver/test_driver.cpp —— L2/L3(ring + mem_loader + kernel_specs + gpu_api)的自检
//
//    g++ -std=c++17 -Wall -Wextra -I sw sw/driver/test_driver.cpp -o build/test_driver
//    ./build/test_driver
//
// 用一个内存里的假 CpPort 跑, 不需要 GPU、不需要 RTL:
// 它检查的是"驱动把命令摆到环里的形状"(回绕 NOP / pad / 错误文案), 以及
// 镜像头校验与参数表求值。硬件语义那边归 tb/tests/cp/test_cp.py 与 sim/run-sim。

#include "driver/cp_port.h"
#include "driver/doorbell.h"
#include "driver/mem_loader.h"
#include "driver/ring.h"
#include "api/gpu_api.h"
#include "kernels/kernel_specs.h"

#include <cstdint>
#include <cstdio>
#include <map>
#include <string>
#include <vector>

using namespace gpu;

#define CHECK(cond) do { if (!(cond)) {                                     \
        std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond);         \
        return 1; } } while (0)

// 内存里的假平台: 地址空间用 map 存, CP 永远"空闲且没报错"
struct FakePort final : driver::CpPort {
    std::map<uint32_t, uint32_t> mem;
    std::map<uint32_t, uint32_t> regs;
    int doorbells = 0;

    void poke(uint32_t a, uint32_t v) override { mem[a] = v; }
    uint32_t peek(uint32_t a) override { auto it = mem.find(a); return it == mem.end() ? 0u : it->second; }
    void mmio_write(uint32_t off, uint32_t v) override
    {
        regs[off] = v;
        if (off == driver::kRegDoorbell) ++doorbells;
    }
    uint32_t mmio_read(uint32_t off) override
    {
        if (off == driver::kRegStatus) return driver::kStatusIdle;
        auto it = regs.find(off);
        return it == regs.end() ? 0u : it->second;
    }
};

// ---------------------------------------------------------------- ring

static int test_ring()
{
    FakePort p;

    // ① pad: 5 字命令(20B)补齐到 64B
    {
        driver::Ring r(0x1000, 256, 64);
        r.set_tail(0x1000);
        CHECK(r.push(cmd::nop(5), [&](uint32_t a, uint32_t v) { p.poke(a, v); }));
        CHECK(r.off() == 64);                            // 20B 命令 + 44B NOP(11 字)
        CHECK(p.peek(0x1000) == ((5u << 16) | 0u));      // 命令在环首
        CHECK(p.peek(0x1014) == ((11u << 16) | 0u));     // 补齐 NOP 在 0x1014
        CHECK(!r.wrapped());
    }

    // ② 回绕: 剩余空间不够时先写一条占满的 NOP, 再绕回基址
    {
        driver::Ring r(0x2000, 64, 0);                   // 不 pad, 便于制造"半截空间"
        r.set_tail(0x2000);
        CHECK(r.push(cmd::nop(10), [&](uint32_t a, uint32_t v) { p.poke(a, v); }));   // 40B
        CHECK(r.off() == 40);
        CHECK(r.push(cmd::nop(10), [&](uint32_t a, uint32_t v) { p.poke(a, v); }));
        // 40+40 > 64 ⇒ 先填 24B(6 字)NOP, 再在基址写命令
        CHECK(r.wrapped());
        CHECK(r.wrapped_at() == 0x2028 && r.wrapped_words() == 6);
        CHECK(p.peek(0x2028) == ((6u << 16) | 0u));
        CHECK(p.peek(0x202c) == 0xFFFF'FFFFu);           // sig/wait = 无
        CHECK(p.peek(0x2000) == ((10u << 16) | 0u));     // 新命令落在基址
        CHECK(r.off() == 40);
    }

    // ③ 连 2 字 NOP 都放不下 ⇒ 报错文案与 cp.cpp 逐字一致
    {
        driver::Ring r(0x3000, 104, 0);
        r.set_tail(0x3000 + 100);
        CHECK(!r.push(cmd::nop(5), [&](uint32_t a, uint32_t v) { p.poke(a, v); }));
        CHECK(r.error() == "队列尾部剩 4 字节, 放不下 NOP 填充(建议 queue_size 是 8 的倍数)");
    }
    return 0;
}

// ---------------------------------------------------------------- 镜像

// 造一个合法镜像: 32B 头 + code, CRC 只覆盖 code(与 sw/assembly.py 一致)
static std::vector<uint8_t> make_image(uint32_t flags = 0x2, uint32_t code_words = 4)
{
    std::vector<uint8_t> code;
    for (uint32_t i = 0; i < code_words; ++i) {
        const uint32_t w = 0x1000'0000u + i;
        for (int b = 0; b < 4; ++b) code.push_back(uint8_t(w >> (8 * b)));
    }
    std::vector<uint8_t> img;
    const uint32_t hdr[8] = { cmd::IMG_MAGIC, cmd::IMG_HDR_BYTES,
                              cmd::IMG_HDR_BYTES + uint32_t(code.size()), flags,
                              driver::crc32_bytes(code.data(), code.size()),
                              uint32_t(code.size()), 0, 0 };
    for (uint32_t w : hdr)
        for (int b = 0; b < 4; ++b) img.push_back(uint8_t(w >> (8 * b)));
    img.insert(img.end(), code.begin(), code.end());
    return img;
}

static int test_image()
{
    const std::vector<uint8_t> good = make_image();
    driver::ImageHeader h = driver::parse_header(good);
    CHECK(h.magic == cmd::IMG_MAGIC && h.entry_off == 32 && h.size_bytes == good.size());
    CHECK(driver::check_image(good, h) == driver::ImageError::kOk);

    std::vector<uint8_t> bad = good;                    // 改一个指令字 ⇒ CRC 不符
    bad[40] ^= 0xFF;
    const driver::ImageHeader h2 = driver::parse_header(bad);
    CHECK(driver::check_image(bad, h2) == driver::ImageError::kCrc);

    std::vector<uint8_t> junk(64, 0x5A);                // 魔数不对
    CHECK(driver::check_image(junk, driver::parse_header(junk)) == driver::ImageError::kMagic);

    std::vector<uint8_t> truncated = good;              // 头都不够
    truncated.resize(16);
    CHECK(driver::check_image(truncated, driver::parse_header(truncated)) == driver::ImageError::kTooSmall);

    // 真实镜像(若已编过内核镜像): CRC 必须与 CP 的判据一致
    std::vector<uint8_t> real;
    if (driver::read_file("sim/simulator/build/clear.bin", &real)) {
        const driver::ImageHeader rh = driver::parse_header(real);
        CHECK(driver::check_image(real, rh) == driver::ImageError::kOk);
        CHECK(rh.entry_off == 32);
        FakePort port;
        api::Gpu gpu(port);
        CHECK(gpu.enqueue_kernel("sim/simulator/build/clear.bin"));
        CHECK(gpu.image().entry_off == rh.entry_off);
        CHECK(gpu.launch({32, 0, 32}));
        CHECK(port.doorbells == 0);
        CHECK(gpu.flush_and_wait() == 0 && port.doorbells == 1);
        CHECK(gpu.load_kernel("sim/simulator/build/clear.bin"));
        CHECK(port.doorbells == 2);
    }
    return 0;
}

// ---------------------------------------------------------------- 参数表

static int test_specs()
{
    const kernels::Spec* clear = kernels::find("clear");
    CHECK(clear && clear->warps == 4);
    CHECK(kernels::eval_index(*clear, 0, 640, 480, 4) == 640u * 480u);   // N
    CHECK(kernels::eval_index(*clear, 1, 640, 480, 4) == 0xFF00FF00u);   // color
    CHECK(kernels::eval_index(*clear, 2, 640, 480, 4) == 4u * 8u);       // stride = warps*8

    const kernels::Spec* anim = kernels::find("anim");
    CHECK(anim);
    CHECK(kernels::eval_index(*anim, 4, 32, 32, 4) == 31u);              // W_mask = fb_w-1
    CHECK(kernels::eval_index(*anim, 5, 32, 32, 4) == 5u);               // H_shift = log2(32)

    const kernels::Spec* mm = kernels::find("matmul");
    CHECK(mm && kernels::eval_index(*mm, 0, 640, 480, 4) == 0x1000'0000u);

    CHECK(kernels::find("no_such_kernel") == nullptr);
    for (const kernels::Spec& s : kernels::kSpecs) {                     // 偏移都是 4B 对齐且递增
        for (size_t i = 1; i < s.n; ++i) {
            CHECK(s.params[i].off % 4 == 0);
            CHECK(s.params[i].off > s.params[i - 1].off);
        }
        CHECK(s.params[0].off == 0);
    }
    return 0;
}

// ---------------------------------------------------------------- L3 门面

static int test_api()
{
    FakePort p;
    api::Gpu gpu(p);
    gpu.set_warps(4);
    CHECK(!gpu.enqueue_kernel("") && !gpu.error().empty());

    CHECK(gpu.push(cmd::nop(4)));                        // 只排队
    CHECK(gpu.error().empty());
    CHECK(gpu.flush_and_wait(1000) == 0);                // 敲门(假平台恒 IDLE)
    CHECK(p.doorbells == 1);
    CHECK(p.regs[driver::kRegCmdTail] == gpu.tail());    // CMD_TAIL = 环内绝对地址

    // 一次"PARAMS + LAUNCH": 参数表来自 sw/kernels, 环里应当多出两条命令
    const kernels::Spec* clear = kernels::find("clear");
    CHECK(clear);
    kernels::Env env{640, 480, 4};
    std::map<uint32_t, uint32_t> kv;
    kernels::fill(*clear, env, kv);
    std::vector<uint32_t> pwords(kv.rbegin()->first / 4 + 1, 0);
    for (const auto& e : kv) pwords[e.first / 4] = e.second;

    const uint32_t before = gpu.tail();
    CHECK(gpu.launch(pwords, cmd::SEM_NONE, cmd::SEM_NONE, 4, 0x0));
    CHECK(gpu.tail() != before);
    CHECK(gpu.flush_and_wait(1000) == 0);
    CHECK(p.doorbells == 2);

    // A seven-word update and an asynchronous LAUNCH share a line.
    constexpr uint32_t base = 0x4000;
    gpu.configure_queue(base, 256);
    CHECK(gpu.launch({1,2,3,4,5,6,7},cmd::SEM_NONE,cmd::SEM_NONE,4,0,12,cmd::kFlagAsyncLaunch));
    CHECK(gpu.tail() == base+64 && p.peek(base+8) == 12);
    CHECK(p.peek(base+44) == ((5u<<16) | (cmd::kFlagAsyncLaunch<<8) | cmd::kOpLaunch));
    // A six-word update would leave four unused bytes. Use two lines.
    CHECK(gpu.launch({1,2,3,4,5,6}));
    CHECK(gpu.tail() == base+192);
    auto saved = p.mem;
    CHECK(!gpu.push(cmd::nop(2)) && p.mem == saved); // full would alias empty
    CHECK(!gpu.launch({1,2,3,4,5,6}) && gpu.tail() == base+192 && p.mem == saved);
    CHECK(gpu.flush_and_wait() == 0);
    // 15 words need an extra line for the NOP. Wrap also consumes 64 B.
    CHECK(gpu.fits(cmd::nop(15)) && !gpu.fits(cmd::nop(15),64));
    CHECK(gpu.push(cmd::nop(15)) && gpu.tail() == base+128);
    CHECK(!gpu.push(cmd::nop(2)));
    CHECK(gpu.flush_and_wait() == 0 && gpu.push(cmd::nop(2)));
    gpu.rewind();
    CHECK(gpu.tail() == base && gpu.push(cmd::nop(32)));
    return 0;
}

int main()
{
    if (test_ring())   return 1;
    if (test_image())  return 1;
    if (test_specs())  return 1;
    if (test_api())    return 1;
    std::printf("driver 自检(ring/mem_loader/kernel_specs/gpu_api): 全部通过\n");
    return 0;
}
