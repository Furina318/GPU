VIVADO ?= vivado
PART ?= xc7z020clg400-1
GEMM ?= 1
OUT := build/$(PART)/gemm$(GEMM)
ZYNQ_OUT := $(CURDIR)/build/zynq

.PHONY: synth synth-both report
synth:
	@case "$(GEMM)" in 0|1) ;; *) echo "GEMM must be 0 or 1" >&2; exit 2 ;; esac
	mkdir -p "$(OUT)"
	cd "$(OUT)" && flock "$(CURDIR)/build/synth.lock" "$(VIVADO)" -mode batch -source "$(CURDIR)/synth.tcl" -tclargs "$(PART)" "$(GEMM)"

synth-both:
	$(MAKE) synth GEMM=0
	$(MAKE) synth GEMM=1

# Read saved results without starting Vivado.
.PHONY: zynq-report zynq-routed-report
report: UTIL = $(OUT)/utilization.rpt
zynq-report: UTIL = $(ZYNQ_OUT)/utilization.rpt
zynq-report: TIMING = $(ZYNQ_OUT)/timing_synth.rpt
zynq-routed-report: UTIL = $(ZYNQ_OUT)/utilization_routed.rpt
zynq-routed-report: TIMING = $(ZYNQ_OUT)/timing_routed.rpt
report zynq-report zynq-routed-report:
	@awk -F'|' 'BEGIN {printf "%-22s %9s %9s %9s\n", "$(if $(filter report,$@),GEMM=$(GEMM),$@)", "Used", "Available", "Util%" } \
	    /^\| +(Slice LUTs|LUT as Memory|Slice Registers|Block RAM Tile|DSPs )/ { \
	        gsub(/^ +|[ *]+$$/, "", $$2); if (!seen[$$2]++) printf "%-22s %9g %9g %8.2f%%\n", $$2, $$3, $$6, $$7 \
	    }' "$(UTIL)"
	@if test -n "$(TIMING)"; then \
	    awk '/^\| (Date |Design State )/ {print} \
	         /WNS\(ns\).*WHS\(ns\)/ {getline; getline; \
	             printf "WNS %s ns   TNS %s ns   WHS %s ns   THS %s ns\n", $$1, $$2, $$5, $$6; exit}' "$(TIMING)"; \
	fi

# Create the PS7 project explicitly. The following steps reopen its saved
# project/checkpoint, so that a failed step can be retried independently.
.PHONY: zynq-project zynq-synth zynq-route
zynq-project zynq-synth zynq-route:
	mkdir -p "$(ZYNQ_OUT)"
	cd "$(ZYNQ_OUT)" && flock "$(CURDIR)/build/synth.lock" "$(VIVADO)" -mode batch \
	    -source "$(CURDIR)/zynq/$(if $(filter zynq-project,$@),create,$(patsubst zynq-%,%,$@)).tcl" -tclargs "$(PART)"

# Standalone PS initialization and a PL image for the Navigator 7020.
NAV_OUT := $(CURDIR)/build/navigator7020
.PHONY: navigator-project navigator-bit
navigator-project:
	mkdir -p "$(NAV_OUT)"
	cd "$(NAV_OUT)" && flock "$(CURDIR)/build/synth.lock" "$(VIVADO)" -mode batch \
	    -source "$(CURDIR)/zynq/create.tcl" -tclargs "$(PART)" navigator7020

navigator-bit:
	mkdir -p "$(NAV_OUT)"
	cd "$(NAV_OUT)" && flock "$(CURDIR)/build/synth.lock" "$(VIVADO)" -mode batch \
	    -source "$(CURDIR)/zynq/bit.tcl" -tclargs "$(ZYNQ_OUT)/system_routed.dcp"
