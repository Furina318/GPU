ROOT      := $(abspath ../..)
ifeq ($(EXTRA_FADD),1)
  BUILD := build/extra-add
  ADD_FLAGS := "-GEXTRA_FADD=1'b1"
else
  BUILD := build
endif
ifeq ($(DIV_SLOTS),4)
  BUILD := $(BUILD)-div4
  ADD_FLAGS += -GDIV_SLOTS=4
endif
VERILATOR := verilator
CXX       ?= g++
CXXFLAGS  ?= -O3 -std=c++17
DEFS      :=
THREADS ?= 2
VERILATOR_FLAGS := -O3 -Wno-fatal --threads $(THREADS) --build-jobs 4 --x-assign fast --x-initial fast

# 波形支持: TRACE=fst(默认, --fst 可用) / TRACE=vcd(用 --vcd) / TRACE=off(不编)
TRACE ?= fst
ifeq ($(TRACE),fst)
  LZ4_DEV := $(firstword $(wildcard /usr/include/lz4.h /usr/local/include/lz4.h))
  ifeq ($(LZ4_DEV),)
    $(info [run-sim] 没找到 <lz4.h>: 退回 VCD 波形(装 liblz4-dev 可启用 FST), 用 --vcd 导出)
    override TRACE := vcd
  endif
endif
ifeq ($(TRACE),fst)
  VERILATOR_FLAGS += --trace-fst
  DEFS            += -DRUNSIM_FST
else ifeq ($(TRACE),vcd)
  VERILATOR_FLAGS += --trace
  DEFS            += -DRUNSIM_VCD
endif

# SDL2 窗口(可选): 有就支持 --view, 没有也能编译(运行时提示装 libsdl2-dev)
SDL_CFLAGS := $(shell pkg-config --cflags sdl2 2>/dev/null)
SDL_LIBS   := $(shell pkg-config --libs sdl2 2>/dev/null)
ifneq ($(strip $(SDL_LIBS)),)
  DEFS    += -DRUNSIM_HAVE_SDL $(SDL_CFLAGS)
  LDFLAGS += $(SDL_LIBS)
else
  $(info [run-sim] 未找到 SDL2(pkg-config sdl2): --view 不可用, 其余功能正常)
endif

RTL_INC := -I$(ROOT)/hw/rtl -I$(ROOT)/hw/rtl/core -I$(ROOT)/hw/rtl/mem \
           -I$(ROOT)/hw/rtl/cp -I$(ROOT)/hw/rtl/fpu -I$(ROOT)/hw/rtl/cache \
           -I$(ROOT)/hw/rtl/gfx2d -I$(ROOT)/tb/harness/rtl

