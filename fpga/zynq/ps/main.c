// JTAG boot only. The Navigator's ps7_init sets UART0 to 115200 8N1.
// Enter from processor reset with the MMU and data cache disabled.
#include <stdint.h>
#define UART 0xe0000000u
static void send(const char *s);
static void hex(uint32_t x);
#include "run.h"

#define REPORT 0x00500000u
#define SNAPSHOT 0x00600000u
#define PLAN 0x04000000u

__asm__(".section .text.start,\"ax\"\n"
        ".arm\n.global _start\n_start:\n"
        "cpsid if\nldr sp, =0x00400000\nbl infer\n1: b 1b\n.ltorg\n.text\n");

static uint32_t ps_read(uint32_t a) { return *(volatile uint32_t *)a; }
static void ps_write(uint32_t a, uint32_t v) { *(volatile uint32_t *)a = v; }
static void barrier(void) { __asm__ volatile("dsb sy" ::: "memory"); }

static void send(const char *s) {
    while (*s) {
        unsigned timeout = 1000000;
        while (ps_read(UART+0x2c) & 16) if (!--timeout) return;
        ps_write(UART+0x30, *s++);
    }
}

static void hex(uint32_t x) {
    char buf[9];
    for (unsigned i = 8; i; --i, x >>= 4) buf[i-1] = "0123456789abcdef"[x & 15];
    buf[8] = 0;
    send(buf);
}

static void report_token(uint32_t step, uint32_t id, uint32_t sum) {
    ps_write(REPORT+16+8*step,id);
    ps_write(REPORT+20+8*step,sum);
    for (unsigned i = 0; i < 4096; i += 4)
        ps_write(SNAPSHOT+step*4096+i,ps_read(LOGITS+i));
    ps_write(REPORT+4,step+1);
    send("TOKEN "); hex(step); send(" "); hex(id); send(" "); hex(sum); send("\r\n");
}

#ifdef UART_PLAN
#ifdef KERNEL_PLAN
static int frame_command(void) {
    while (ps_read(UART+0x2c) & 2) {}
    return ps_read(UART+0x30) & 255;
}
#endif
static uint32_t receive_word(int *timeout) {
    uint32_t word = 0;
    for (unsigned shift = 0; shift < 32; shift += 8) {
        if (*timeout) return 0;
        unsigned budget = 3000000;
        while (ps_read(UART+0x2c) & 2) {
            if (!--budget) { *timeout = 1; return 0; }
        }
        word |= (ps_read(UART+0x30) & 255) << shift;
    }
    return word;
}

// CRC-32/ISO-HDLC over little-endian bytes, matching Python zlib.crc32.
static uint32_t crc_table[256];

static void init_crc(void) {
    for (unsigned i = 0; i < 256; ++i) {
        uint32_t r = i;
        for (unsigned bit = 0; bit < 8; ++bit)
            r = (r >> 1) ^ ((r & 1) ? 0xedb88320u : 0);
        crc_table[i] = r;
    }
}

static uint32_t plan_sum(uint32_t start, uint32_t end) {
    uint32_t sum = ~0u;
    for (uint32_t i = start; i < end; ++i) {
        uint32_t w = ps_read(PLAN+4+4*i);
        for (unsigned b = 0; b < 4; ++b, w >>= 8)
            sum = (sum >> 8) ^ crc_table[(sum ^ w) & 255];
    }
    return ~sum;
}

static void query(const char *kind, uint32_t start, uint32_t end) {
    barrier();
    send(kind); hex(start); send(" "); hex(plan_sum(start,end)); send("\r\n");
}

// Skip unchanged 256 KiB pages in a resident session. On a mismatch,
// repair and verify each 2 KiB block before checking the full plan.
static int receive_plan(int *resident) {
    while (!(ps_read(UART+0x2c) & 2)) (void)ps_read(UART+0x30);
#ifdef KERNEL_PLAN
    send("KERNEL READY 3\r\n");
#else
    send("TINYGPU READY 2\r\n");
#endif
    while (ps_read(UART+0x2c) & 2) {}
    int timeout = 0;
    uint32_t words = receive_word(&timeout), expected = receive_word(&timeout);
    *resident = words >> 31;
    words &= 0x7fffffffu;
    if (timeout || !words || words > 0x400000 || words % 2) return 0;
    for (uint32_t start = 0; start < words; start += 512) {
        if (*resident && start % 65536 == 0) {
            uint32_t limit = start+65536 < words ? start+65536 : words;
            query("PAGE ",start,limit);
            uint32_t op = receive_word(&timeout);
            if (timeout || op > 1) return 0;
            if (!op) { start = limit-512; continue; }
        }
        uint32_t end = start+512 < words ? start+512 : words;
        for (unsigned retry = 0; ; ++retry) {
            if (retry > 5) return 0;
            query("BLOCK ",start,end);
            timeout = 0;
            uint32_t op = receive_word(&timeout);
            if (timeout) continue;
            if (!op) break;
            if (op != 1) return 0;
            uint32_t written = start;
            while (!timeout && written < end) {
                uint32_t addr = receive_word(&timeout), count = receive_word(&timeout);
                if (timeout) break;
                if (!count || count > (end-written)/2) {
                    // A damaged length cannot delimit a frame. Drain until idle.
                    while (!timeout) (void)receive_word(&timeout);
                    break;
                }
                while (count--) {
                    ps_write(PLAN+4+4*written++, addr);
                    ps_write(PLAN+4+4*written++, receive_word(&timeout));
                    addr += 4;
                }
            }
        }
    }
    barrier();
    if (plan_sum(0,words) != expected) return 0;
    ps_write(PLAN,words);
    return 1;
}
#endif

static int execute(void) {
    send("TINYGPU START\r\n");
    ps_write(REPORT+4,0);
    uint32_t words = ps_read(PLAN);
    int rc = (words && words <= 0x400000) ?
        run_plan((const uint32_t *)(PLAN+4),words) : 9;
    ps_write(REPORT+8,ps_read(CP_BASE));
    ps_write(REPORT+12,ps_read(CP_BASE+4));
    send("RESULT "); hex(rc); send("\r\n");
    barrier();
    ps_write(REPORT,rc);
    barrier();
    return rc;
}

void infer(void) {
#ifdef UART_PLAN
    init_crc();
    for (;;) {
        int resident;
        if (!receive_plan(&resident)) {
            send("UPLOAD ERROR\r\n");
            ps_write(REPORT,10);
            return;
        }
        if (execute() || !resident) return;
        // Human input has no deadline. Wait for a fresh NEXT request.
        while (ps_read(UART+0x2c) & 2) {}
        int timeout = 0;
        if (receive_word(&timeout) != 0x5458454eu || timeout) return;
        if ((ps_read(CP_BASE) & 7) != 1 || ps_read(CP_BASE+4)) return;
        ps_write(CP_BASE+0x40,1);      // reset engines and invalidate image
        barrier();
        ps_write(CP_BASE+0x2c,QUEUE);  // restore both ring pointers
        barrier();
    }
#else
    execute();
#endif
}
