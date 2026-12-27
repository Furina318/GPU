# Keep the RTL target list in sim/run-sim so both help entries stay in sync.
.PHONY: help
help:
	@$(MAKE) --no-print-directory -C sim/run-sim help HELP_FROM_ROOT=1