SRCS := \
  $(ROOT)/hw/rtl/core/core_pkg.sv \
  $(ROOT)/hw/rtl/core/alu.sv $(ROOT)/hw/rtl/core/mdu.sv \
  $(ROOT)/hw/rtl/core/exu.sv $(ROOT)/hw/rtl/core/fetch.sv \
  $(ROOT)/hw/rtl/core/simt_stack.sv $(ROOT)/hw/rtl/core/decode.sv \
  $(ROOT)/hw/rtl/core/regfile.sv $(ROOT)/hw/rtl/core/wbu.sv \
  $(ROOT)/hw/rtl/core/lsu.sv $(ROOT)/hw/rtl/core/lsu_coalescer.sv \
  $(ROOT)/hw/rtl/core/lsu_scheduler.sv $(ROOT)/hw/rtl/core/core.sv \
  $(ROOT)/hw/rtl/mem/mem_map.sv $(ROOT)/hw/rtl/mem/shared_mem.sv \
  $(ROOT)/hw/rtl/mem/instr_mem.sv $(ROOT)/hw/rtl/mem/global_mem.sv \
  $(ROOT)/hw/rtl/mem/wcb.sv $(ROOT)/hw/rtl/mem/axi_arb.sv \
  $(ROOT)/hw/rtl/mem/cp_mem_adapter.sv $(ROOT)/hw/rtl/mem/mem_perf.sv \
  $(ROOT)/hw/rtl/fpu/fpu_pkg.sv $(ROOT)/hw/rtl/fpu/fpu.v $(ROOT)/hw/rtl/fpu/fma_unit.v \
  $(ROOT)/hw/rtl/fpu/fdiv.v $(ROOT)/hw/rtl/fpu/fsqrt.v \
  $(ROOT)/hw/rtl/fpu/fcvt.v $(ROOT)/hw/rtl/fpu/fquick.v \
  $(ROOT)/hw/rtl/fpu/fpu_arbiter.v $(ROOT)/hw/rtl/fpu/frm.v \
  $(ROOT)/hw/rtl/cache/cache_sram.sv $(ROOT)/hw/rtl/cache/cmd_cache.sv \
  $(ROOT)/hw/rtl/cp/cp_pkg.sv $(ROOT)/hw/rtl/cp/axil_slave.sv \
  $(ROOT)/hw/rtl/cp/cp_regs.sv $(ROOT)/hw/rtl/cp/cmd_decode.sv \
  $(ROOT)/hw/rtl/cp/crc32_word.sv $(ROOT)/hw/rtl/cp/cp.sv \
  $(ROOT)/hw/rtl/tensor/gemm_engine.sv \
  $(ROOT)/hw/rtl/gfx2d/gfx2d_regs.sv $(ROOT)/hw/rtl/gfx2d/gfx2d_rop.sv \
  $(ROOT)/hw/rtl/gfx2d/gfx2d_raster.sv $(ROOT)/hw/rtl/gfx2d/gfx2d_interp.sv \
  $(ROOT)/hw/rtl/gfx2d/gfx2d_cmd.sv $(ROOT)/hw/rtl/gfx2d/gfx2d_fetch.sv \
  $(ROOT)/hw/rtl/gfx2d/gfx2d_blend.sv $(ROOT)/hw/rtl/gfx2d/gfx2d.sv \
  $(ROOT)/tb/harness/rtl/axi_ram_model.sv \
  $(ROOT)/tb/harness/rtl/axi_ram_dual.sv \
  rtl/gpu_system.sv

# Verilator 的子 make 不会因 C++ 编译选项改变而重新编译已有 .o。
# 按实际命令参数隔离中间文件，包括命令行 BUILD 覆盖默认硬件目录的情况。
CONFIG_VARS := VERILATOR VERILATOR_FLAGS ADD_FLAGS RTL_INC CXX CXXFLAGS DEFS LDFLAGS \
               OPT_FAST OPT_SLOW OPT_GLOBAL
shell_quote = '$(subst ','"'"',$(1))'
CONFIG_ID := $(shell printf '%s\n' $(foreach v,$(CONFIG_VARS),$(call shell_quote,$(v)=$($(v)))) | sha256sum | cut -c1-16)
ifeq ($(CONFIG_ID),)
  $(error 无法计算构建配置标识，请检查 sha256sum)
endif
# Verilator 的 VPATH 会搜索父目录，避免从旧版 obj_dir 拾取 tb_main.o。
OBJ_DIR := $(BUILD)/models/$(CONFIG_ID)
MODEL   := $(OBJ_DIR)/run_sim
BIN     := $(BUILD)/run_sim

# 别名的默认参数(只有别名用得到; make run 完全走 ARGS)
WARPS  ?= 4
W      ?= 32
H      ?= 32
BOX    ?= 6
SCALE  ?= 8
FPS    ?= 30
FRAMES ?=
ARGS   ?=

# 运行入口: 不 cd(镜像由测试台自己按名字找), 参数原样透传
RUN := $(abspath $(BIN))

.PHONY: all help run lint check check-cli bench demo demo-headless scene2d clean images clear gouraud matmul abs anim

