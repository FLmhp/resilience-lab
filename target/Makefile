CC := $(QNX_HOST)/usr/bin/qcc.exe
CXX := $(QNX_HOST)/usr/bin/$(CXX_DRIVER)
VARIANT := -Vgcc_ntox86_64
WARN := -Wall -Wextra
C_PROBES := hello_qnx ipc_probe timing_probe priority_probe

.DEFAULT_GOAL := all

include target/sdv.mk

.PHONY: all
all: $(addprefix $(BUILD_DIR)/,$(C_PROBES) cpp17_probe) $(addprefix $(BUILD_DIR)/,$(SERVICES) $(CONTRACT))

$(BUILD_DIR)/%: target/probes/%.c
	"$(CC)" $(VARIANT) $(WARN) -std=gnu17 "$<" -o "$@"

$(BUILD_DIR)/cpp17_probe: target/probes/cpp17_probe.cpp
	"$(CXX)" $(CXX_MODE) $(VARIANT) $(WARN) -std=c++17 "$<" -o "$@"
