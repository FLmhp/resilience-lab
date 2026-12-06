#pragma once

/*
 * P1 optional-workload wire extensions.
 *
 * The supervisor still sends exactly one fixed Registration record (see
 * baseline.hpp).  Two additional, per-worker fixed records are written on the
 * same registration pipe only when the matching Registration.reserved feature
 * bit is set:
 *
 *   kRegistrationCpuLoad     -> CpuLoadParams follows Registration
 *   kRegistrationSensorFault -> SensorFaultParams follows Registration
 *
 * No existing workload reads more than the Registration record, so the T02 /
 * T04 wire behaviour of Sensor, Fusion, Control and Supervisor is unchanged.
 * Both records are native-endian fixed-width values served by the supervisor
 * to its own children only.
 */

#include <cstdint>

namespace rl {

/* Registration.reserved feature bits.  Bits 0 and 1 are T04 flags. */
inline constexpr int32_t kRegistrationCpuLoad = 4;
inline constexpr int32_t kRegistrationSensorFault = 8;

/* ------------------------------------------------------------------ */
/* P1-01 bounded CPU load                                             */
/* ------------------------------------------------------------------ */

inline constexpr int32_t kCpuLoadMinPercent = 1;
inline constexpr int32_t kCpuLoadMaxPercent = 100;
/* "duration_ms (hard max e.g. 30000)" from the P1-01 contract. */
inline constexpr int64_t kCpuLoadMaxDurationNs = 30000000000LL;
inline constexpr int64_t kCpuLoadSliceNs = 10000000LL;
inline constexpr int64_t kCpuLoadSamplePeriodNs = 500000000LL;
/* The supervisor kills its own cpuload child if it is still alive this long
 * after the declared self-termination deadline. */
inline constexpr int64_t kCpuLoadKillGraceNs = 500000000LL;

/* ------------------------------------------------------------------ */
/* P1-02 virtual sensor fault injection                               */
/* ------------------------------------------------------------------ */

inline constexpr int64_t kSensorFaultMaxDurationNs = 5000000000LL;
/* Every submode window is at least this long so the 10 ms sensor cadence
 * produces enough samples for Control to detect and report the reason. */
inline constexpr int64_t kSensorFaultMinSegmentNs = 50000000LL;

enum class SensorFaultMode : uint32_t {
    StaleTimestamp = 1,
    InvalidStatus = 2,
    BoundedValueAnomaly = 3,
    DelayedUpdate = 4,
};

inline constexpr uint32_t kSensorFaultAllModes = 0x0fu;
inline constexpr uint32_t kSensorFaultMaxModes = 4;

inline constexpr const char* kCpuLoadFaultId = "load-1";
inline constexpr const char* kSensorFaultId = "sensor-1";

/* Registration.t0_ns is the absolute CLOCK_MONOTONIC load start. */
struct CpuLoadParams {
    int32_t intensity_percent;
    int32_t reserved;
    int64_t duration_ns;
};
static_assert(sizeof(CpuLoadParams) == 16,
              "CpuLoadParams must stay fixed width");

/* One bounded sensor fault program: the supervisor window is split into
 * equal sub-windows, one per set mode bit, in enum order. */
struct SensorFaultParams {
    uint32_t mode_mask;
    uint32_t reserved;
    int64_t start_ns;
    int64_t duration_ns;
};
static_assert(sizeof(SensorFaultParams) == 24,
              "SensorFaultParams must stay fixed width");

}  // namespace rl