all: $(BIN)

include $(ROOT)/sw/gpu_config.mk

# No prerequisite on run_sim. Keep help usable before installing Verilator.
HELP_MAKE := $(if $(HELP_FROM_ROOT),make -C sim/run-sim,make)
AI_DIR := $(if $(HELP_FROM_ROOT),sw/ai,../../sw/ai)
AI_MAKE := make -C $(AI_DIR)
define RTL_HELP
miniGPU RTL 全系统仿真 · Verilator
用法  $(HELP_MAKE) <目标> [变量=值] [ARGS="运行选项"]

运行示例
  $(HELP_MAKE) run ARGS="--image clear --warps 8"
  $(HELP_MAKE) run-sg KERNEL=sunset ARGS="--fb 64x40 --warps 8 --view"
  $(HELP_MAKE) run-sg KERNEL=weave ARGS="--fb 64x40 --view"
  $(HELP_MAKE) run-sg KERNEL=life ARGS="--fb 17x13 --frames 5 --fps 0"
  $(HELP_MAKE) bench-sg-matmul ARGS="--m 32 --n 32 --k 32 --compare"
  $(HELP_MAKE) anim W=64 H=64 WARPS=4 FRAMES=8 BOX=12
  $(HELP_MAKE) demo W=64 H=64 FPS=30 SCALE=6
  $(HELP_MAKE) run ARGS="--scene gfx2d --frames 3 --perf-log build/gfx.log"
  $(HELP_MAKE) run ARGS="--manifest ../../sw/tests/hybrid_frame/hybrid_frame.kmeta"
  $(HELP_MAKE) run ARGS="--image matmul --fst build/wave.fst"

TinyGPT（Tiny-AI）推理
  $(AI_MAKE) check-sm-rtl-debug   # 固定权重，4 个输入 ID → 2 个新 ID，无需训练
  $(AI_MAKE) help                 # 查看模型文件和准备步骤
  $(AI_MAKE) help-bench           # 查看各项校验和性能测试
  已有导出模型后，选一条运行。输入英文提示词，按 Enter 提交
  $(AI_MAKE) infer BACKEND=rtl TOKENS=1             # 贪心续写
  $(AI_MAKE) story BACKEND=rtl STREAM=1 TOKENS=8    # 采样并逐步显示
  $(AI_MAKE) sdl BACKEND=rtl TOKENS=2               # 打开 SDL2 窗口
  默认 BACKEND=sim。MODEL 路径相对于 sw/ai，终端结果在 $(AI_DIR)/build/inference/

目标
  all                       编译 run_sim，默认目标
  images                    汇编内核镜像
  run                       构建并运行，命令行选项写入 ARGS
  run-sg / check-sg          运行 SG 内核（KERNEL=abs 等）或校验 SG 帧程序和内核
  bench-sg-matmul            SG 分块矩阵乘法，支持 --row-major 和 --compare
  bench-sg-life              逐帧校验生命游戏，对照直接读取与 warp 内列和复用
  clear gouraud abs matmul  运行指定内核，可设置 WARPS
  anim / demo-headless      无窗口动画，默认分别为 4 帧和 60 帧
  demo / scene2d            SDL2 动画或 2D 精灵场景，默认分别为持续播放和 30 帧
  lint / check / check-cli  RTL 静态检查、全系统回归、命令行回归
  check-config              检查软硬件共享配置和 RTL 增量构建
  bench                     21 组性能对照，含 anim 与 GEMM 串行和并行
  bench-gemm / bench-gemv   矩阵引擎扫描和向量路径对照
  clean                     删除当前构建目录及本目录下的 FST、VCD 波形

