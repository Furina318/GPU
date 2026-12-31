PART ?= xc7z020clg400-1
VIVADO ?= vivado
ROOT := $(abspath ../..)
BUILD := $(CURDIR)/build/$(PART)
LOCK := $(ROOT)/fpga/build/synth.lock
.PHONY: gemm gemm-ref compare
gemm gemm-ref:
	mkdir -p "$(BUILD)/$@" "$(dir $(LOCK))"
	cd "$(BUILD)/$@" && flock "$(LOCK)" "$(VIVADO)" -mode batch -source "$(CURDIR)/gemm.tcl" -tclargs "$(PART)" "$(if $(filter gemm,$@),tiny,ref)"

compare:
	$(MAKE) gemm
	$(MAKE) gemm-ref

.PHONY: lint synth test
lint:
	verilator --lint-only -Wall --top-module tiny_gpu -DTINY_GEMM \
	    -I../rtl -I../rtl/fpu -f sources.f

synth:
	mkdir -p "$(BUILD)/gpu" "$(dir $(LOCK))"
	cd "$(BUILD)/gpu" && flock "$(LOCK)" "$(VIVADO)" -mode batch -source "$(CURDIR)/synth.tcl" -tclargs "$(PART)"

test:
	python3 "$(ROOT)/tb/run.py" --werror --dut tiny_gemm --dut tiny_fpu --dut tiny_mdu --dut tiny_core --dut tiny_wcb --dut tiny_arb --dut tiny_gpu --dut tiny_zynq

.PHONY: report
REPORTS = $(foreach top,gemm-ref gemm gpu,$(wildcard $(BUILD)/$(top)/utilization.rpt))
report:
	@test -n "$(strip $(REPORTS))" || { echo "Run make synth or make compare first"; exit 1; }
	@awk -F'|' 'BEGIN { printf "%-12s %9s %9s %9s %9s %9s  %s\n","Top","LUT","LUT %","FF","BRAM","DSP","Report date" } \
	    FNR==1 { n=split(FILENAME, path, "/"); name=path[n-1] } \
	    /^\| Date / { date=$$2; sub(/^ +Date +: /,"",date) } \
	    /^\| Slice LUTs/ { lut=$$3; pct=$$7 } \
	    /^\| Slice Registers / { ff=$$3 } \
	    /^\| Block RAM Tile / { bram=$$3 } \
	    /^\| DSPs / { printf "%-12s %9d %9.2f %9d %9g %9d  %s\n",name,lut,pct,ff,bram,$$3,date }' \
	    $(REPORTS)
	@if test -f "$(BUILD)/gpu/utilization.rpt"; then \
	    for src in sources.f synth.tcl ../../fpga/clock.xdc $$(cat sources.f); do \
	        if test "$$src" -nt "$(BUILD)/gpu/utilization.rpt"; then \
	            echo "GPU report predates $$src. Run make synth to refresh it."; break; \
	        fi; \
	    done; \
	fi

.PHONY: lint-zynq
lint-zynq:
	verilator --lint-only -Wall --top-module tiny_zynq -DTINY_GEMM \
	    -I../rtl -I../rtl/fpu -f sources.f ../../fpga/zynq/tiny_window.v ../../fpga/zynq/tiny_zynq.v

.PHONY: tinygpt
TINY_SIM := $(CURDIR)/build/tinygpt
tinygpt:
	mkdir -p "$(TINY_SIM)"
	CCACHE_DIR="$(TINY_SIM)/ccache" CCACHE_TEMPDIR="$(TINY_SIM)/tmp" \
	verilator --cc --exe --build -j 4 --assert --top-module tiny_gpu_wrap \
	    -DTINY_ZYNQ_TEST -DTINY_GEMM -I../rtl -I../rtl/fpu -f sources.f \
	    ../../fpga/zynq/tiny_window.v ../../fpga/zynq/tiny_zynq.v \
	    ../../tb/harness/rtl/axi_ram_dual.sv ../../tb/harness/rtl/tiny_gpu_wrap.sv \
	    --Mdir "$(TINY_SIM)" -CFLAGS "-std=c++17 -I$(ROOT)/sw -ffp-contract=off" \
	    "$(ROOT)/tb/harness/tinygpt_zynq.cpp" "$(ROOT)/sw/ai/tinygpt.cpp" -o tinygpt-zynq
