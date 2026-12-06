#pragma once

/*
 * Supervisor <-> workload wire records.
 *
 * Each workload reads exactly one Registration from stdin, writes exactly
 * one Ready on fd 3 after setup, and writes exactly one Summary on fd 3
 * after its evidence.  All fields are fixed-width native-endian values
 * shared by processes on the same target.
 *
 * T04 adds the failure-mode fields to Registration (still one fixed record)
 * and reserves fd 4 for framed telemetry and fd 5 for supervisor notices.
 * In the T02 baseline preset mode is 0; telemetry and notices stay unused
 * and the T02 wire behaviour is unchanged.
 */

#include <cstdint>

namespace rl {

inline constexpr int kReportFd = 3;
inline constexpr int kTelemetryFd = 4;
inline constexpr int kNoticeFd = 5;

/* Registration.reserved feature flags (zero in the T02 baseline). */
inline constexpr int32_t kRegistrationHeartbeat = 1;
inline constexpr int32_t kRegistrationDelayControl = 2;

inline constexpr int32_t kModeBaseline = 0;
inline constexpr int32_t kModeProtected = 1;
inline constexpr int32_t kModeUnprotected = 2;

struct Registration {
    int64_t t0_ns;          /* absolute CLOCK_MONOTONIC start, supervisor only */
    int32_t upstream_pid;   /* service this workload calls, 0 if none */
    int32_t downstream_pid; /* service that calls this workload, 0 if none */
    int32_t supervisor_chid;/* health-pulse channel, 0 when unused */
    int32_t mode;           /* kModeBaseline / kModeProtected / kModeUnprotected */
    int32_t generation;     /* this process instance's generation */
    int32_t reserved;       /* zero */
    char target_boot_id[40];/* lowercase boot UUID + NUL, empty in baseline */
};

struct Ready {
    int32_t error; /* 0 = ready, otherwise positive QNX errno */
};

struct Summary {
    uint32_t completed;
    uint32_t skipped;
    uint32_t rpc_ok;
    uint32_t valid;
    uint32_t degraded;
    uint32_t misses;
    int32_t requested_priority;
    int32_t policy;
    int32_t priority;
    int32_t sched_error;
};

/*
 * Supervisor -> workload notice: the trusted launcher tells a live Control
 * which Fusion generation/PID it may connect to.  Only the supervisor writes
 * this pipe; workloads never accept a PID from any other source.
 *
 * fusion-delay reuses the same fixed record: DelayWindow arms the delay
 * window in the registered Fusion generation and tells Control that this run
 * has no restart, DelayCleared announces the real clear instant.  The
 * run_token is an FNV-1a hash of the canonical run id and binds the notice to
 * this run.
 */
enum class NoticeType : uint32_t {
    Endpoint = 1,
    DelayWindow = 2,
    DelayCleared = 3,
};

struct SupervisionNotice {
    uint32_t type;
    uint32_t service;
    uint32_t generation;
    int32_t pid;
    uint64_t run_token;
    int32_t delay_ms;
    int32_t hold_ms;
};

/* Fusion -> supervisor acknowledgement of the delay-window state changes,
 * delivered as fixed pulses on the registered supervisor channel.  The pulse
 * codes live in ipc.hpp next to the heartbeat code. */

inline uint64_t run_token_for(const char* uuid) {
    uint64_t hash = 1469598103934665603ULL;
    if (uuid == nullptr) {
        return 0;
    }
    for (int index = 0; index < 36 && uuid[index] != '\0'; ++index) {
        hash ^= static_cast<unsigned char>(uuid[index]);
        hash *= 1099511628211ULL;
    }
    return hash;
}

static_assert(sizeof(Registration) == 72, "Registration must stay fixed width");
static_assert(sizeof(Ready) == 4, "Ready must stay fixed width");
static_assert(sizeof(Summary) == 40, "Summary must stay fixed width");
static_assert(sizeof(SupervisionNotice) == 32,
              "SupervisionNotice must stay fixed width");
static_assert(kTelemetryFd != kReportFd && kNoticeFd != kTelemetryFd &&
                  kNoticeFd != kReportFd,
              "report/telemetry/notice descriptors are distinct");

}  // namespace rl
