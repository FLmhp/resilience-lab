#pragma once

// Fixed node layout, sample-record width and devctl contract for the optional
// ResilienceLab virtual sensor resource manager.  QNX-only: this header is
// compiled with the QNX 8.0 cross toolchain, never by the host test suite.

#include <devctl.h>

#include <cstddef>
#include <cstdint>

namespace rl::resmgr {

inline constexpr char kDirectoryPath[] = "/dev/resiliencelab";
inline constexpr char kDataPath[] = "/dev/resiliencelab/sensor0";
inline constexpr char kControlPath[] = "/dev/resiliencelab/sensor0.ctl";

// Fixed-width text record, exactly kRecordSize bytes including the newline:
//   seq=%012llu ts_ns=%019llu speed_mm_s=%+08d status=%-7s\n
// Field offsets: seq 0, ts_ns 17, speed_mm_s 43, status 63, newline 77.
inline constexpr std::size_t kRecordSize = 78;

inline constexpr std::size_t kMaxControlBytes = 64;
inline constexpr unsigned kMaxFaultSeconds = 30;
inline constexpr int kDefaultLifetimeSeconds = 60;
inline constexpr int kHardMaxLifetimeSeconds = 300;
inline constexpr unsigned kMaxReadCount = 1000;

enum class FaultMode : std::uint32_t {
    None = 0,
    Stale = 1,
    Invalid = 2,
    Anomaly = 3,
};

// Reply payload for DCMD_RL_SENSOR_STATUS.  Natural alignment on the target
// gives 32 bytes; the static assert below is part of the compile contract.
struct SensorStatus {
    std::uint64_t seq;
    std::uint64_t ts_ns;
    std::int32_t speed_mm_s;
    std::uint32_t mode;
    std::uint32_t remaining_ms;
    std::uint32_t reserved;
};

static_assert(sizeof(SensorStatus) == 32, "SensorStatus must stay fixed width");

}  // namespace rl::resmgr

// Project-owned devctl in the recommended misc class.  Documented in
// docs/RESOURCE_MANAGER.md; the direction is device-to-client.
#define DCMD_RL_SENSOR_STATUS \
    __DIOF(_DCMD_MISC, 0x42, ::rl::resmgr::SensorStatus)
