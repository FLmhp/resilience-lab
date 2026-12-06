# T02 periodic services built from the fixed native workload sources.

SERVICES := rl-sensor rl-fusion rl-control rl-cpuload rl-supervisor rl-gateway
COMMON_HEADERS := target/common/baseline.hpp target/common/ipc.hpp
COMMON_HEADERS += target/common/timing.hpp target/common/telemetry.hpp
COMMON_HEADERS += target/common/extended.hpp
COMMON_HEADERS += target/workloads/fallback.hpp
WORKLOAD_HEADERS := $(COMMON_HEADERS) target/workloads/workload_common.hpp

$(BUILD_DIR)/rl-%: target/workloads/%.cpp $(WORKLOAD_HEADERS)
	"$(CXX)" $(CXX_MODE) $(VARIANT) $(WARN) -std=gnu++17 "$<" -o "$@"

$(BUILD_DIR)/rl-supervisor: target/supervisor/main.cpp $(COMMON_HEADERS)
	"$(CXX)" $(CXX_MODE) $(VARIANT) $(WARN) -std=gnu++17 "$<" -lcrypto -o "$@"

# T06 local Gateway; shares the frozen validator and SDK OpenSSL only.
GATEWAY_SOURCES := target/gateway/main.cpp target/common/contracts.cpp
GATEWAY_HEADERS := target/common/contracts.hpp target/common/timing.hpp
GATEWAY_HEADERS += target/vendor/nlohmann/json.hpp

$(BUILD_DIR)/rl-gateway: $(GATEWAY_SOURCES) $(GATEWAY_HEADERS)
	"$(CXX)" $(CXX_MODE) $(VARIANT) $(WARN) -std=gnu++17 -I target -I target/common -I target/vendor $(GATEWAY_SOURCES) -lsocket -lcrypto -o "$@"

# T03 fixed contract verifier; uses the vendored nlohmann header and SDK OpenSSL.
CONTRACT := rl-contract-check
CONTRACT_SOURCES := target/contracts/main.cpp target/common/contracts.cpp
CONTRACT_HEADERS := target/common/contracts.hpp target/vendor/nlohmann/json.hpp

$(BUILD_DIR)/$(CONTRACT): $(CONTRACT_SOURCES) $(CONTRACT_HEADERS)
	"$(CXX)" $(CXX_MODE) $(VARIANT) $(WARN) -std=gnu++17 -I target -I target/common -I target/vendor $(CONTRACT_SOURCES) -lcrypto -o "$@"
