// Exhaust the predicate masks and in-place operands for ISA §5.11.
#include <initializer_list>
#include "inst.hpp"
#include <cassert>
#include <cstdio>

int main() {
    using namespace simu;
    // Both barriers require every non-opcode field to be zero.
    for (unsigned f3 : {1u, 5u}) {
        DecodedInst d;
        const unsigned word = (f3 << 12) | 0x2b;
        assert(decode(word, d) && d.is_barrier);
        for (int i = 7; i < 32; ++i)
            if (i < 12 || i > 14) assert(!decode(word | (1u << i), d));
    }
    constexpr uint32_t values[] = {0x4b800000, 0x3f800000, 0xcb800000, 0x80000000,
                                   0xbf800000, 0x40000000, 0x00000001, 0x7fc12345};
    for (unsigned op = 0; op < 16; ++op) {
        DecodedInst d;
        // @!p1 op r1, r1, r2
        const uint32_t bits = ((op >> 1) << 29) | (5 << 26) | ((op & 1) << 25) |
                              (2 << 20) | (1 << 15) | (2 << 12) | (1 << 7) | 0x33;
        const bool ok = decode(bits, d);
        assert(ok == (op < 5));
        if (!ok) continue;
        for (unsigned active : {0xffu, 0x7eu}) {
            for (unsigned pred = 0; pred < 256; ++pred) {
                Warp w;
                w.reset(0);
                w.active_mask = active;
                const unsigned mask = active & ~pred;
                uint32_t seed = 0;
                for (int i = 7; i >= 0; --i) {
                    P(w.rf, i, 1) = (pred >> i) & 1;
                    R(w.rf, i, 1) = values[i];
                    const uint32_t arg = op < 2 ? fp_r(6, uint32_t(i - 3), 0) : i == 6 ? ~0u : 3;
                    R(w.rf, i, 2) = arg;
                    if ((mask >> i) & 1) seed = arg;
                }
                for (int i = 0; i < 8; ++i)
                    if ((mask >> i) & 1) seed = fp_r(op ? 4 : 0, seed, values[i]);
                assert(exec_alu(w, d));
                for (int i = 0; i < 8; ++i) {
                    const int src = op == 2 ? 3 : op == 3 ? i + 3 : i ^ 3;
                    uint32_t want = values[i];
                    if ((mask >> i) & 1) {
                        if (op < 2) want = seed;
                        else if (i != 6 && ((mask >> src) & 1)) want = values[src];
                    }
                    assert(R(w.rf, i, 1) == want);
                }
            }
        }
    }
    std::puts("PASS Warp collectives, all predicates and reserved encodings");
}
