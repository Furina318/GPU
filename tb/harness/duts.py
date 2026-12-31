"""Registry of RTL modules that have a cocotb testbench.

Add a :class:`Dut` entry per DUT (or per DUT *group*, when several modules must
be elaborated together).  ``tb/run.py --list`` prints this table.


"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

from .env import RTL_DIR

FPU_DIR = RTL_DIR / "fpu"
CORE_DIR = RTL_DIR / "core"
MEM_DIR = RTL_DIR / "mem"
CP_DIR = RTL_DIR / "cp"
CACHE_DIR = RTL_DIR / "cache"
GFX2D_DIR = RTL_DIR / "gfx2d"
SIM_RTL_DIR = Path(__file__).resolve().parents[2] / "sim" / "run-sim" / "rtl"
#: 仿真专用胶水(不属于设计本体):tb/harness/rtl/fetch_imem_wrap.sv
TB_RTL_DIR = Path(__file__).resolve().parent / "rtl"
#: ``defines.vh`` 的所在目录 —— 每个 core/mem 模块都要 ``-I`` 它
RTL_INCLUDES = (RTL_DIR, CORE_DIR, MEM_DIR, CP_DIR, FPU_DIR, CACHE_DIR, GFX2D_DIR, TB_RTL_DIR)


@dataclass(frozen=True)
class Dut:
    """Everything the runner needs to elaborate one DUT and run its tests."""

    name: str
    toplevel: str
    sources: tuple[Path, ...]
    test_module: str
    #: 默认 `make test` 是否运行它; 叶子模块的细节用例归到 `make test-all`.
    essential: bool = True
    include_dirs: tuple[Path, ...] = ()
    parameters: dict[str, object] = field(default_factory=dict)
    #: Extra args for a specific simulator, keyed by simulator name.
    build_args: dict[str, list[str]] = field(default_factory=dict)

    def extra_args(self, sim: str) -> list[str]:
        return list(self.build_args.get(sim, ()))


FPU_ALL_SOURCES = (
    FPU_DIR / "fpu_pkg.sv",
    FPU_DIR / "fpu.v",
    FPU_DIR / "fma_unit.v",
    FPU_DIR / "fdiv.v",
    FPU_DIR / "fsqrt.v",
    FPU_DIR / "fcvt.v",
    FPU_DIR / "fquick.v",
    FPU_DIR / "fpu_decoder.v",
    FPU_DIR / "fpu_arbiter.v",
    FPU_DIR / "frm.v",
)

GFX2D_SOURCES = (
    GFX2D_DIR / "gfx2d_regs.sv", GFX2D_DIR / "gfx2d_rop.sv",
    GFX2D_DIR / "gfx2d_raster.sv", GFX2D_DIR / "gfx2d_interp.sv",
    GFX2D_DIR / "gfx2d_cmd.sv", GFX2D_DIR / "gfx2d_fetch.sv",
    GFX2D_DIR / "gfx2d_blend.sv", GFX2D_DIR / "gfx2d.sv",
)

#: Full SoC source list (same order as sim/run-sim/Makefile) for the CP→2D smoke test.
SOC_SOURCES = (
    CORE_DIR / "core_pkg.sv",
    CORE_DIR / "alu.sv", CORE_DIR / "mdu.sv",
    CORE_DIR / "exu.sv", CORE_DIR / "fetch.sv",
    CORE_DIR / "simt_stack.sv", CORE_DIR / "decode.sv",
    CORE_DIR / "regfile.sv", CORE_DIR / "wbu.sv",
    CORE_DIR / "lsu.sv", CORE_DIR / "lsu_coalescer.sv",
    CORE_DIR / "lsu_scheduler.sv", CORE_DIR / "core.sv",
    MEM_DIR / "mem_map.sv", MEM_DIR / "shared_mem.sv",
    MEM_DIR / "instr_mem.sv", MEM_DIR / "global_mem.sv",
    MEM_DIR / "wcb.sv", MEM_DIR / "axi_arb.sv",
    MEM_DIR / "cp_mem_adapter.sv", MEM_DIR / "mem_perf.sv",
    FPU_DIR / "fpu_pkg.sv", FPU_DIR / "fpu.v", FPU_DIR / "fma_unit.v",
    FPU_DIR / "fdiv.v", FPU_DIR / "fsqrt.v",
    FPU_DIR / "fcvt.v", FPU_DIR / "fquick.v",
    FPU_DIR / "fpu_arbiter.v", FPU_DIR / "frm.v",
    CACHE_DIR / "cache_sram.sv", CACHE_DIR / "cmd_cache.sv",
    CP_DIR / "cp_pkg.sv", CP_DIR / "axil_slave.sv",
    CP_DIR / "cp_regs.sv", CP_DIR / "cmd_decode.sv",
    CP_DIR / "crc32_word.sv", CP_DIR / "cp.sv",
    *GFX2D_SOURCES,
    RTL_DIR / "tensor/gemm_engine.sv",
    TB_RTL_DIR / "axi_ram_model.sv", TB_RTL_DIR / "axi_ram_dual.sv",
    SIM_RTL_DIR / "gpu_system.sv",
)

DUTS: dict[str, Dut] = {
    "axi_width_up": Dut(
        name="axi_width_up",
        toplevel="axi_width_up_wrap",
        sources=[
            RTL_DIR / "mem" / "axi_width_up.sv",
            TB_RTL_DIR / "axi_ram_model.sv",
            TB_RTL_DIR / "axi_width_up_wrap.sv",
        ],
        test_module="tests.mem.test_axi_width_up",
        essential=False,
        include_dirs=RTL_INCLUDES,
    ),
    # -- leaf blocks, purely combinational: cheapest place to start --------
    "fpu_decoder": Dut(
        name="fpu_decoder",
        essential=False,
        toplevel="fpu_decoder",
        sources=(FPU_DIR / "fpu_decoder.v",),
        test_module="tests.fpu.test_fpu_decoder",
    ),
    "fcvt": Dut(
        name="fcvt",
        toplevel="fcvt",
        sources=(FPU_DIR / "fcvt.v", FPU_DIR / "frm.v"),
        include_dirs=(FPU_DIR,),
        test_module="tests.fpu.test_fcvt",
    ),
    "fpu_arbiter": Dut(
        name="fpu_arbiter",
        essential=False,
        toplevel="fpu_arbiter",
        sources=(FPU_DIR / "fpu_arbiter.v",),
        include_dirs=(FPU_DIR,),
        parameters={"NUM_PORTS": 4, "ID_WIDTH": 5, "DATA_WIDTH": 32},
        test_module="tests.fpu.test_fpu_arbiter",
    ),
    # -- the real thing ---------------------------------------------------
    "fpu": Dut(
        name="fpu",
        toplevel="fpu",
        sources=FPU_ALL_SOURCES,
        include_dirs=(FPU_DIR,),
        parameters={"ID_WIDTH": 5},
        test_module="tests.fpu.test_fpu_top",
    ),
    # One or two SRT divider slots in the FPU.
    "fpu_arbiter_5": Dut(
        name="fpu_arbiter_5",
        essential=False,
        toplevel="fpu_arbiter",
        sources=(FPU_DIR / "fpu_arbiter.v",),
        include_dirs=(FPU_DIR,),
        parameters={"NUM_PORTS": 5, "ID_WIDTH": 5, "DATA_WIDTH": 32},
        test_module="tests.fpu.test_fpu_arbiter",
    ),
    "fpu_arbiter_6": Dut(
        name="fpu_arbiter_6",
        essential=False,
        toplevel="fpu_arbiter",
        sources=(FPU_DIR / "fpu_arbiter.v",),
        include_dirs=(FPU_DIR,),
        parameters={"NUM_PORTS": 6, "ID_WIDTH": 5, "DATA_WIDTH": 32},
        test_module="tests.fpu.test_fpu_arbiter",
    ),
    # -- shader core front end (SystemVerilog) ------------------------------
    # NOTE: the `core`/`mem` DUTs are Verilator-only.  Icarus Verilog's
    # SystemVerilog support is a subset and cannot elaborate them (it rejects
    # member assignment into a packed-struct array, and it does not implement
    # the `inside` operator that `core/decode.sv` uses), so `--sim icarus`
    # covers the FPU only.  Lint them with, e.g.:
    #   tb/.tools/pytools/verilator/bin/verilator --lint-only -Wall \
    #       -Ihw/rtl -Ihw/rtl/core hw/rtl/core/simt_stack.sv hw/rtl/core/fetch.sv
    "simt_stack": Dut(
        name="simt_stack",
        toplevel="simt_stack",
        sources=(CORE_DIR / "simt_stack.sv",),
        include_dirs=RTL_INCLUDES,
        parameters={"DEPTH": 8, "LANES": 8},
        test_module="tests.core.test_simt_stack",
    ),
    #: SIMT_OVF (ISA §2.6) is unreachable with an 8-deep stack, so the overflow
    #: path is exercised on a deliberately tiny instance instead.
    "simt_stack_ovf": Dut(
        name="simt_stack_ovf",
        essential=False,
        toplevel="simt_stack",
        sources=(CORE_DIR / "simt_stack.sv",),
        include_dirs=RTL_INCLUDES,
        parameters={"DEPTH": 2, "LANES": 8},
        test_module="tests.core.test_simt_stack_ovf",
    ),
    "fetch": Dut(
        name="fetch",
        toplevel="fetch",
        sources=(CORE_DIR / "simt_stack.sv", CORE_DIR / "fetch.sv"),
        include_dirs=RTL_INCLUDES,
        test_module="tests.core.test_fetch",
    ),
    # -- memory ------------------------------------------------------------
    "instr_mem": Dut(
        name="instr_mem",
        essential=False,
        toplevel="instr_mem",
        sources=(MEM_DIR / "instr_mem.sv",),
        include_dirs=RTL_INCLUDES,
        test_module="tests.mem.test_instr_mem",
    ),
    "lsu_coalescer": Dut(
        name="lsu_coalescer",
        essential=False,
        toplevel="lsu_coalescer",
        sources=(CORE_DIR / "lsu_coalescer.sv",),
        include_dirs=RTL_INCLUDES,
        test_module="tests.mem.test_lsu_coalescer",
    ),
    "global_mem": Dut(
        name="global_mem",
        toplevel="global_mem_wrap",
        sources=(MEM_DIR / "global_mem.sv", MEM_DIR / "wcb.sv",
                 TB_RTL_DIR / "axi_ram_model.sv", TB_RTL_DIR / "global_mem_wrap.sv"),
        include_dirs=RTL_INCLUDES,
        test_module="tests.mem.test_global_mem",
    ),
    "global_mem_axi": Dut(
        name="global_mem_axi",
        essential=False,
        toplevel="global_mem",
        sources=(MEM_DIR / "global_mem.sv", MEM_DIR / "wcb.sv"),
        include_dirs=RTL_INCLUDES,
        test_module="tests.mem.test_global_mem_axi",
    ),
    # -- INT8 GEMM, standalone and connected to CP and shared memory -------
    "gemm": Dut(
        name="gemm", toplevel="gemm_engine", essential=False,
        sources=(RTL_DIR / "tensor/gemm_engine.sv",),
        test_module="tests.tensor.test_gemm",
    ),
    "soc_gemm": Dut(
        name="soc_gemm", toplevel="gpu_system", essential=False,
        sources=SOC_SOURCES, include_dirs=RTL_INCLUDES,
        test_module="tests.tensor.test_soc_gemm",
    ),
    # -- 2D engine with its own RAM port and GEMM disabled ----------------
    "soc_2d": Dut(
        name="soc_2d",
        essential=False,
        toplevel="gpu_system",
        sources=SOC_SOURCES,
        include_dirs=RTL_INCLUDES,
        parameters={"DDR_WORDS": 1 << 19, "HAS_GEMM": 0},
        test_module="tests.gfx2d.test_soc_2d",
    ),
    "gfx2d64": Dut(
        name="gfx2d64",
        toplevel="gfx2d_wrap",
        sources=(*GFX2D_SOURCES, TB_RTL_DIR / "axi_ram_model.sv", TB_RTL_DIR / "gfx2d_wrap.sv"),
        test_module="tests.gfx2d.test_gfx2d",
        essential=False,
        include_dirs=RTL_INCLUDES,
        parameters={"DATA_W": 64, "RAM_WORDS": 1 << 14},
    ),

    "gfx2d": Dut(
        name="gfx2d",
        toplevel="gfx2d_wrap",
        sources=(*GFX2D_SOURCES, TB_RTL_DIR / "axi_ram_model.sv", TB_RTL_DIR / "gfx2d_wrap.sv"),
        include_dirs=RTL_INCLUDES + (GFX2D_DIR,),
        test_module="tests.gfx2d.test_gfx2d",
    ),
    "wcb": Dut(
        name="wcb",
        essential=False,
        toplevel="wcb",
        sources=(MEM_DIR / "wcb.sv",),
        include_dirs=RTL_INCLUDES,
        test_module="tests.mem.test_wcb",
    ),
    "lsu": Dut(
        name="lsu",
        toplevel="lsu",
        sources=(CORE_DIR / "lsu.sv", CORE_DIR / "lsu_coalescer.sv",
                 MEM_DIR / "mem_map.sv"),
        include_dirs=RTL_INCLUDES,
        test_module="tests.mem.test_lsu",
    ),
    "lsu_scheduler": Dut(
        name="lsu_scheduler",
        essential=False,
        toplevel="lsu_scheduler",
        sources=(CORE_DIR / "lsu_scheduler.sv",),
        include_dirs=RTL_INCLUDES,
        test_module="tests.mem.test_lsu_scheduler",
    ),
    "mem_map": Dut(
        name="mem_map",
        essential=False,
        toplevel="mem_map",
        sources=(MEM_DIR / "mem_map.sv",),
        include_dirs=RTL_INCLUDES,
        test_module="tests.mem.test_mem_map",
    ),
    "shared_mem": Dut(
        name="shared_mem",
        toplevel="shared_mem",
        sources=(MEM_DIR / "shared_mem.sv",),
        include_dirs=RTL_INCLUDES,
        test_module="tests.mem.test_shared_mem",
    ),
    # -- command processor (SystemVerilog) ---------------------------------
    "core": Dut(
        name="core",
        toplevel="core",
        sources=(
            CORE_DIR / "core_pkg.sv",
            CORE_DIR / "alu.sv",
            CORE_DIR / "mdu.sv",
            CORE_DIR / "exu.sv",
            CORE_DIR / "fetch.sv",
            CORE_DIR / "simt_stack.sv",
            CORE_DIR / "decode.sv",
            CORE_DIR / "regfile.sv",
            CORE_DIR / "wbu.sv",
            CORE_DIR / "lsu.sv",
            CORE_DIR / "lsu_coalescer.sv",
            CORE_DIR / "lsu_scheduler.sv",
            MEM_DIR / "mem_map.sv",
            MEM_DIR / "shared_mem.sv",
            MEM_DIR / "instr_mem.sv",
            FPU_DIR / "fpu_pkg.sv",
            FPU_DIR / "fpu.v",
                    FPU_DIR / "fma_unit.v",
            FPU_DIR / "fdiv.v",
            FPU_DIR / "fsqrt.v",
            FPU_DIR / "fcvt.v",
            FPU_DIR / "fquick.v",
            FPU_DIR / "fpu_arbiter.v",
            FPU_DIR / "frm.v",
            CORE_DIR / "core.sv",
        ),
        include_dirs=RTL_INCLUDES,
        test_module="tests.core.test_core",
    ),
    # Direct ports let the testbench independently stall each AXI channel.
    "axi_arb_four": Dut(
        name="axi_arb_four", toplevel="axi_arb", essential=False,
        sources=(MEM_DIR / "axi_arb.sv",), include_dirs=RTL_INCLUDES,
        parameters={"NUM_M": 4}, build_args={"verilator": ["--assert"]},
        test_module="tests.mem.test_axi_arb_stall",
    ),
    "axi_arb_stall": Dut(
        name="axi_arb_stall",
        toplevel="axi_arb",
        sources=(MEM_DIR / "axi_arb.sv",),
        include_dirs=RTL_INCLUDES,
        build_args={"verilator": ["--assert"]},
        test_module="tests.mem.test_axi_arb_stall",
    ),
    "gfx2d_interp": Dut(
        name="gfx2d_interp",
        toplevel="gfx2d_interp",
        sources=(GFX2D_DIR / "gfx2d_interp.sv",),
        essential=False,
        test_module="tests.gfx2d.test_interp",
    ),
    "gfx2d_rop64": Dut(
        name="gfx2d_rop64",
        toplevel="gfx2d_rop",
        sources=(GFX2D_DIR / "gfx2d_rop.sv",),
        parameters={"DATA_W": 64},
        test_module="tests.gfx2d.test_rop",
    ),
    "axi_arb": Dut(
        name="axi_arb",
        toplevel="axi_arb_wrap",
        sources=(MEM_DIR / "axi_arb.sv", TB_RTL_DIR / "axi_ram_model.sv",
                 TB_RTL_DIR / "axi_arb_wrap.sv"),
        include_dirs=RTL_INCLUDES,
        test_module="tests.mem.test_axi_arb",
    ),
    "cp_adapter": Dut(
        name="cp_adapter",
        essential=False,
        toplevel="cp_adapter_wrap",
        sources=(MEM_DIR / "cp_mem_adapter.sv", TB_RTL_DIR / "axi_ram_model.sv",
                 TB_RTL_DIR / "cp_adapter_wrap.sv"),
        include_dirs=RTL_INCLUDES,
        test_module="tests.mem.test_cp_adapter",
    ),
    "cmd_cache": Dut(
        name="cmd_cache",
        toplevel="cmd_cache",
        sources=(CACHE_DIR / "cache_sram.sv", CACHE_DIR / "cmd_cache.sv"),
        include_dirs=RTL_INCLUDES,
        test_module="tests.cp.test_cmd_cache",
    ),
    "cp": Dut(
        name="cp",
        toplevel="cp",
        sources=(CP_DIR / "cp_pkg.sv", CP_DIR / "axil_slave.sv", CP_DIR / "cp_regs.sv",
                 CP_DIR / "cmd_decode.sv", CP_DIR / "crc32_word.sv",
                 CACHE_DIR / "cache_sram.sv", CACHE_DIR / "cmd_cache.sv", CP_DIR / "cp.sv"),
        include_dirs=RTL_INCLUDES + (CP_DIR,),
        test_module="tests.cp.test_cp",
    ),
    "crc32_word": Dut(
        name="crc32_word",
        essential=False,
        toplevel="crc32_word",
        sources=(CP_DIR / "crc32_word.sv",),
        include_dirs=RTL_INCLUDES + (CP_DIR,),
        test_module="tests.cp.test_crc32",
    ),
    #: `fetch` against the **real** instruction SRAM instead of the testbench's
    #: fake imem; the wrapper is simulation-only glue (see tests/core/fetch_env).
    "fetch_imem": Dut(
        name="fetch_imem",
        essential=False,
        toplevel="fetch_imem_wrap",
        sources=(CORE_DIR / "simt_stack.sv", CORE_DIR / "fetch.sv",
                 MEM_DIR / "instr_mem.sv", TB_RTL_DIR / "fetch_imem_wrap.sv"),
        include_dirs=RTL_INCLUDES,
        test_module="tests.core.test_fetch_imem",
    ),
}


# The same functional tests exercise the FPGA memories and DSP products.
TINY_DIR = RTL_DIR.parent / "tiny-rtl"
TINY_TENSOR = (TINY_DIR / "tensor/tiny_gemm_bank.sv", TINY_DIR / "tensor/tiny_int8_mul.sv")
DUTS["tiny_gemm"] = replace(
    DUTS["gemm"], name="tiny_gemm", sources=(*TINY_TENSOR, *DUTS["gemm"].sources),
    build_args={sim: ["-DTINY_GEMM"] for sim in ("verilator", "icarus")},
)


DUTS["tiny_fpu"] = replace(
    DUTS["fpu"], name="tiny_fpu", essential=False,
    parameters={"ID_WIDTH": 5, "FMA_DSP": 1},
    sources=tuple(TINY_DIR / "core/fsqrt.sv" if f.name == "fsqrt.v" else f
                  for f in FPU_ALL_SOURCES),
)

DUTS["tiny_arb"] = replace(
    DUTS["axi_arb_stall"], name="tiny_arb", essential=False,
    parameters={"MULTI_READ": 1}, test_module="tests.mem.test_tiny_arb",
)

DUTS["tiny_wcb"] = replace(
    DUTS["global_mem_axi"], name="tiny_wcb",
    parameters={"GATHER_PARTIAL": 1, "MULTI_READ": 1}, test_module="tests.mem.test_tiny_wcb",
)


DUTS["tiny_mdu"] = Dut(
    name="tiny_mdu", toplevel="mdu", essential=False,
    sources=(CORE_DIR / "core_pkg.sv", TINY_DIR / "core/mdu.sv"),
    include_dirs=RTL_INCLUDES, test_module="tests.core.test_tiny_mdu",
)


TINY_SOURCES = tuple((TINY_DIR / f).resolve() for f in
                     (TINY_DIR / "sources.f").read_text().splitlines() if f)
DUTS["tiny_core"] = replace(
    DUTS["core"], name="tiny_core", toplevel="tiny_core", essential=False,
    test_module="tests.core.test_core,tests.core.test_tiny_core",
    sources=TINY_SOURCES[:TINY_SOURCES.index(TINY_DIR / "core/tiny_core.sv") + 1],
)


DUTS["tiny_gpu"] = Dut(
    name="tiny_gpu", toplevel="tiny_gpu_wrap", essential=False,
    sources=TINY_SOURCES
            + (TB_RTL_DIR / "axi_ram_dual.sv", TB_RTL_DIR / "tiny_gpu_wrap.sv"),
    include_dirs=RTL_INCLUDES, test_module="tests.tensor.test_soc_gemm,tests.tensor.test_tiny_gpu",
    build_args=DUTS["tiny_gemm"].build_args,
)


DUTS["tiny_gpu_full2d"] = replace(
    DUTS["tiny_gpu"], name="tiny_gpu_full2d",
    build_args={"verilator": ["-DTINY_GEMM", "-DTINY_FULL_2D"]},
)


ZYNQ_DIR = TINY_DIR.parents[1] / "fpga/zynq"
DUTS["tiny_zynq"] = replace(
    DUTS["tiny_gpu"], name="tiny_zynq",
    sources=(*DUTS["tiny_gpu"].sources, ZYNQ_DIR / "tiny_window.v", ZYNQ_DIR / "tiny_zynq.v"),
    test_module=DUTS["tiny_gpu"].test_module + ",tests.tensor.test_zynq",
    build_args={"verilator": ["-DTINY_GEMM", "-DTINY_ZYNQ_TEST"]},
)


# Replay the complete SM suite with simultaneous FP issue and writeback.
DUTS["core_fadd"] = replace(DUTS["core"], name="core_fadd", essential=False,
                            parameters={"EXTRA_FADD": 1})


def get(name: str) -> Dut:
    try:
        return DUTS[name]
    except KeyError:
        known = ", ".join(sorted(DUTS))
        raise KeyError(f"unknown DUT {name!r}; known: {known}") from None
