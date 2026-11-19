// sw/driver/test_cmd_builder.cpp —— cmd_builder.h 的编码自检(零依赖, 一个可执行文件)
//
//    g++ -std=c++17 -Wall -Wextra -I sw sw/driver/test_cmd_builder.cpp -o build/test_cmd_builder
//    ./build/test_cmd_builder
//
// 抽查的是"位域拼装", 不抽查硬件语义(那边归 tb/tests/cp/test_cp.py)。

#include "driver/cmd_builder.h"

#include <cstdint>
#include <cstdio>
#include <vector>

using namespace gpu::cmd;

#define CHECK(cond) do { if (!(cond)) {                                    \
        std::printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond);        \
        return 1; } } while (0)

int main() {
    // word0 = {length<<16 | flags<<8 | opcode}, word1 = {sig<<16 | wait}
    auto n = nop(3);
    CHECK(n.words.size() == 3 && n.length() == 3 && n.opcode() == kOpNop);
    CHECK(n.flags() == 0 && n.signal_id() == SEM_NONE && n.wait_id() == SEM_NONE);
    CHECK(n.words[0] == ((3u << 16) | 0x00u));

    auto l = load_kernel(0x0200'1000u, 512, 0x3);
    CHECK(l.words.size() == 5 && l.opcode() == kOpLoadKernel && l.length() == 5);
    CHECK(l.words[2] == 0x0200'1000u && l.words[3] == 512 && l.words[4] == 0x3);

    auto j = launch(0x100, 4, 0x2, 0xFFFF, 7);
    CHECK(j.length() == 5 && j.opcode() == kOpLaunch);
    CHECK(j.wait_id() == 7 && j.signal_id() == SEM_NONE && j.flags() == 0);
    CHECK(j.words[2] == 0x100 && j.words[3] == 4 && j.words[4] == 0x2);

    auto w = write_reg(0x0C, 0x1000, kFlagIrqOnDone, 3);
    CHECK(w.flags() == kFlagIrqOnDone && w.signal_id() == 3);
    CHECK(w.words[2] == 0x0C && w.words[3] == 0x1000);

    std::vector<uint32_t> p{1, 2, 3};
    auto pp = params(16, p);
    CHECK(pp.length() == 7 && pp.opcode() == kOpParams);
    CHECK(pp.words[2] == 16 && pp.words[3] == 3 && pp.words[6] == 3);

    uint32_t desc[16] = {0x0000AB00u, 0};
    desc[2] = 7;   // 描述符的有效字段从 word2 起(word0/word1 被通用头覆盖)
    auto g = gemm(desc);
    CHECK(g.words.size() == 16 && g.opcode() == kOpGemm && g.length() == 16);
    CHECK((g.words[0] & 0xFF00u) == 0xAB00u);          // flags 字节沿用调用方
    // word1 是通用头(sig/wait), 不是描述符字段 —— RTL 侧 cmd_w[1] 一律当 sig/wait 解释,
    // 所以 desc[1] 会被这里覆盖; 真正的描述符从 word2 开始。
    CHECK(g.words[1] == ((uint32_t(SEM_NONE) << 16) | SEM_NONE));
    CHECK(g.words[2] == 7);

    auto f = two_d(kOp2dFill, {1, 2, 3, 4});           // FILL 固定 6 字
    CHECK(f.length() == 6 && f.words[2] == 1 && f.words[5] == 4);
    auto u = two_d(0x15, {9, 8});                      // 0x15 长度 = 2 + 参数个数
    CHECK(u.length() == 4 && u.words[2] == 9 && u.words[3] == 8);

    auto t1 = three_d_set_reg(0x00, 64);                // 3D_SET_REG 固定 4 字(GFX.md §10.4.1)
    CHECK(t1.length() == 4 && t1.opcode() == kOp3dSetReg && t1.words[2] == 0 && t1.words[3] == 64);
    auto t2 = three_d_clear(0xff000000);                // 3D_CLEAR 固定 6 字(§10.4.2)
    CHECK(t2.length() == 6 && t2.opcode() == kOp3dClear && t2.words[2] == 0xff000000);
    auto t3 = three_d_draw(0x80000000, 36, 0, 0, true);  // 3D_DRAW 固定 8 字(§10.4.3)
    CHECK(t3.length() == 8 && t3.opcode() == kOp3dDraw && t3.words[2] == 0x80000000 &&
          t3.words[3] == 36 && t3.words[5] == 1);

    auto fl = fence(kFlagSync);
    CHECK(fl.length() == 2 && fl.flags() == kFlagSync);

    std::printf("cmd_builder 编码自检: 全部通过\n");
    return 0;
}
