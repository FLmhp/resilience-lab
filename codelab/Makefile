# Codelab-only build. Mirrors target/Makefile and target/sdv.mk: the same
# QNX_HOST qcc/q++ driver, the same gcc_ntox86_64 variant, and no SDK content
# is vendored here.
#
# Run from the repository root in the same CMD process that initialized the
# QNX SDP. Create the output directory first (the project runner does the
# same; the directory is not a make rule because make runs recipes in sh):
#   cmd /d /v:off /c "call <SDP>\qnxsdp-env.bat && mkdir codelab\build && make -f codelab/Makefile BUILD_DIR=codelab/build CXX_DRIVER=q++.exe"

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

$(BUILD_DIR)/codelab-%: codelab/%.cpp codelab/common.hpp
	"$(CXX)" $(CXX_MODE) $(VARIANT) $(WARN) -std=gnu++17 "$<" -o "$@"

clean:
	-rm -f "$(BUILD_DIR)/codelab-server" "$(BUILD_DIR)/codelab-client"
