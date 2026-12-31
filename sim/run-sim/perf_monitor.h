// Host-side, read-only counters for run_sim. No eval(), tracing or MMIO here.
#pragma once

#include "Vgpu_system.h"
#include "Vgpu_system___024root.h"
#include "frontend/image_path.h"

#include <cctype>
#include <cstdint>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <sstream>
#include <string>

namespace perf {

inline double pct(uint64_t n, uint64_t d) { return d ? 100.0 * n / d : 0.0; }

struct Axi {
    uint64_t ar = 0, aw = 0, r = 0, w = 0, wr_bytes = 0, ar_wait = 0, aw_wait = 0;

    // One bit per master in the packed A-port handshake vectors. B readers have separate probes.
    void sample(unsigned bit, unsigned arvalid, unsigned arready, unsigned awvalid,
                unsigned awready, unsigned rvalid, unsigned rready, unsigned wvalid,
                unsigned wready, unsigned strobe)
    {
        if (arvalid & bit) (arready & bit ? ar : ar_wait)++;
        if (awvalid & bit) (awready & bit ? aw : aw_wait)++;
        if (rvalid & rready & bit) ++r;
        if (wvalid & wready & bit) {
            ++w;
            wr_bytes += __builtin_popcount(strobe);
        }
    }

    void print(std::ostream& out, const char* name, unsigned width, uint64_t cycles) const
    {
        out << std::left << std::setw(7) << name << std::right
            << std::setw(9) << ar << std::setw(9) << aw
            << std::setw(11) << r * width << std::setw(11) << wr_bytes
            << std::setw(10) << ar_wait << std::setw(10) << aw_wait
            << std::setw(9) << pct(r, cycles) << std::setw(9) << pct(w, cycles)
            << std::setw(10) << pct(wr_bytes, w * width) << '\n';
    }
};

struct Sm {
    uint64_t active = 0, warps = 0, barrier = 0, lsu = 0, fp = 0, fp_wait = 0, fetch = 0;

    void sample(unsigned run, unsigned bar, bool mem_busy, unsigned req,
                unsigned ready, unsigned imem_share)
    {
        active += run != 0;
        warps += __builtin_popcount(run);
        barrier += __builtin_popcount(run & bar);
        lsu += mem_busy;
        fp += __builtin_popcount(req & ready);
        fp_wait += __builtin_popcount(req & ~ready);
        fetch += __builtin_popcount(imem_share);
    }

    void print(std::ostream& out, unsigned i, uint64_t cycles) const
    {
        out << "SM" << i << std::setw(10) << active << std::setw(9) << pct(active, cycles)
            << std::setw(11) << warps << std::setw(10) << barrier << std::setw(10) << lsu
            << std::setw(10) << fp << std::setw(9) << pct(fp, active)
            << std::setw(11) << fp_wait << std::setw(11) << fetch << '\n';
    }
};

// Existing top-level counters serve as an independent cross-check, modulo 2^32.
struct Snapshot {
    uint32_t ar, aw, rd, wr, b_ar, b_aw, b_rd, b_wr, hits, misses, conflicts;
    explicit Snapshot(const Vgpu_system& t)
        : ar(t.ctr_ar), aw(t.ctr_aw), rd(t.ctr_a_rd_bytes), wr(t.ctr_a_wr_bytes),
          b_ar(t.ctr_b_ar), b_aw(t.ctr_b_aw), b_rd(t.ctr_b_rd_bytes), b_wr(t.ctr_b_wr_bytes),
          hits(t.ctr_cc_hit), misses(t.ctr_cc_miss), conflicts(t.ctr_shared_extra) {}
};

class Monitor {
    std::string path, mode, name;
    bool quiet;
    uint64_t cycles = 0, sm_busy = 0, gfx_busy = 0, overlap = 0;
    uint64_t launches = 0, completions = 0, startup = 0, drain = 0, idle = 0, sm_gemm = 0;
    unsigned selected = 0;
    bool ran = false;
    Sm sm[2];
    Axi a[4], b, weights;
    Snapshot start;

