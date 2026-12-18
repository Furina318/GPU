# Shared interface for both simulation backends. Include after the default goal.
GPU_DEFINES := $(ROOT)/hw/rtl/defines.vh
GPU_GENERATOR := $(ROOT)/sw/gpu_config.py
GPU_HEADER := $(ROOT)/sw/generated/gpu_config.h

$(GPU_HEADER): $(GPU_DEFINES) $(GPU_GENERATOR)
	python3 $(GPU_GENERATOR)

.PHONY: check-config
check-config:
	python3 $(GPU_GENERATOR) --check
	python3 $(ROOT)/sw/tests/test_gpu_config.py
