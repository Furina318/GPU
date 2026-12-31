// Shared by the Cortex-A9 bare-metal host and the Verilator PS bus master.
// Each record contains two 32-bit words. Aligned addresses are PS DDR
// writes, SUBMIT publishes a ring tail and SAMPLE feeds back a new token.
#pragma once
#include <stdint.h>

#define SUBMIT 1u
#define SAMPLE 2u
#define QUEUE 0x01000000u
#define TOKENS 0x18361000u
#define LOGITS 0x18362000u
#define CP_BASE 0x43c00000u

static uint32_t ps_read(uint32_t addr);
static void ps_write(uint32_t addr, uint32_t value);
static void barrier(void);
static void report_token(uint32_t step, uint32_t id, uint32_t checksum);

static int run_plan(const volatile uint32_t *plan, uint32_t words) {
    uint32_t step = 0;
    if (words % 2 || (ps_read(CP_BASE) & 7) != 1 ||
        ps_read(CP_BASE+8) != QUEUE || ps_read(CP_BASE+12) != QUEUE)
        return 1;
    ps_write(CP_BASE+0x44, 100000000u);
    for (uint32_t i = 0; i < words; i += 2) {
        uint32_t a = plan[i], v = plan[i+1];
        if (a == SUBMIT) {
            if (v < QUEUE || v >= QUEUE+4096 || (v & 3)) return 2;
            barrier();
            ps_write(CP_BASE+12, v);
            ps_write(CP_BASE+16, 1);
            uint32_t timeout = 100000000u;
            for (;;) {
                uint32_t status = ps_read(CP_BASE);
                if (status & 4) return 3;
                if ((status & 1) && ps_read(CP_BASE+8) == v) break;
                if (!--timeout) return 4;
            }
            barrier();
        } else if (a == SAMPLE) {
            if (step >= 128 || v != 1024) return 5;
            uint32_t id = 0, best = 0, checksum = 2166136261u;
            for (uint32_t j = 0; j < v; ++j) {
                uint32_t bits = ps_read(LOGITS + 4*j);
                checksum = (checksum ^ bits) * 16777619u;
                if ((bits & 0x7f800000u) == 0x7f800000u) return 6;
                // Order finite IEEE-754 words without requiring an enabled VFP.
                // Keep the first equal maximum, including either signed zero.
                if (!(bits << 1)) bits = 0;
                uint32_t rank = (bits >> 31) ? ~bits : bits ^ 0x80000000u;
                if (rank > best) { best = rank; id = j; }
            }
            ps_write(TOKENS, id);
            report_token(step++, id, checksum);
        } else {
            if ((a & 3) || !((a >= QUEUE && a < QUEUE+4096) ||
                             (a >= 0x02000000 && a < 0x02008000) ||
                             (a >= 0x18000000 && a < 0x18400000))) {
#ifdef __arm__
                send("BAD_ADDRESS "); hex(i); send(" "); hex(a);
                send(" "); hex(plan[i]); send("\r\n");
#endif
                return 7;
            }
            ps_write(a, v);
        }
    }
    return step ? 0 : 8;
}
