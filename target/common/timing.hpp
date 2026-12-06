#pragma once

/*
 * Shared monotonic-clock helpers and T02 timing constants.
 *
 * All workloads use one absolute CLOCK_MONOTONIC T0 supplied by the
 * supervisor.  cycle i is released at T0 + i * period; work is never
 * caught up after a missed release.
 */

#include <errno.h>
#include <time.h>

#include <cstdint>

namespace rl {

inline constexpr int64_t kDurationNs = 12000000000LL;
inline constexpr int64_t kPeriodNs = 10000000LL;
inline constexpr int64_t kFusionPeriodNs = 20000000LL;

/* Evidence is written only after the whole common window has closed and a
 * bounded tail has been allowed for in-flight RPCs. */
inline constexpr int64_t kEvidenceDelayNs = 50000000LL;

inline int64_t monotonic_ns() {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        return -1;
    }
    return static_cast<int64_t>(ts.tv_sec) * 1000000000LL +
           static_cast<int64_t>(ts.tv_nsec);
}

/*
 * Sleep until an absolute CLOCK_MONOTONIC deadline.  EINTR is retried with
 * the same deadline.  Returns 0 on success, otherwise a positive QNX errno.
 */
inline int sleep_until(int64_t deadline_ns) {
    struct timespec deadline;
    int rc;

    if (deadline_ns < 0) {
        return EINVAL;
    }
    deadline.tv_sec = static_cast<time_t>(deadline_ns / 1000000000LL);
    deadline.tv_nsec = static_cast<long>(deadline_ns % 1000000000LL);
    do {
        rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &deadline, nullptr);
    } while (rc == EINTR);
    return rc;
}

}  // namespace rl
