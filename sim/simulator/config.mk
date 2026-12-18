# Linux Kconfig tools install under scripts/kconfig or on PATH.
KCONFIG_CONF ?= $(firstword $(shell command -v kconfig-conf || command -v conf) \
    $(wildcard /usr/lib/linux-kbuild-*/scripts/kconfig/conf /usr/src/linux-headers-*/scripts/kconfig/conf))
KCONFIG_CONFIG ?= .config
CONFIG_DIR := $(abspath $(BUILD)/config)
CONFIG_INPUT := $(CONFIG_DIR)/last.config
CONFIG_HEADER := $(CONFIG_DIR)/include/generated/autoconf.h
KCONFIG_FILE := $(abspath Kconfig)
LOCAL_CONFIG := $(abspath $(KCONFIG_CONFIG))
CXXFLAGS += -I$(CONFIG_DIR)/include

# Keep Kconfig's auto.conf, dependency files and generated headers under build/.
run_conf = test -n "$(KCONFIG_CONF)" || { echo "Set KCONFIG_CONF to scripts/kconfig/conf (Linux headers or linux-kbuild)." >&2; exit 1; }; \
	mkdir -p "$(CONFIG_DIR)" && cd "$(CONFIG_DIR)" && \
	KCONFIG_CONFIG="$(LOCAL_CONFIG)" "$(KCONFIG_CONF)" $(1) "$(KCONFIG_FILE)"

.PHONY: config olddefconfig defconfig
config:
	@$(call run_conf,--oldaskconfig)
olddefconfig:
	@$(call run_conf,--olddefconfig)
defconfig:
	@$(call run_conf,--defconfig=/dev/null)

$(LOCAL_CONFIG): $(KCONFIG_FILE)
	@$(call run_conf,--olddefconfig)

# Track contents even when switching back to an older KCONFIG_CONFIG file.
.PHONY: FORCE
FORCE:
$(CONFIG_INPUT): $(LOCAL_CONFIG) FORCE
	@mkdir -p "$(CONFIG_DIR)"
	@cmp -s "$<" "$@" || cp "$<" "$@"

$(CONFIG_HEADER): $(CONFIG_INPUT) $(KCONFIG_FILE)
	@$(call run_conf,--syncconfig)
