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
CHAR_DELAY_MS ?= 25
INFER_FLAGS = --model "$(MODEL)" --backend "$(BACKEND)" $(if $(TOKENS),--tokens "$(TOKENS)") \
              $(if $(filter 1,$(STREAM)),--stream --char-delay-ms "$(CHAR_DELAY_MS)")
RTL_BUILD := build/ai
RTL_BIN := $(RTL)/$(RTL_BUILD)/run_sim
export CCACHE_DIR ?= $(abspath build/ccache)
export CCACHE_TEMPDIR ?= $(abspath build/ccache-tmp)

.PHONY: help setup setup-infer fetch prepare train export check-qkv check-rtl check-rtl-debug
help:
	@echo 'Use setup-infer for dependencies, infer for greedy text, story for sampling, sim or rtl to build.'
	@echo 'Stream text without build or device logs with make -s story BACKEND=rtl STREAM=1 TOKENS=8'
	@echo 'Use test-sm or check-sm-rtl-debug without trained weights. See README.md.'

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
# Every shared region is warp-private. No barrier or single-SM requirement.
build/sm.bin: sm/tinygpt.S Makefile sm/exp.inc sm/sum8.inc ../assembly.py ../gpu_config.py ../../hw/rtl/defines.vh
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
	$(MAKE) -C $(RTL) all BUILD=$(RTL_BUILD) TRACE=off THREADS=2 OPT_FAST=-O3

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
	$(PYTHON) infer.py --no-build --fixture --verify --model $(SIM)/build/tinygpt/debug --backend rtl

check-sm-rtl: rtl
	$(PYTHON) infer.py --no-build --fixture --verify --backend rtl --model "$(MODEL)"

test-sm: check-sm-debug
	$(PYTHON) ../../tb/tests/transformer/test_sm.py

test-prompt: sim
	$(PYTHON) ../../tb/tests/transformer/test_prompt.py "$(MODEL)"

.PHONY: bench-attention bench-ops
PRESET ?= debug
bench-attention bench-ops: rtl
	$(MAKE) -C $(SIM) test-tinygpt
	$(PYTHON) bench_attention.py --preset $(PRESET) $(if $(filter bench-ops,$@),--operators)

check-sm: sim
	@set -e; for name in prompt0 prompt1 prompt2; do \
	    $(PYTHON) infer.py --no-build --fixture --verify --model "$(RUN)/$$name"; \
	done
