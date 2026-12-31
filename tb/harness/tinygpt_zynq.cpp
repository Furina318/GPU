// Run the same SM image and command-ring driver as the full RTL backend.
#include "Vtiny_gpu_wrap.h"
#include "ai/sm_forward.hpp"

namespace {
using Word = uint32_t;

// PS physical addresses. Only expose the non-overlapping portions of the
// compressed test RAM. tiny_window performs the GPU-side mapping in RTL.
Word physical(Word a) {
    if (!(a & 3)) {
        if ((a >= 0x01000000 && a < 0x01001000) ||
            (a >= 0x02000000 && a < 0x02008000) ||
            (a >= 0x03000000 && a < 0x030e0000) ||
            (a >= 0x10000000 && a < 0x10f00000)) return a;
        if (a >= 0x80000000 && a < 0x81000000) return 0x18000000 + (a - 0x80000000);
    }
    throw std::out_of_range("invalid test RAM address " + std::to_string(a));
}

class ZynqPort final : public gpu::driver::CpPort {
    Vtiny_gpu_wrap dut;
    void cycle() {
        dut.clk = 1;
        dut.eval();
        dut.clk = 0;
        dut.eval();
        ++cycles;
    }

    template<class Ready> void wait(Ready ready) {
        dut.eval();
        for (int n = 0; !ready(); ++n) {
            if (n == 1024) throw std::runtime_error("AXI-Lite timeout");
            cycle();
        }
    }
public:
    uint64_t cycles = 0;

    ZynqPort() {
        dut.clk = 0;
        dut.h_awvalid = dut.h_wvalid = dut.h_arvalid = 0;
        dut.h_bready = dut.h_rready = dut.ram_we = 0;
        dut.h_wstrb = 15;
        dut.rst = 1;
        dut.eval();
        tick(8);
        dut.rst = 0;
        tick(8);
    }
    ~ZynqPort() override { dut.final(); }
    void tick(Word n) override { while (n--) cycle(); }
    void poke(Word a, Word data) override { write_ram(physical(a),data); }
    void write_ram(Word a, Word data) {
        dut.ram_we = 1;
        dut.ram_addr = a;
        dut.ram_wdata = data;
        cycle();
        dut.ram_we = 0;
    }
    Word peek(Word a) override { return read_ram(physical(a)); }
    Word read_ram(Word a) {
        dut.ram_addr = a;
        dut.eval();
        return dut.ram_rdata;
    }
    void mmio_write(Word off, Word data) override {
        dut.h_awaddr = off;
        dut.h_wdata = data;
        dut.h_awvalid = dut.h_wvalid = 1;
        while (dut.h_awvalid || dut.h_wvalid) {
            wait([&]{ return (dut.h_awvalid && dut.h_awready) ||
                             (dut.h_wvalid && dut.h_wready); });
            bool aw = dut.h_awready, w = dut.h_wready;
            cycle();
            if (aw) dut.h_awvalid = 0;
            if (w) dut.h_wvalid = 0;
        }
        dut.h_bready = 1;
        wait([&]{ return dut.h_bvalid; });
        if (dut.h_bresp) throw std::runtime_error("AXI-Lite write error");
        cycle();
        dut.h_bready = 0;
    }
    Word mmio_read(Word off) override {
        dut.h_araddr = off;
        dut.h_arvalid = 1;
        wait([&]{ return dut.h_arready; });
        cycle();
        dut.h_arvalid = 0;
        dut.h_rready = 1;
        wait([&]{ return dut.h_rvalid; });
        if (dut.h_rresp) throw std::runtime_error("AXI-Lite read error");
        Word value = dut.h_rdata;
        cycle();
        dut.h_rready = 0;
        return value;
    }
};

// Exercise the bare-metal control loop with the same PS-side bus model.
#define KERNEL_PLAN
static int frame_command() {
    std::fflush(stdout);
    return std::getchar();
}
static void send(const char* s) { std::fputs(s,stdout); }
static void hex(Word value) { std::printf("%08x",value); }
#include "../../fpga/zynq/ps/run.h"
ZynqPort* bus;
static Word ps_read(Word a) {
    return a >= CP_BASE ? bus->mmio_read(a-CP_BASE) : bus->read_ram(a);
}
static void ps_write(Word a, Word v) {
    if (a >= CP_BASE) bus->mmio_write(a-CP_BASE,v);
    else bus->write_ram(a,v);
}
static void barrier() {}
static void report_token(Word step, Word id, Word sum) {
    std::printf("TOKEN %08x %08x %08x\n",step,id,sum);
    std::fflush(stdout);
}

int execute_plan(ZynqPort& port, const char* path) {
    std::ifstream file(path,std::ios::binary | std::ios::ate);
    auto bytes = file.tellg();
    if (bytes <= 0 || bytes % 8 || bytes > 16*1024*1024)
        throw std::runtime_error("invalid plan");
    std::vector<Word> plan(bytes/4);
    file.seekg(0);
    if (!file.read(reinterpret_cast<char*>(plan.data()),bytes))
        throw std::runtime_error("truncated plan");
    bus = &port;
    int rc = run_plan(plan.data(),plan.size());
    std::printf("RESULT %08x\n",rc);
    return rc;
}
}

int main(int argc, char** argv) {
    try {
        if (argc != 3)
            throw std::invalid_argument("usage: tinygpt-zynq record|sim DIR or plan FILE");
        Verilated::threadContextp()->threads(1);
        ZynqPort port;
        if (std::string(argv[1]) == "plan") return execute_plan(port,argv[2]);
        if (std::string(argv[1]) != "record" && std::string(argv[1]) != "sim")
            throw std::invalid_argument("unknown mode");
        tinygpt::sm::generate(argv[2], port, port.cycles, 100000000, std::string(argv[1]) == "record");
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
