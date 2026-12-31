# All corpus files, the isolated CPU environment and trained artifacts stay local.
PYTHON ?= python3
VENV := build/venv
PY := $(VENV)/bin/python
DATA ?= build/data
RUN ?= build/run
BASE_RUN ?= build/run
TRAIN_ARGS ?=
FETCH_ARGS ?=
PREPARE_ARGS ?=
CASE ?= prompt0
SIM := ../../sim/simulator
RTL := ../../sim/run-sim
MODEL ?= $(RUN)/$(CASE)
BACKEND ?= sim
STREAM ?= 0
DISPLAY_MODE ?= off
FULLSCREEN ?= 0
SCALE ?= 2
CHAR_DELAY_MS ?= 25
OPS ?= $(if $(filter tiny,$(BACKEND)),multi,columns)
SCHEDULE ?= $(if $(filter tiny,$(BACKEND)),batch,pipeline)
NORM ?= strict
DIV_SLOTS ?= 2
SM_FLAGS = --schedule $(SCHEDULE) --ops $(OPS) --norm $(NORM) $(if $(filter 1,$(CACHE_FFN)),--cache-ffn)
NORM_FLAGS = $(SM_FLAGS) --div-slots $(DIV_SLOTS) $(if $(filter 1,$(EXTRA_FADD)),--extra-fadd)
INFER_FLAGS = $(NORM_FLAGS) --display "$(DISPLAY_MODE)" --model "$(MODEL)" --backend "$(BACKEND)" $(if $(TOKENS),--tokens "$(TOKENS)") \
              $(if $(filter 1,$(STREAM)),--stream --char-delay-ms "$(CHAR_DELAY_MS)")
RTL_BUILD := build/ai$(if $(filter 1,$(EXTRA_FADD)),-add)$(if $(filter 4,$(DIV_SLOTS)),-div4)
RTL_BIN := $(RTL)/$(RTL_BUILD)/run_sim
export CCACHE_DIR ?= $(abspath build/ccache)
export CCACHE_TEMPDIR ?= $(abspath build/ccache-tmp)

# help 只检查导出文件是否存在，不构建、不安装依赖。
TEXT_FILES := manifest.json weights.f32 tokenizer.json
MISSING_TEXT_FILES = $(strip $(foreach f,$(TEXT_FILES),$(if $(wildcard $(MODEL)/$(f)),,$(f))))
define AI_HELP
TinyGPT（Tiny-AI） · 在 sw/ai 中执行以下命令，仓库根目录可用 make -C sw/ai <目标>
终端模型  $(MODEL)  $(if $(MISSING_TEXT_FILES),缺少 $(MISSING_TEXT_FILES),已找到模型和分词器文件)

第一次运行，无需下载或训练
  依赖 Python 3、Make、cpp、C++17 和 Linux Kconfig 的 conf。RTL 另需 Verilator
  make test-sm                       # 指令模拟器，检查固定权重、输入边界和显示
  make check-sm-rtl-debug            # RTL，4 个输入 ID → 2 个新 ID，检查末尾的 PASS
  make check-tiny-debug              # Zynq 单 SM RTL，同一组调试输入

已有导出模型，看到提示后输入英文（如 Once upon a time）并按 Enter
  make setup-infer                   # 缺少 tokenizers 时安装分词依赖，不下载权重
  make infer                         # 贪心续写，v1 默认生成 16 个新 token
  make infer BACKEND=rtl TOKENS=1    # 用 RTL 试一个新 token，首次构建和预填充需等待
  make check-tiny CASE=prompt0       # 用单 SM RTL 核对已导出模型的完整推理
  make infer BACKEND=tiny TOKENS=2   # 单 SM、4 warp，使用 Zynq 地址窗口
  make -s story STREAM=1 TOKENS=8    # 采样续写，逐步显示。省略 TOKENS 时生成 48 个
  make sdl                           # SDL2 窗口，默认 32 个，Enter 提交，Esc 退出
  python3 infer.py --prompt 'Once' --tokens 2 --verify   # 指定输入并核对结果

