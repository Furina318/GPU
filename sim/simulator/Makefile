CXX      ?= g++
# -ffp-contract=off: 3D 插值是 FP32 确定性算法(GFX §10.10)，禁止编译器把 a*b+c
# 融合成 FMA；否则 C++ 模型会与逐操作舍入的 Python 参考模型在末位上分叉。
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Iinclude -Isrc -I../../sw
CXXFLAGS += -ffp-contract=off
# 头文件依赖跟踪(-MMD 生成 .d, 末尾 -include 进来): **没有它, 改了头文件只会重编对应的 .cpp**,
# 于是"新 cp.o + 旧 main.o"这种 ABI 不一致的可执行文件会被悄悄链出来(表现为随机段错误)。
DEPFLAGS := -MMD -MP
SRCDIRS  := src shader 2D-engine 3D-engine
BUILD    := build
OBJDIR   := $(BUILD)/obj

ASM      := ../../sw/assembly.py
KERNEL   ?= clear
ARGS     ?=
DEMO_ARGS ?=
ALL_KERNELS := $(patsubst ../../sw/kernels/%.S,%,$(wildcard ../../sw/kernels/*.S))
IMAGES   := $(addprefix $(BUILD)/,$(addsuffix .bin,$(ALL_KERNELS)))

# SDL2 只用于可选的帧缓冲窗口: 有就编译 sdl_show.cpp, 没有就排除掉(不影响其他功能)
HAVE_SDL   ?= $(shell pkg-config --exists sdl2 2>/dev/null && echo 1)
SDL_CFLAGS := $(if $(HAVE_SDL),$(shell pkg-config --cflags sdl2 2>/dev/null))
SDL_LIBS   := $(if $(HAVE_SDL),$(shell pkg-config --libs sdl2 2>/dev/null))
SRCS       := $(wildcard $(addsuffix /*.cpp,$(SRCDIRS)))
ifeq ($(HAVE_SDL),1)
  CXXFLAGS += -DSIMU_HAVE_SDL $(SDL_CFLAGS)
else
  SRCS := $(filter-out src/sdl_show.cpp src/sdl_viewer.cpp,$(SRCS))
endif
LDLIBS   += $(SDL_LIBS)

# 模拟器本体做成静态库(libsimu.a): 除了命令行前端(main.cpp)之外的源码都进去,
# 这样 sw/demo/ 里的 host 驱动可以直接链接同一套 Machine/CP API。
LIB_SRCS := $(filter-out src/main.cpp,$(SRCS))
LIB_OBJS := $(patsubst %.cpp,$(OBJDIR)/%.o,$(LIB_SRCS))
DEMOS     := anim cube pyramid blocks split gfx2d sg_frame
DEMO_BINS := $(addprefix $(BUILD)/,$(DEMOS))

.PHONY: all run debug check check-cli test images sg demo anim cube pyramid blocks split gfx2d clean help

all: $(BUILD)/simulator $(DEMO_BINS)

ROOT := $(abspath ../..)
include $(ROOT)/sw/gpu_config.mk
include config.mk

help:
	@echo "make config / defconfig / olddefconfig / check-config     模拟器选项 / 默认值 / 补齐新选项 / 接口检查"
	@echo "make run [KERNEL=clear|gouraud|abs|anim|matmul] [ARGS=...]  汇编并运行内核"
	@echo "make run ARGS=\"--image clear --warps 8\"                     同一套命令行(与 sim/run-sim 一致)"
	@echo "make run ARGS=\"--manifest ../../sw/tests/gfx2d_ops/gfx2d_ops.kmeta\" 跑 2D 引擎清单用例"
	@echo "make debug [KERNEL=matmul]                              汇编并进入交互式调试器"
	@echo "make check                                              跑全部内核 + 2D 清单用例"
	@echo "make check-cli                                          逐个选项跑真实二进制(CLI 矩阵)"
	@echo "make test                                               回归测试(正例 + 错误路径 + 运行模式)"
	@echo "make test-tinygpt                                       TinyGPT FP32 与 INT8 命令环回归(固定测试权重)"
	@echo "make -C ../../sw/ai help                                TinyGPT 文本推理、SDL 演示与 RTL 验证"
	@echo "make anim/cube/pyramid/blocks/split/gfx2d [DEMO_ARGS=...]     运行对应 demo"
	@echo "make demo                                               只编译 demo(不运行)"
	@echo "make images                                             只汇编出镜像"
	@echo "make sg / run-sg KERNEL=abs / check-sg                  编译 SG 示例、运行一个内核、校验 SG"
	@echo "../../sg run life [--headless --frames 8 --ref life]    SG 帧内核、状态双缓冲与窗口"
	@echo 'make run-sg KERNEL=sunset ARGS="--fb 160x100 --warps 8 --view"  绘制 SG 落日'
	@echo 'make run-sg KERNEL=weave ARGS="--fb 96x64 --view"        用矩阵变换绘制编织纹理'
	@echo 'make bench-sg-matmul ARGS="--m 128 --n 128 --k 128 --compare"  校验 SG 分块矩阵乘法并比较周期'
	@echo "make clean"
	@echo
	@echo "所有目标都可用 ARGS 透传统一选项(--image/--warps/--param/--check/--json ...), 见 sw/frontend/README.md"

## make run [KERNEL=matmul] [ARGS="--log run.log --trace"]
## KERNEL 只是 --image 的糖(旧写法); 新写法统一用 ARGS="--image ..."。
run: $(BUILD)/simulator images
	$(BUILD)/simulator $(if $(KERNEL),--image $(KERNEL)) $(ARGS)

## make debug KERNEL=matmul  → 直接进单步调试
debug dbg: $(BUILD)/simulator images
	$(BUILD)/simulator $(if $(KERNEL),--image $(KERNEL)) --debug $(ARGS)

## ======================================================================
anim: $(BUILD)/anim $(BUILD)/anim.bin
	$(BUILD)/anim --image $(BUILD)/anim.bin $(DEMO_ARGS)

cube: $(BUILD)/cube
	$(BUILD)/cube $(DEMO_ARGS)

pyramid: $(BUILD)/pyramid
	$(BUILD)/pyramid $(DEMO_ARGS)

blocks: $(BUILD)/blocks
	$(BUILD)/blocks $(DEMO_ARGS)

split: $(BUILD)/split
	$(BUILD)/split $(DEMO_ARGS)

## 纯 2D 引擎 demo: 不加载内核, 一帧只有 2D 命令(SET_REG/FILL/BLIT/FLUSH)
gfx2d: $(BUILD)/gfx2d
	$(BUILD)/gfx2d $(DEMO_ARGS)

## make demo → 只编译(不运行), 便于单独调
demo: $(DEMO_BINS)
## ======================================================================

## make check → 全部内核 + 2D 清单用例; 退出码非 0 即失败
check: $(BUILD)/simulator $(IMAGES)
	@fail=0; for k in clear gouraud abs anim matmul; do \
		printf '%-10s ' $$k; \
		if $(BUILD)/simulator --image $$k --quiet >$(BUILD)/$$k.log 2>&1; then \
			echo "校验通过"; \
		else \
			echo "✗ 失败(退出码 $$?), 详见 $(BUILD)/$$k.log"; fail=1; \
		fi; \
	done; \
	printf '%-10s ' gfx2d_ops; \
	if $(BUILD)/simulator --manifest ../../sw/tests/gfx2d_ops/gfx2d_ops.kmeta --quiet \
	        >$(BUILD)/gfx2d_ops.log 2>&1; then echo "清单用例通过"; \
	else echo "✗ 失败(退出码 $$?), 详见 $(BUILD)/gfx2d_ops.log"; fail=1; fi; \
	printf '%-10s ' hybrid; \
	if $(BUILD)/simulator --manifest ../../sw/tests/hybrid_frame/hybrid_frame.kmeta --quiet \
	        >$(BUILD)/hybrid_frame.log 2>&1; then echo "混合帧通过"; \
	else echo "✗ 失败(退出码 $$?), 详见 $(BUILD)/hybrid_frame.log"; fail=1; fi; \
	echo; if [ $$fail -eq 0 ]; then echo "全部通过"; else echo "有失败"; exit 1; fi

## make check-cli → 逐个选项跑真实二进制(共用 sw/frontend/tests/cli_matrix.py)
check-cli: $(BUILD)/simulator $(IMAGES)
	@python3 ../../sw/frontend/tests/cli_matrix.py --bin $(BUILD)/simulator --backend simu

## make test → 回归测试: 文档一致性 + ISA 表三方对照 + ISA §2.6 错误路径 + 运行模式 + 动画 demo
$(BUILD)/test_collectives: tests/collectives.cpp $(BUILD)/libsimu.a
	$(CXX) $(CXXFLAGS) $^ -o $@ $(LDLIBS)

test: $(BUILD)/simulator $(BUILD)/anim $(IMAGES) test-tinygpt $(BUILD)/test_collectives check-sg
	$(BUILD)/test_collectives
	$(MAKE) check-config
	python3 tests/doc_consistency_check.py
	python3 tests/isa_ref_check.py
	python3 tests/stack_model_check.py
	python3 tests/run_tests.py

.PHONY: test-tinygpt
test-tinygpt: $(BUILD)/test_tinygpt
	python3 ../../sw/ai/fixtures.py $< $(BUILD)/tinygpt
	python3 ../../tb/tests/transformer/check_reference.py $(BUILD)/tinygpt

$(BUILD)/test_tinygpt: $(OBJDIR)/test_tinygpt.o $(OBJDIR)/tinygpt.o $(BUILD)/libsimu.a
	$(CXX) $^ -o $@ $(LDLIBS)

$(OBJDIR)/test_tinygpt.o: ../../tb/tests/transformer/test_tinygpt.cpp $(GPU_HEADER) $(CONFIG_HEADER) | $(OBJDIR)
	$(CXX) $(CXXFLAGS) $(DEPFLAGS) -c $< -o $@

$(OBJDIR)/tinygpt.o: ../../sw/ai/tinygpt.cpp | $(OBJDIR)
	$(CXX) $(CXXFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD)/tinygpt-run: $(OBJDIR)/ai_runner.o $(OBJDIR)/tinygpt.o $(BUILD)/libsimu.a
	$(CXX) $^ -o $@ $(LDLIBS)

$(OBJDIR)/ai_runner.o: ../../sw/ai/runner.cpp $(GPU_HEADER) $(CONFIG_HEADER) | $(OBJDIR)
	$(CXX) $(CXXFLAGS) $(DEPFLAGS) -c $< -o $@

images: $(IMAGES)

## SG 示例单独放在 build/sg，保留同名手写内核用于对照。
SG_SRCS := $(wildcard ../../sw/sg/*.sg)
SG_BINS := $(patsubst ../../sw/sg/%.sg,$(BUILD)/sg/%.bin,$(SG_SRCS))
SG_COMPILER := ../../sw/compiler.py ../../sw/sg_parser.py ../../sw/sg_module.py ../../sw/sg_vectors.py ../../sw/sg_types.py
-include $(SG_BINS:.bin=.d)

sg: $(SG_BINS) $(SG_BINS:.bin=.S)

$(BUILD)/sg/%.bin $(BUILD)/sg/%.S: ../../sw/sg/%.sg $(SG_COMPILER) $(ASM) $(GPU_DEFINES) $(GPU_GENERATOR) | $(BUILD)
	python3 ../../sw/compiler.py $< -o $(BUILD)/sg/$*.S --image $(BUILD)/sg/$*.bin --depfile $(BUILD)/sg/$*.d

.PHONY: run-sg check-sg bench-sg-matmul
# SG 图形示例的默认预览尺寸与 RTL 一致。
SG_FB = $(if $(filter sunset weave life ripple,$(KERNEL)),$(if $(filter --fb --fb=%,$(ARGS)),,--fb 64x40))
run-sg: $(BUILD)/simulator $(BUILD)/sg/$(KERNEL).bin
	$(BUILD)/simulator --image $(BUILD)/sg/$(KERNEL).bin $(SG_FB) $(ARGS)

check-sg: $(BUILD)/simulator $(BUILD)/sg_frame sg
	SG_BUILD=$(abspath $(BUILD)) python3 ../../sw/tests/test_sg.py

bench-sg-matmul: $(BUILD)/simulator
	python3 ../../sw/tests/bench_sg_matmul.py --exe $< $(ARGS)

$(BUILD)/%.bin: ../../sw/kernels/%.S $(ASM) $(GPU_DEFINES) $(GPU_GENERATOR) | $(BUILD)
	python3 $(ASM) $< --format image -o $@

$(BUILD)/libsimu.a: $(LIB_OBJS)
	ar rcs $@ $^

$(BUILD)/simulator: $(OBJDIR)/src/main.o $(BUILD)/libsimu.a
	$(CXX) $^ -o $@ $(LDLIBS)

# 通用 demo 规则: sw/demo/<name>.cpp → build/<name>(链接 libsimu.a)。
# 目标文件单独成规则, 这样 demo.hpp / 驱动头文件改动也会触发重编(.d 依赖才生效)。
$(OBJDIR)/demo_%.o: ../../sw/demo/%.cpp $(GPU_HEADER) $(CONFIG_HEADER) | $(OBJDIR)
	$(CXX) $(CXXFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD)/%: $(OBJDIR)/demo_%.o $(BUILD)/libsimu.a
	$(CXX) $^ -o $@ $(LDLIBS)

$(OBJDIR)/%.o: %.cpp $(GPU_HEADER) $(CONFIG_HEADER)
	@mkdir -p $(dir $@)
	$(CXX) $(CXXFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD) $(OBJDIR):
	mkdir -p $@

clean:
	rm -rf $(BUILD)

# 头文件依赖(由 -MMD 生成): 放在最后, 首次构建时文件还不存在 ⇒ 用 wildcard + -include 宽容处理
-include $(wildcard $(OBJDIR)/*.d) $(wildcard $(OBJDIR)/*/*.d)