    bool matches(const Snapshot& end) const
    {
        return end.ar - start.ar == uint32_t(a[0].ar + a[1].ar + a[2].ar + a[3].ar)
            && end.aw - start.aw == uint32_t(a[0].aw + a[1].aw + a[2].aw + a[3].aw)
            && end.rd - start.rd == uint32_t(4 * (a[0].r + a[1].r + a[2].r + a[3].r))
            && end.wr - start.wr == uint32_t(a[0].wr_bytes + a[1].wr_bytes + a[2].wr_bytes + a[3].wr_bytes)
            && end.b_ar - start.b_ar == uint32_t(b.ar + weights.ar)
            && end.b_aw - start.b_aw == uint32_t(b.aw)
            && end.b_rd - start.b_rd == uint32_t(8 * (b.r + weights.r))
            && end.b_wr - start.b_wr == uint32_t(b.wr_bytes);
    }

public:
    uint64_t frames = 0, doorbells = 0, polls = 0;
    uint64_t gemm_busy = 0, mac_cycles = 0, macs = 0;
    // The TinyGPT command trace reports aggregate reads in 32-bit words.
    Axi gemm_bus() const {
        Axi total = a[3];
        total.ar += weights.ar;
        total.r += 2 * weights.r;
        total.ar_wait += weights.ar_wait;
        return total;
    }

    Monitor(const Vgpu_system& t, std::string file, std::string kind, std::string workload,
            bool silent)
        : path(file), mode(kind), name(workload), quiet(silent), start(t)
    {
        if (path.empty()) {
            std::string stem = name;
            for (char& c : stem)
                if (!std::isalnum(static_cast<unsigned char>(c)) && c != '-' && c != '_') c = '_';
            path = (std::filesystem::path(fe::exe_dir()) / "perf" / (mode + "-" + stem + ".log")).string();
        }
    }

    // Called once per tick after low-phase eval, before the rising edge consumes valid/ready.
    void sample(const Vgpu_system& t)
    {
        const auto& r = *t.rootp;
        ++cycles;
        if (r.gpu_system__DOT__fabric_rst) return;
        const bool any_sm = r.gpu_system__DOT__u_core0__DOT__warp_run ||
                            r.gpu_system__DOT__u_core1__DOT__warp_run;
        const bool gfx = r.gpu_system__DOT__cp_twod_status & 1;
        const bool gemm = r.gpu_system__DOT__gemm_status & 1;
        gemm_busy += gemm;
        sm_gemm += any_sm && gemm;
        idle += !any_sm && !gemm && !gfx;
        // LAUNCH is a single pulse even when both SMs are selected. Done
        // remains high until the next launch, so ignore it on that pulse.
        if (r.gpu_system__DOT__cp_launch_valid) {
            selected = r.gpu_system__DOT__cp_launch_valid;
            ++launches;
            ran = false;
        } else if (selected && (r.gpu_system__DOT__cp_sm_done & selected) == selected) {
            selected = 0;
            ++completions;
        }
        if (selected) {
            ran |= any_sm;
            startup += !ran;
            drain += ran && !any_sm;
        }
        if (r.gpu_system__DOT__g_gemm__DOT__u_gemm__DOT__mac_valid) {
            ++mac_cycles;
            macs += r.gpu_system__DOT__g_gemm__DOT__u_gemm__DOT__tm * r.gpu_system__DOT__g_gemm__DOT__u_gemm__DOT__tn
                    * (r.gpu_system__DOT__g_gemm__DOT__u_gemm__DOT__gemv ? 8 : 1);
        }
        sm_busy += any_sm;
        gfx_busy += gfx;
        overlap += any_sm && gfx;

        sm[0].sample(r.gpu_system__DOT__u_core0__DOT__warp_run,
                     r.gpu_system__DOT__u_core0__DOT__warp_bar, r.gpu_system__DOT__sm_core_busy & 1,
                     r.gpu_system__DOT__u_core0__DOT__f_req, r.gpu_system__DOT__u_core0__DOT__f_ready,
                     r.gpu_system__DOT__u_core0__DOT__imem_share);
        sm[1].sample(r.gpu_system__DOT__u_core1__DOT__warp_run,
                     r.gpu_system__DOT__u_core1__DOT__warp_bar, r.gpu_system__DOT__sm_core_busy & 2,
                     r.gpu_system__DOT__u_core1__DOT__f_req, r.gpu_system__DOT__u_core1__DOT__f_ready,
                     r.gpu_system__DOT__u_core1__DOT__imem_share);
        for (unsigned i = 0; i < 4; ++i)
            a[i].sample(1u << i, r.gpu_system__DOT__a_arvalid, r.gpu_system__DOT__a_arready,
                        r.gpu_system__DOT__a_awvalid, r.gpu_system__DOT__a_awready,
                        r.gpu_system__DOT__a_rvalid, r.gpu_system__DOT__a_rready,
                        r.gpu_system__DOT__a_wvalid, r.gpu_system__DOT__a_wready,
                        (r.gpu_system__DOT__a_wstrb >> (4 * i)) & 15);
        weights.sample(1, r.gpu_system__DOT__v_arvalid, r.gpu_system__DOT__v_arready, 0, 0,
                       r.gpu_system__DOT__v_rvalid, r.gpu_system__DOT__v_rready, 0, 0, 0);
        b.sample(1, r.gpu_system__DOT__d_arvalid, r.gpu_system__DOT__d_arready,
                 r.gpu_system__DOT__d_awvalid, r.gpu_system__DOT__d_awready,
                 r.gpu_system__DOT__d_rvalid, r.gpu_system__DOT__d_rready,
                 r.gpu_system__DOT__d_wvalid, r.gpu_system__DOT__d_wready, r.gpu_system__DOT__d_wstrb);
    }

