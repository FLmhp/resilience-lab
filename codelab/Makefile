# Codelab-only build. Mirrors target/Makefile and target/sdv.mk: the same
# QNX_HOST qcc/q++ driver, the same gcc_ntox86_64 variant, and no SDK content
# is vendored here.
#
# Run from the repository root in the same CMD process that initialized the
# QNX SDP:
#   cmd /d /v:off /c "call <SDP>\qnxsdp-env.bat && make -f codelab\Makefile BUILD_DIR=codelab/build CXX_DRIVER=q++.exe"

CC := $(QNX_HOST)/usr/bin/qcc.exe
CXX_DRIVER ?= q++.exe
CXX := $(QNX_HOST)/usr/bin/$(CXX_DRIVER)
CXX_MODE ?=
VARIANT := -Vgcc_ntox86_64
WARN := -Wall -Wextra
BUILD_DIR ?= codelab/build

.DEFAULT_GOAL := all

.PHONY: all clean
all: $(BUILD_DIR)/codelab-server $(BUILD_DIR)/codelab-client

$(BUILD_DIR):
	@if not exist "$(BUILD_DIR)" mkdir "$(BUILD_DIR)"

$(BUILD_DIR)/codelab-%: codelab/%.cpp codelab/common.hpp | $(BUILD_DIR)
	"$(CXX)" $(CXX_MODE) $(VARIANT) $(WARN) -std=gnu++17 "$<" -o "$@"

clean:
	@if exist "$(BUILD_DIR)" rmdir /s /q "$(BUILD_DIR)"