构建与演示变量
  BUILD=$(BUILD)  THREADS=$(THREADS)  TRACE=$(TRACE)  波形支持可选 fst、vcd、off
  EXTRA_FADD=$(or $(EXTRA_FADD),0)  DIV_SLOTS=$(or $(DIV_SLOTS),2)             额外浮点加法通路 0/1，除法槽 2/4
  WARPS=$(WARPS)  W=$(W)  H=$(H)  BOX=$(BOX)         anim 画布须为正方形，边长为 2 的幂
  FRAMES=$(or $(FRAMES),按目标)  FPS=$(FPS)  SCALE=$(SCALE)    FPS 和 SCALE 供 demo 使用
  BASELINE=路径             bench 对比上次的 summary.csv
  同一 BUILD 内按编译配置缓存模型。并发构建不同配置请分开指定 BUILD。

运行选项，传给 ARGS，文件路径相对于 sim/run-sim
  --image FILE|NAME  --kernel NAME  --warps N  --param 字节偏移=值
  --scene gfx2d  --manifest FILE
  --tinygpt-sm DIR  完整前向，传入 infer.py 准备的请求目录
  --tinygpt DIR     仅投影交给 RTL，目录需有 request.txt 和 weights.f32
  --frames N  --fps N  --view  --scale N  --vsync  --box N
  --fb WxH  --w W  --h H  --fb-base ADDR  --fb-out FILE  --ppm-dir DIR
  --ascii  --ascii-cols N  --ascii-rows N  --dump 地址,字数[,文件]
  --check / --no-check  --init / --no-init  --max-cycles N  --quiet
  --perf / --no-perf  --perf-log FILE  --json FILE  --trace / --trace-rtl
  --fst FILE / --vcd FILE   需与编译时的 TRACE 匹配
  --update-golden           用实际结果覆盖清单中的黄金文件
  完整参数说明  $(HELP_MAKE) run ARGS="--help"
endef

help:
	@$(info $(RTL_HELP)):

# 切回已缓存的配置时模型可能比当前入口旧，不能仅按时间戳选择。
.PHONY: FORCE
FORCE:
$(BIN): $(MODEL) FORCE
	@test "$<" -ef "$@" || ln -f "$<" "$@"