    void finish(const Vgpu_system& t, uint64_t total, int rc, int argc, char** argv) const
    {
        const Snapshot end(t);
        const bool ok = matches(end);
        std::ostringstream out;
        out << std::fixed << std::setprecision(2)
            << "=== RTL PERF | " << mode << " | " << name << " | unix=" << std::time(nullptr)
            << " | exit=" << rc << " ===\ncommand:";
        for (int i = 0; i < argc; ++i) out << ' ' << std::quoted(argv[i]);
        out << "\ncycles: total=" << total << " setup=" << total - cycles << " work=" << cycles;
        if (mode == "kernel" || mode == "scene") {
            out << " frames=" << frames;
            if (frames && !rc) out << " cycles/frame=" << double(cycles) / frames;
        }
        out << "\nsetup: A_read_B=" << start.rd << " A_write_B=" << start.wr
            << " B_read_B=" << start.b_rd << " B_write_B=" << start.b_wr;
        out << "\nwork: sm_any=" << sm_busy << " gfx2d=" << gfx_busy << " overlap=" << overlap
            << " neither=" << cycles - (sm_busy + gfx_busy - overlap)
            << " shared_extra=" << end.conflicts - start.conflicts
            << " cmd_hit=" << end.hits - start.hits << " cmd_miss=" << end.misses - start.misses;
        out << "\nschedule: launches=" << launches << " completions=" << completions
            << " startup=" << startup << " drain=" << drain << " engines_idle=" << idle
            << " sm_gemm=" << sm_gemm << " doorbells=" << doorbells << " polls=" << polls;
        if (gemm_busy)
            out << "\ngemm: busy=" << gemm_busy << " mac_cycles=" << mac_cycles
                << " macs=" << macs << " lane_pct=" << pct(macs, 64*mac_cycles)
                << " busy_pct_used=" << pct(macs, 64*gemm_busy);
        out << "\n\nSM     active  active%    warp_cy    bar_cy    lsu_cy  fp_issue      fp%    fp_wait   fetch_gr\n";
        for (unsigned i = 0; i < 2; ++i) sm[i].print(out, i, cycles);
        out << "\nAXI           AR       AW     read_B    write_B   AR_wait   AW_wait       R%       W%   strobe%\n";
        a[0].print(out, "A/CP", 4, cycles);
        a[1].print(out, "A/SM0", 4, cycles);
        a[2].print(out, "A/SM1", 4, cycles);
        a[3].print(out, "A/GEMM", 4, cycles);
        weights.print(out, "B/weights", 8, cycles);
        b.print(out, "B/2D", 8, cycles);
        out << "AXI vs RTL: " << (ok ? "OK" : "MISMATCH") << "\n\n";
        if (!ok) std::fprintf(stderr, "警告: 软件 AXI 计数与 RTL 不一致\n");

        std::error_code ec;
        const auto dir = std::filesystem::path(path).parent_path();
        if (!dir.empty()) std::filesystem::create_directories(dir, ec);
        std::ofstream log(path, std::ios::app);
        log << out.str();
        log.close();
        if (!log) std::fprintf(stderr, "警告: 无法写入性能日志 %s\n", path.c_str());
        else if (!quiet) std::fprintf(stderr, "性能日志: %s\n", path.c_str());
    }
};

}  // namespace perf