选择模型和输出
  infer、story、sdl 自动构建，默认 BACKEND=sim，逐周期仿真用 BACKEND=rtl
  make sim 和 make rtl 仅构建。TOKENS=N 指定新 token 数，STREAM=1 用于 infer 和 story
  RUN=build/run CASE=prompt0     终端默认读取 RUN/CASE，可换 prompt1、prompt2
  MODEL=build/run128/prompt0     直接指定导出目录，优先于 RUN/CASE
  sdl 和 gui 等价，优先选已有的 build/run128。需 pkg-config 和 SDL2 开发包
  make sdl BACKEND=rtl TOKENS=2 FULLSCREEN=1   # 全屏运行 RTL
  终端结果在 build/inference/<后端>-*/result.json，RTL 另有 perf.log

从零训练，依次执行。已有训练记录时请另选 RUN 目录
  make setup && make fetch && make prepare   # 安装 CPU 依赖、下载语料、准备数据
  make train && make export                  # 训练并导出到 RUN 下的 prompt0 至 prompt2

更多入口  make help-bench 查看构建、校验和性能对照，python3 infer.py --help 查看推理选项
详细说明  README.md（模型与输入）  sm/README.md（设备请求）  PERF.md（性能记录）
endef

define AI_BENCH_HELP
TinyGPT 构建与验证 · 以下命令在 sw/ai 目录执行

只构建
  make sm                         # 预处理并汇编 build/sm.bin
  make sim                        # 另建 ../../sim/simulator/build/tinygpt-run
  make rtl                        # 在 sim 基础上加建无波形的 $(RTL_BIN)
  make rtl-model                  # 仅构建 RTL 测试台
  make rtl-add                    # 仅构建带额外浮点加法通路的 RTL 测试台

无需训练权重
  make check-sm-debug             # 固定输入，用 sim 校验完整前向。test-sm 另测边界和显示
  make check-sm-rtl-debug         # 固定输入，用 RTL 校验完整前向（C 级）
  make check-rtl-debug            # 固定输入，RTL 计算线性投影，主机完成其余算子（B 级）
  make test-display-rtl           # 检查 RTL 的 2D 显示路径
  make bench-attention            # 比较注意力实现，PRESET=debug 或 v1
  make bench-ops                  # 固定注意力，对照其他算子，PRESET 同上
  make bench-history              # 测已有 KV 时的单行注意力
  make bench-quant                # 对照激活量化的线程分工
  make bench-norm                 # 对照归一化，使用额外浮点加法通路时运行 make bench-norm-add

需要导出的 v1 模型，默认 RUN=build/run CASE=prompt0
  make check-sm                   # sim 校验 RUN 下的 prompt0、prompt1、prompt2
  make check-sm-rtl CASE=prompt0  # RTL 校验一个完整请求（C 级）
  make check-rtl CASE=prompt0     # 仅将投影交给 RTL（B 级）
  make check-qkv                  # sim 和 RTL 回放 RUN/CASE 的首层预填充与解码投影
  make test-prompt                # 检查提示词、文件和标准输入
  make test-sdl                   # 使用 SDL2 无窗口驱动检查显示
  make bench-pipeline TOKENS=2    # 对比 batch 与 pipeline，默认 16 个新 token
  make bench-prefill              # 固定旧流水对照行分段，至少 16 个输入 ID，默认生成 1 个 token
  make bench-stages               # 逐项对比合并后处理、FFN 参数复用、Attention 重叠
  make bench-decode               # 单个输入 ID，对照 GEMV 分段，默认 2 个新 token
  make bench-cuts                 # 逐个移动 QKV、up、词表的 GEMV 切分点，默认生成 2 个 token
  make bench-warp                 # 对照共享内存与寄存器归约，RTL 版本用 make bench-warp-rtl
  make compare-stories            # 比较基础与扩训模型的续写，需对应数据
  make check-continuity           # 比较角色和目标物的连贯性，需对应数据

推理调度  SCHEDULE=pipeline（默认）|batch|immediate，OPS=columns，NORM=strict
预填充    CACHE_FFN=1 可共享 FFN 通道参数以减少读取，默认关闭
RTL 配置  DIV_SLOTS=2 或 4，EXTRA_FADD=1 开启额外浮点加法通路
性能校验  流水调度基准可加 VERIFY=1，比较报告写入打印目录的 summary.json
endef

.PHONY: help help-bench setup setup-infer fetch prepare train export check-qkv check-rtl check-rtl-debug
help:
	@$(info $(AI_HELP)):

help-bench:
	@$(info $(AI_BENCH_HELP)):

$(PY):
	$(PYTHON) -m venv $(VENV)

