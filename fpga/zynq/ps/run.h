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

#ifdef KERNEL_PLAN
static int frame_command(void);
// Read the completed frame through the ARM, independently of HDMI. Optional
// run-length records provide a lossless UART dump even on a headless board.
static void span(uint32_t count, uint32_t value) {
    send("SPAN "); hex(count); send(" "); hex(value); send("\r\n");
}

static void report_frame(uint32_t step, uint32_t dump) {
    uint32_t sum = 2166136261u, first = ps_read(0x10000000u), last = first;
    uint32_t different = 0, count = 0;
    for (uint32_t i=0; i<320*240; ++i) {
        uint32_t value = ps_read(0x10000000u + i*4);
        sum = (sum ^ value) * 16777619u;
        different += value != first;
        if (dump && count && value != last) {
            span(count,last);
            count = 0;
        }
        ++count;
        last = value;
    }
    if (dump) span(count,last);
    send("FRAME "); hex(step); send(" "); hex(first); send(" ");
    hex(different); send(" "); hex(sum); send("\r\n");
}
#endif

static int submit(uint32_t v) {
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
    return 0;
}

static int run_plan(const volatile uint32_t *plan, uint32_t words) {
#ifdef KERNEL_PLAN
    uint32_t head = QUEUE, tail = QUEUE;
#endif
    uint32_t step = 0;
    if (words % 2 || (ps_read(CP_BASE) & 7) != 1 ||
        ps_read(CP_BASE+8) != QUEUE || ps_read(CP_BASE+12) != QUEUE)
        return 1;
    ps_write(CP_BASE+0x44, 100000000u);
    for (uint32_t i = 0; i < words; i += 2) {
        uint32_t a = plan[i], v = plan[i+1];
        if (a == SUBMIT) {
#ifdef KERNEL_PLAN
            head = tail;
            tail = v;
#endif
            int rc = submit(v);
            if (rc) return rc;
#ifdef KERNEL_PLAN
        } else if (a == 5) {
            // Replay only the last PARAMS + LAUNCH. Writing HEAD while idle
            // invalidates the CP command cache without unloading the kernel.
            if (i+2 != words || !i || plan[i-2] != SUBMIT || tail <= head ||
                (v && ((v & 3) || v < head+16 || v >= tail ||
                       (ps_read(head) & 255) != 9 || (v-head-16)/4 >= ps_read(head+12))))
                return 12;
            int dump = 0;
            for (;;) {
                if (ps_read(CP_BASE+4)) return 11;
                report_frame(step++,dump);
                if (dump) return 0;
                int cmd = frame_command();
                if (cmd == 'S') return 0;
                if (cmd != 'C' && cmd != 'D') return 13;
                dump = cmd == 'D';
                if (v) ps_write(v,ps_read(v)+1);
                ps_write(CP_BASE+8,head);
                int rc = submit(tail);
                if (rc) return rc;
            }
        } else if (a == 3) {
            if (v > 1 || step >= 4096 || ps_read(CP_BASE+4)) return 11;
            report_frame(step++,v);
#endif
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