$(MODEL): Makefile $(GPU_HEADER) $(GPU_DEFINES) tb_main.cpp $(ROOT)/sw/ai/tinygpt.cpp $(wildcard $(ROOT)/sw/ai/*.hpp) $(wildcard *.hpp) perf_monitor.h perf.vlt $(SRCS) $(wildcard $(ROOT)/sw/frontend/*.h) \
        $(wildcard $(ROOT)/sw/kernels/*.h) $(wildcard $(ROOT)/sw/verify/*.h) \
        $(wildcard $(ROOT)/sw/driver/*.h) $(wildcard $(ROOT)/sw/api/*.h) \
        $(wildcard $(ROOT)/sw/demo/*.h)
	@mkdir -p $(OBJ_DIR)
	$(VERILATOR) --cc --exe --build $(VERILATOR_FLAGS) $(ADD_FLAGS) \
	    --top-module gpu_system $(RTL_INC) \
	    --Mdir $(OBJ_DIR) -o $(abspath $(MODEL)) \
	    perf.vlt $(SRCS) tb_main.cpp $(ROOT)/sw/ai/tinygpt.cpp \
	    -CFLAGS "$(CXXFLAGS) $(DEFS) -I$(ROOT)/sw" -LDFLAGS "$(LDFLAGS)"
	@touch -c "$@"

lint: $(GPU_HEADER)
	$(VERILATOR) --lint-only -Wall $(ADD_FLAGS) --top-module gpu_system $(RTL_INC) $(SRCS)

images:
	$(MAKE) -C $(ROOT)/sim/simulator images

# `make run ARGS="--image clear --warps 8"` 与 sim/simulator 完全同一套命令行;
# 镜像名只写内核名即可(测试台自己去 sim/simulator/build 找 <名>.bin)。
run: $(BIN) images
	$(RUN) $(ARGS)

.PHONY: sg run-sg check-sg bench-sg-matmul bench-sg-life check-build-config
check-config: check-build-config
check-build-config:
	python3 test_build.py

bench-sg-life: $(BIN)
	python3 bench.py --runner "$(RUN)" --life

KERNEL ?= clear
SG_BUILD := $(ROOT)/sim/simulator/build
sg:
	$(MAKE) -C $(ROOT)/sim/simulator BUILD=build sg

run-sg: $(BIN) sg
	$(RUN) --image $(SG_BUILD)/sg/$(KERNEL).bin $(ARGS)

check-sg: $(BIN) sg
	SG_BUILD=$(SG_BUILD) SG_RTL=$(RUN) python3 $(ROOT)/sw/tests/test_sg.py

bench-sg-matmul: $(BIN)
	python3 $(ROOT)/sw/tests/bench_sg_matmul.py --exe $(RUN) --rtl $(ARGS)

# 便捷别名
clear gouraud matmul abs anim demo demo-headless: images

clear: $(BIN)
	$(RUN) --image clear --warps $(WARPS) $(ARGS)

gouraud: $(BIN)
	$(RUN) --image gouraud --warps $(WARPS) $(ARGS)

matmul: $(BIN)
	$(RUN) --image matmul --warps $(WARPS) $(ARGS)

abs: $(BIN)
	$(RUN) --image abs --warps $(WARPS) $(ARGS)

anim: $(BIN)
	$(RUN) --image anim --warps $(WARPS) --w $(W) --h $(H) \
	    --box $(BOX) $(if $(FRAMES),--frames $(FRAMES),--frames 4) $(ARGS)

# 在 RTL 上跑 2D 应用场景: 与 sw/demo/gfx2d.cpp 共用 sw/demo/gfx2d_scene.h,
# 同一个画面在 C++ 模型与 RTL 上必须逐像素一致。
scene2d: $(BIN)
	$(RUN) --scene gfx2d $(if $(FRAMES),--frames $(FRAMES),--frames 30) --view $(ARGS)

# 动画 demo: SDL 窗口逐帧重算画面(关窗或按 ESC 结束)
demo: $(BIN)
	$(RUN) --image anim --warps $(WARPS) --w $(W) --h $(H) \
	    --box $(BOX) --scale $(SCALE) --fps $(FPS) --view $(if $(FRAMES),--frames $(FRAMES)) $(ARGS)

# 无窗口版本: 逐帧跑并与参考模型对拍
demo-headless: $(BIN)
	$(RUN) --image anim --warps $(WARPS) --w $(W) --h $(H) \
	    --box $(BOX) $(if $(FRAMES),--frames $(FRAMES),--frames 60) $(ARGS)

# Named images also resolve from the repository root for nested AI builds.
check: $(BIN) images
	@fail=0; for k in clear gouraud abs anim matmul; do \
		printf '%-10s ' $$k; \
		if (cd "$(ROOT)" && $(RUN) --image $$k --quiet) >build/$$k.log 2>&1; then \
			echo "校验通过"; \
		else \
			echo "✗ 失败(退出码 $$?), 详见 build/$$k.log"; fail=1; \
		fi; \
	done; \
	printf '%-10s ' gfx2d_ops; \
	if $(RUN) --manifest $(ROOT)/sw/tests/gfx2d_ops/gfx2d_ops.kmeta --quiet \
	        >build/gfx2d_ops.log 2>&1; then echo "清单用例通过"; \
	else echo "✗ 失败(退出码 $$?), 详见 build/gfx2d_ops.log"; fail=1; fi; \
	printf '%-10s ' 2d-demo; \
	if $(RUN) --scene gfx2d --frames 3 --quiet >build/scene2d.log 2>&1; then echo "2D 场景通过"; \
	else echo "✗ 失败(退出码 $$?), 详见 build/scene2d.log"; fail=1; fi; \
	printf '%-10s ' hybrid; \
	if $(RUN) --manifest $(ROOT)/sw/tests/hybrid_frame/hybrid_frame.kmeta --quiet \
	        >build/hybrid_frame.log 2>&1; then echo "混合帧通过"; \
	else echo "✗ 失败(退出码 $$?), 详见 build/hybrid_frame.log"; fail=1; fi; \
	echo; if [ $$fail -eq 0 ]; then echo "全部通过"; else echo "有失败"; exit 1; fi

## make check-cli → 逐个选项跑真实二进制(与模拟器共用同一份矩阵)
check-cli: $(BIN) images
	@python3 $(ROOT)/sw/frontend/tests/cli_matrix.py --bin $(RUN) --backend rtl --cwd "$(ROOT)"

bench: $(BIN) images
	@python3 bench.py --runner "$(RUN)" $(if $(BASELINE),--baseline "$(BASELINE)")

.PHONY: bench-gemm bench-gemv
# Same 64 multipliers and input capacity. Isolate DMA merging and GEMV.
bench-gemm: $(BUILD)/gemm-sweep.csv
bench-gemv: bench-gemm $(BUILD)/gemm-fixed.csv $(BUILD)/gemm-merged.csv $(BUILD)/gemm-vector.csv $(BUILD)/gemm-wide.csv $(BUILD)/gemm-pipe.csv $(BUILD)/gemm-multi.csv
	python3 $(ROOT)/tb/tests/tensor/compare_gemv.py $(BUILD)

$(BUILD)/gemm-fixed.csv: VECTOR=0
$(BUILD)/gemm-fixed.csv: MERGE=0
$(BUILD)/gemm-merged.csv: VECTOR=0
$(BUILD)/gemm-merged.csv: MERGE=1
$(BUILD)/gemm-vector.csv: VECTOR=1
$(BUILD)/gemm-vector.csv: MERGE=1
$(BUILD)/gemm-wide.csv $(BUILD)/gemm-pipe.csv $(BUILD)/gemm-multi.csv: VECTOR=1
$(BUILD)/gemm-wide.csv $(BUILD)/gemm-pipe.csv $(BUILD)/gemm-multi.csv: MERGE=1
$(BUILD)/gemm-wide.csv $(BUILD)/gemm-pipe.csv $(BUILD)/gemm-multi.csv: OVERLAP=1
$(BUILD)/gemm-wide.csv $(BUILD)/gemm-pipe.csv $(BUILD)/gemm-multi.csv: WIDE=1
$(BUILD)/gemm-pipe.csv $(BUILD)/gemm-multi.csv: PIPE=1
$(BUILD)/gemm-multi.csv: MULTI=1
$(BUILD)/gemm-sweep.csv: VECTOR=1
$(BUILD)/gemm-sweep.csv: MERGE=1
$(BUILD)/gemm-sweep.csv: OVERLAP=1
$(BUILD)/gemm-%.csv: $(ROOT)/hw/rtl/tensor/gemm_engine.sv $(ROOT)/tb/tests/tensor/bench_gemm.cpp perf.vlt Makefile
	@mkdir -p $(BUILD)
	$(VERILATOR) --cc --exe --build --top-module gemm_engine --Mdir $(BUILD)/gemm_$* \
	    --build-jobs 2 -Wall -GENABLE_GEMV=$(VECTOR) -GMERGE_READS=$(MERGE) -GOVERLAP_GEMV=$(or $(OVERLAP),0) -GWIDE_GEMV=$(or $(WIDE),0) -GPIPE_GEMV=$(or $(PIPE),0) -GWIDE_GEMM=$(or $(MULTI),0) \
	    -CFLAGS "-O3 -std=c++17 -DVECTOR_MODE=$(VECTOR)" perf.vlt $(filter %.sv %.cpp,$^)
	$(BUILD)/gemm_$*/Vgemm_engine >$@.tmp
	mv $@.tmp $@

clean:
	rm -rf $(BUILD)
	rm -rf *.fst
	rm -rf *.vcd
