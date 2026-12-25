// Standalone, cycle-stepped RTL sweep. One AR followed by one 32-bit A or
// 64-bit B beat per clock, and independent AW, W, B cycles. No CP/SM.
#include "Vgemm_engine.h"
#include "Vgemm_engine___024root.h"
#include "verilated.h"

#include <cstdint>
#include <cstdio>
#include <random>
#include <stdexcept>
#include <vector>

static void require(bool ok, const char* reason) {
    if (!ok) throw std::runtime_error(reason);
}

struct Shape {
    const char* name;
    unsigned k, n;
};

static void run(Vgemm_engine& dut, Shape shape, unsigned m, std::mt19937& rng) {
    const unsigned k = shape.k, n = shape.n;
    const uint32_t b = m*k, c = b + n*k;
    std::vector<int8_t> data(c);
    for (auto& value : data) value = int(rng() % 256) - 128;
    std::vector<int32_t> expected(m*n);
    std::vector<bool> written(m*n);
    for (unsigned i = 0; i < m; ++i)
        for (unsigned j = 0; j < n; ++j)
            for (unsigned p = 0; p < k; ++p)
                expected[i*n+j] += int(data[i*k+p]) * int(data[b+j*k+p]);

    auto tick = [&]() {
        dut.clk = 0;
        dut.eval();
        dut.clk = 1;
        dut.eval();
    };
    dut.cmd_valid = dut.cmd_wvalid = dut.cmd_wlast = dut.err_clr = 0;
    dut.m_rvalid = dut.m_rlast = dut.m_bvalid = 0;
    dut.m_rresp = dut.m_bresp = 0;
    dut.m_arready = dut.m_awready = 1;
    dut.m_wready = 0;
    dut.rst = 1;
    tick();
    dut.rst = 0;
    dut.cmd_valid = 1;
    tick();
    dut.cmd_valid = 0;
    const uint32_t payload[14] = {0, b, c, n<<16 | m, k, 0, 0, 0x200};
    unsigned clocks = 0, mac_cycles = 0;
    for (unsigned i = 0; i < 14; ++i) {
        require(dut.cmd_ready && dut.status == 1, "descriptor stalled");
        dut.cmd_wvalid = 1;
        dut.cmd_wlast = i == 13;
        dut.cmd_wdata = payload[i];
        tick();
        ++clocks;
    }
    dut.cmd_wvalid = dut.cmd_wlast = 0;

    unsigned rd = 0, beats = 0, reads = 0, writes = 0, bursts = 0;
    unsigned dest = 0, width = 4;
    bool pending_w = false, pending_b = false;
    while (dut.status == 1) {
        require(++clocks < 5000000, "engine timeout");
        dut.m_arready = !beats;
        dut.m_rvalid = beats != 0;
        dut.m_rlast = beats == 1;
        if (beats) {
            require(rd+width <= data.size(), "read outside A and B");
            uint64_t word = 0;
            for (unsigned j = 0; j < width; ++j) word |= uint64_t(uint8_t(data[rd+j])) << (8*j);
            dut.m_rdata = word;
        }
        dut.m_awready = !pending_w && !pending_b;
        dut.m_wready = pending_w;
        dut.m_bvalid = pending_b;
        dut.clk = 0;
        dut.eval();
        mac_cycles += dut.rootp->gemm_engine__DOT__mac_valid;
        if (dut.m_arvalid && dut.m_arready) {
            rd = dut.m_araddr;
            beats = 1 + dut.m_arlen;
            width = dut.m_arwide ? 8 : 4;
            require(width == 4 || (m == 1 && rd >= b && rd < c), "wide request outside GEMV weights");
            require(rd % width == 0 && beats <= 128 && rd % 4096 + beats*width <= 4096, "bad burst");
            ++bursts;
        } else if (dut.m_rvalid && dut.m_rready) {
            rd += width;
            reads += width;
            --beats;
        }
        if (dut.m_awvalid && dut.m_awready) {
            require(dut.m_awaddr >= c && dut.m_awaddr % 4 == 0, "bad C address");
            dest = (dut.m_awaddr-c)/4;
            pending_w = true;
        } else if (dut.m_wvalid && dut.m_wready) {
            require(dest < expected.size() && !written[dest], "stray C write");
            require(dut.m_wdata == uint32_t(expected[dest]), "INT32 mismatch");
            written[dest] = true;
            writes += 4;
            pending_w = false;
            pending_b = true;
        } else if (dut.m_bvalid && dut.m_bready) pending_b = false;
        dut.clk = 1;
        dut.eval();
    }
    require(dut.status == 2 && !dut.error && !beats && !pending_w && !pending_b, "bad DONE");
    require(writes == 4*m*n && reads == m*k + (m+7)/8*n*k, "unexpected traffic");
    const unsigned expected_cycles = ((m+7)/8)*(n/8)*k / (VECTOR_MODE && m==1 ? 8 : 1);
    require(mac_cycles == expected_cycles, "unexpected on-chip issue cycles");
    std::printf("%s,%u,%u,%u,%u,%u,%u,%u,%u,%.4f,%u\n", shape.name, m, k, n, clocks,
                bursts, reads, writes, m*k*n, 100.*m*k*n/(64.*clocks), mac_cycles);
}

int main(int argc, char** argv) try {
    Verilated::commandArgs(argc, argv);
    Vgemm_engine dut;
    std::mt19937 rng(42);
    const Shape shapes[] = {{"qkv",128,384}, {"out",128,128}, {"up",128,512},
                            {"down",512,128}, {"head",128,1024}};
    std::puts("name,M,K,N,busy,bursts,read_B,write_B,macs,busy_pct_used,mac_cycles");
    for (const auto& shape : shapes)
        for (unsigned m : {1, 2, 4, 7, 8, 9, 16, 32, 64}) run(dut, shape, m, rng);
    dut.final();
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "GEMM sweep failed: %s\n", e.what());
    return 1;
}
