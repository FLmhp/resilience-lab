# Optional HAM recovery backend.  Never part of target/Makefile, the default
# build, the manifest or the release file set; build explicitly into an
# isolated BUILD_DIR:
#
#   call qnxsdp-env.bat
#   make -f target/ham.mk BUILD_DIR=artifacts/ham/<id>

BUILD_DIR ?= artifacts/ham/local
CXX_DRIVER ?= q++.exe
CXX_MODE ?=
CXX := $(QNX_HOST)/usr/bin/$(CXX_DRIVER)
VARIANT ?= -Vgcc_ntox86_64
WARN ?= -Wall -Wextra

HAM := rl-ham
PROBE := rl-hamprobe
HAM_SOURCES := target/ham/main.cpp
PROBE_SOURCES := target/ham/probe.cpp

.DEFAULT_GOAL := all

.PHONY: all
all: $(BUILD_DIR)/$(HAM) $(BUILD_DIR)/$(PROBE)

$(BUILD_DIR):
	"$(QNX_HOST)/usr/bin/mkdir.exe" -p "$(BUILD_DIR)"

$(BUILD_DIR)/$(HAM): $(HAM_SOURCES) | $(BUILD_DIR)
	"$(CXX)" $(CXX_MODE) $(VARIANT) $(WARN) -std=gnu++17 "$<" -lham -o "$@"

$(BUILD_DIR)/$(PROBE): $(PROBE_SOURCES) | $(BUILD_DIR)
	"$(CXX)" $(CXX_MODE) $(VARIANT) $(WARN) -std=gnu++17 "$<" -o "$@"