setup-infer: $(PY)
	$(PY) -m pip install --no-cache-dir -r requirements-infer.txt

setup: $(PY)
	$(PY) -m pip install --no-cache-dir -r requirements-cpu.txt

fetch:
	$(PYTHON) fetch_stories.py $(DATA) $(FETCH_ARGS)

prepare:
	RAYON_NUM_THREADS=4 $(PY) prepare.py $(DATA) $(PREPARE_ARGS)

train:
	$(PY) train.py $(DATA) $(RUN) $(TRAIN_ARGS)

export:
	$(MAKE) -C $(SIM) build/test_tinygpt
	$(PY) export.py $(DATA) $(RUN) $(SIM)/build/test_tinygpt

check-qkv: rtl-model
	$(MAKE) -C $(SIM) build/simulator
	@mkdir -p $(RUN)/checks
	@set -e; for stage in decode prefill; do \
	    manifest=$(RUN)/$(CASE)/$$stage.kmeta; prefix=$(RUN)/checks/$(CASE)-$$stage; \
	    $(SIM)/build/simulator --manifest $$manifest --check --json $$prefix-simu.json; \
	    $(RTL_BIN) --manifest $$manifest --check --max-cycles 5000000 \
	        --json $$prefix-rtl.json --perf-log $$prefix.log; \
	    grep 'AXI vs RTL:' $$prefix.log | tail -1 | grep -q 'AXI vs RTL: OK'; \
	done

check-rtl: rtl-model
	@mkdir -p $(MODEL)/rtl
	$(RTL_BIN) --tinygpt $(MODEL) --perf-log $(MODEL)/rtl/perf.log
	$(PYTHON) check_rtl.py $(MODEL)

check-rtl-debug:
	$(MAKE) -C $(SIM) test-tinygpt
	$(MAKE) check-rtl MODEL=$(SIM)/build/tinygpt/debug

