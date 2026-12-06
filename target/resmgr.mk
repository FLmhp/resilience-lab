# Optional QNX virtual-sensor resource manager.  Never part of target/Makefile
# or the default manifest; build explicitly with RL_BUILD_RESMGR=1 (or
# make -f target/resmgr.mk) into an isolated BUILD_DIR.

BUILD_DIR ?= artifacts/env/resmgr-local
CXX_DRIVER ?= q++.exe
CXX_MODE ?=
CXX := $(QNX_HOST)/usr/bin/$(CXX_DRIVER)
VARIANT ?= -Vgcc_ntox86_64
WARN ?= -Wall -Wextra

RESMGR := rl-sensor-resmgr
RESMGR_SOURCES := target/resmgr/main.cpp
RESMGR_HEADERS := target/resmgr/protocol.hpp target/resmgr/sensor_state.hpp

.DEFAULT_GOAL := all

.PHONY: all
all: $(BUILD_DIR)/$(RESMGR)

$(BUILD_DIR)/$(RESMGR): $(RESMGR_SOURCES) $(RESMGR_HEADERS)
	"$(CXX)" $(CXX_MODE) $(VARIANT) $(WARN) -std=gnu++17 "$<" -o "$@"
