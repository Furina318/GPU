# All corpus files, the isolated CPU environment and trained artifacts stay local.
PYTHON ?= python3
VENV := build/venv
PY := $(VENV)/bin/python
DATA ?= build/data
RUN ?= build/run
TRAIN_ARGS ?=
CASE ?= prompt0
SIM := ../../sim/simulator
RTL := ../../sim/run-sim

.PHONY: help setup fetch prepare train export check-qkv
help:
	@echo 'Run setup, fetch, prepare, train, export and check-qkv in order. See README.md.'

setup:
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install --no-cache-dir -r requirements-cpu.txt

fetch:
	$(PYTHON) fetch_stories.py $(DATA)

prepare:
	RAYON_NUM_THREADS=4 $(PY) prepare.py $(DATA)

train:
	$(PY) train.py $(DATA) $(RUN) $(TRAIN_ARGS)

export:
	$(MAKE) -C $(SIM) build/test_tinygpt
	$(PY) export.py $(DATA) $(RUN) $(SIM)/build/test_tinygpt

check-qkv:
	$(MAKE) -C $(SIM) build/simulator
	$(MAKE) -C $(RTL) all
	@mkdir -p $(RUN)/checks
	@set -e; for stage in decode prefill; do \
	    manifest=$(RUN)/$(CASE)/$$stage.kmeta; prefix=$(RUN)/checks/$(CASE)-$$stage; \
	    $(SIM)/build/simulator --manifest $$manifest --check --json $$prefix-simu.json; \
	    $(RTL)/build/run_sim --manifest $$manifest --check --max-cycles 5000000 \
	        --json $$prefix-rtl.json --perf-log $$prefix.log; \
	    grep 'AXI vs RTL:' $$prefix.log | tail -1 | grep -q 'AXI vs RTL: OK'; \
	done