.PHONY: sm sim
sm: build/sm.bin
# norm_tree and 128-column quantization synchronize within one SM.
build/sm.bin: sm/tinygpt.S Makefile $(wildcard sm/*.inc) ../assembly.py ../gpu_config.py ../../hw/rtl/defines.vh
	@mkdir -p build
	cpp -P -x assembler-with-cpp $< >build/tinygpt.S
	$(PYTHON) ../assembly.py build/tinygpt.S --format image -o $@

sim: sm
	$(MAKE) -C $(SIM) build/tinygpt-run

.PHONY: rtl rtl-model infer story check-sm-debug check-sm-rtl-debug check-sm check-sm-rtl test-sm test-prompt
# Keep AI simulation independent of the trace-enabled graphics build.
rtl: sim rtl-model
rtl-model:
	@mkdir -p "$(CCACHE_DIR)" "$(CCACHE_TEMPDIR)"
	$(MAKE) -C $(RTL) all BUILD=$(RTL_BUILD) DIV_SLOTS=$(DIV_SLOTS) TRACE=off THREADS=2 OPT_FAST=-O3

.PHONY: gui sdl test-sdl
build/sdl_window.so: sdl_window.cpp
	@mkdir -p build
	@pkg-config --exists sdl2 || { echo "SDL2 development files required (libsdl2-dev)"; exit 1; }
	$(CXX) -std=c++17 -O2 -Wall -Wextra -fPIC -shared $< -o $@ $$(pkg-config --cflags --libs sdl2)

gui: sdl
sdl: TOKENS = 32
sdl: DISPLAY_MODE = overlap
sdl: RUN = $(if $(wildcard build/run128/prompt0/manifest.json),build/run128,build/run)
sdl: build/sdl_window.so $(if $(filter rtl,$(BACKEND)),rtl,sim)
	@$(PYTHON) sdl.py --model "$(MODEL)" --backend "$(BACKEND)" --tokens "$(TOKENS)" $(NORM_FLAGS) \
	    --scale "$(SCALE)" --display "$(DISPLAY_MODE)" $(if $(filter 1,$(FULLSCREEN)),--fullscreen) $(SDL_ARGS)

test-sdl: build/sdl_window.so sim
	@SDL_VIDEODRIVER=dummy $(PYTHON) ../../tb/tests/transformer/test_sdl.py "$(MODEL)"

infer:
	@$(PYTHON) infer.py $(INFER_FLAGS)

story: TOKENS = 48
story:
	@$(PYTHON) infer.py $(INFER_FLAGS) --temperature 0.55 --top-p 0.9 --no-repeat-ngram 4

.PHONY: compare-stories check-continuity
compare-stories check-continuity: RUN = build/run128
compare-stories check-continuity: DATA = build/data128
compare-stories: sim
	$(PY) evaluate_stories.py "$(DATA)" "$(BASE_RUN)" "$(RUN)"

check-continuity: sim
	$(PY) evaluate_continuity.py "$(DATA)" "$(BASE_RUN)" "$(RUN)"

check-sm-debug: sim
	$(MAKE) -C $(SIM) test-tinygpt
	$(PYTHON) infer.py --no-build --fixture --verify --model $(SIM)/build/tinygpt/debug

check-sm-rtl-debug: rtl
	$(MAKE) -C $(SIM) test-tinygpt
	$(PYTHON) infer.py --no-build --fixture --verify --model $(SIM)/build/tinygpt/debug --backend rtl $(NORM_FLAGS)

check-sm-rtl: rtl
	$(PYTHON) infer.py --no-build --fixture --verify --backend rtl --model "$(MODEL)" $(NORM_FLAGS)

test-sm: check-sm-debug
	$(PYTHON) ../../tb/tests/transformer/test_sm.py
	$(PYTHON) ../../tb/tests/transformer/test_display.py

.PHONY: test-display-rtl
test-display-rtl: rtl
	$(MAKE) -C $(SIM) test-tinygpt
	$(PYTHON) ../../tb/tests/transformer/test_display.py --backend rtl

test-prompt: sim
	$(PYTHON) ../../tb/tests/transformer/test_prompt.py "$(MODEL)"

.PHONY: bench-pipeline bench-decode bench-prefill bench-stages bench-cuts bench-attention bench-ops
bench-decode: BENCH_MODE := --decode
bench-prefill: BENCH_MODE := --prefill
bench-stages: BENCH_MODE := --stages
bench-cuts: BENCH_MODE := --sweep
bench-pipeline bench-decode bench-prefill bench-stages bench-cuts: rtl
	$(PYTHON) bench_pipeline.py --model "$(MODEL)" --rtl $(RTL_BIN) $(BENCH_MODE) \
	    $(if $(TOKENS),--tokens "$(TOKENS)") $(if $(filter 1,$(VERIFY)),--verify)

PRESET ?= debug
bench-attention bench-ops: rtl
	$(MAKE) -C $(SIM) test-tinygpt
	$(PYTHON) bench_attention.py --rtl $(RTL_BIN) --preset $(PRESET) $(if $(filter bench-ops,$@),--operators)

check-sm: sim
	@set -e; for name in prompt0 prompt1 prompt2; do \
	    $(PYTHON) infer.py --no-build --fixture --verify --model "$(RUN)/$$name" $(SM_FLAGS); \
	done

.PHONY: bench-warp bench-warp-rtl
bench-warp: sim
bench-warp-rtl: rtl
bench-warp bench-warp-rtl:
	$(PYTHON) bench_warp.py --model "$(MODEL)" $(if $(filter bench-warp-rtl,$@),--rtl $(RTL_BIN))

.PHONY: bench-history
bench-history: rtl
	$(PYTHON) bench_history.py --rtl $(RTL_BIN)

.PHONY: bench-norm
bench-norm: rtl
	$(PYTHON) bench_norm.py --rtl $(RTL_BIN)

.PHONY: rtl-add bench-norm-add
rtl-add:
	$(MAKE) rtl-model EXTRA_FADD=1
bench-norm-add: sim rtl-add
	$(PYTHON) bench_norm.py --rtl $(RTL)/build/ai-add$(if $(filter 4,$(DIV_SLOTS)),-div4)/run_sim

.PHONY: bench-quant
bench-quant: rtl
	$(PYTHON) bench_quant.py --rtl $(RTL_BIN)

.PHONY: tiny check-tiny-debug check-tiny
tiny: sim
	$(MAKE) -C ../../hw/tiny-rtl tinygpt

check-tiny-debug: tiny
	$(MAKE) -C $(SIM) test-tinygpt
	$(PYTHON) infer.py --backend tiny --no-build --fixture --verify --model $(SIM)/build/tinygpt/debug

check-tiny: tiny
	$(PYTHON) infer.py --backend tiny --no-build --fixture --verify --model "$(MODEL)"
