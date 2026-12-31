ROOT := $(abspath ../../..)
BUILD := $(ROOT)/fpga/build/navigator7020
CROSS ?= arm-none-eabi-
ARM_CC ?= $(CROSS)gcc
ARM_LD ?= $(CROSS)ld
CFLAGS := -std=c11 -Wall -Wextra -Werror -mcpu=cortex-a9 -marm -mfloat-abi=soft -ffreestanding -fno-builtin -Os
.PHONY: all plan
all: $(BUILD)/tiny.elf $(BUILD)/pack

$(BUILD):
	mkdir -p $@

$(BUILD)/main.o: main.c run.h | $(BUILD)
	$(ARM_CC) $(CFLAGS) -c $< -o $@

$(BUILD)/tiny.elf: $(BUILD)/main.o
	$(ARM_LD) -Ttext=0x00100000 -e _start $< -o $@

$(BUILD)/pack: pack.cpp plan.hpp $(ROOT)/sw/ai/tinygpt.cpp $(wildcard $(ROOT)/sw/ai/*.hpp $(ROOT)/sw/driver/*.h $(ROOT)/sw/api/*.h) $(ROOT)/sw/generated/gpu_config.h | $(BUILD)
	$(CXX) -std=c++17 -O2 -ffp-contract=off -I$(ROOT)/sw $(filter %.cpp,$^) -o $@

plan: $(BUILD)/pack
	$< "$(REQUEST)" "$(BUILD)/plan.bin"

.PHONY: uart
uart: $(BUILD)/tiny_uart.elf

$(BUILD)/tiny_uart.elf: main.c run.h | $(BUILD)
	$(ARM_CC) $(CFLAGS) -DUART_PLAN -c $< -o $(BUILD)/uart.o
	$(ARM_LD) -Ttext=0x00100000 -e _start $(BUILD)/uart.o -o $@

.PHONY: kernel kernel-pack chat-hdmi
chat-hdmi: $(BUILD)/pack $(BUILD)/chat.bin kernel-pack

$(BUILD)/chat.bin: ../video/chat.S $(ROOT)/sw/assembly.py $(ROOT)/sw/generated/gpu_config.h | $(BUILD)
	python3 $(ROOT)/sw/assembly.py $< --single-sm --format image -o $@

kernel: kernel-pack $(BUILD)/kernel.elf
kernel-pack: $(BUILD)/kernel-pack

$(BUILD)/kernel-pack: kernel.cpp plan.hpp $(wildcard $(ROOT)/sw/driver/*.h $(ROOT)/sw/api/*.h) $(ROOT)/sw/generated/gpu_config.h | $(BUILD)
	$(CXX) -std=c++17 -O2 -Wall -Wextra -I$(ROOT)/sw $< -o $@

$(BUILD)/kernel.elf: main.c run.h | $(BUILD)
	$(ARM_CC) $(CFLAGS) -DUART_PLAN -DKERNEL_PLAN -c $< -o $(BUILD)/kernel.o
	$(ARM_LD) -Ttext=0x00100000 -e _start $(BUILD)/kernel.o -o $@
