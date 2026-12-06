#pragma once

/*
 * Shared T02 workload scaffolding: registration/ready/summary wire I/O,
 * FIFO 10 priority request with actual read-back, preallocated per-cycle
 * evidence, and common server receive loop.
 *
 * No allocation, I/O or formatting happens in a cycle loop; records are
 * formatted only after the common window has closed.
 */

#include "../common/baseline.hpp"
#include "../common/ipc.hpp"
#include "../common/telemetry.hpp"
#include "../common/timing.hpp"

#include <signal.h>
#include <unistd.h>

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>

namespace rl {

inline constexpr size_t kMaxCycles =
    static_cast<size_t>(kDurationNs / kPeriodNs);
inline constexpr size_t kFusionCycles =
    static_cast<size_t>(kDurationNs / kFusionPeriodNs);

enum class CycleState : uint8_t {
    Skip = 0,
    Valid = 1,
    Invalid = 2,
    Normal = 3,
    Degraded = 4,
    Unavailable = 5,
};

enum class WorkloadRole : uint8_t {
    Sensor = 1,
    Fusion = 2,
    Control = 3,
};

struct EvidenceRecord {
    int64_t release_us;
    int64_t start_us;
    int64_t finish_us;
    int64_t sample_seq;
    int64_t sample_time_us;
    int32_t speed_mm_s;
    int32_t err;
    uint8_t state;
    uint8_t rpc_ok;
    uint8_t reserved[2];
};

struct SchedRecord {
    int32_t requested_priority;
    int32_t policy;
    int32_t priority;
    int32_t error;
};

inline volatile sig_atomic_t g_stop_signal = 0;

inline void stop_handler(int) {
    g_stop_signal = 1;
}

inline void install_stop_handlers() {
    struct sigaction action;
    std::memset(&action, 0, sizeof(action));
    action.sa_handler = stop_handler;
    sigemptyset(&action.sa_mask);
    action.sa_flags = 0;
    (void)sigaction(SIGTERM, &action, nullptr);
    (void)sigaction(SIGINT, &action, nullptr);
    (void)sigaction(SIGHUP, &action, nullptr);
    /* SIGALRM keeps its default terminate action: alarm(60) is the local
     * watchdog and must also end a child stuck in an inherited stdout write. */
    (void)signal(SIGPIPE, SIG_IGN);
}

inline bool stop_requested(pid_t supervisor_pid) {
    return g_stop_signal != 0 || getppid() != supervisor_pid;
}

inline int read_registration(Registration* registration) {
    return read_all_timeout(STDIN_FILENO, registration, sizeof(*registration),
                            10000);
}

inline int report_ready(int32_t error) {
    const Ready ready{error};
    return write_all(kReportFd, &ready, sizeof(ready));
}

inline int report_summary(const Summary& summary) {
    return write_all(kReportFd, &summary, sizeof(summary));
}

inline SchedRecord request_fifo_priority(int32_t requested) {
    SchedRecord record;
    record.requested_priority = requested;
    record.policy = 0;
    record.priority = 0;
    record.error = 0;

    const int minimum = sched_get_priority_min(SCHED_FIFO);
    if (minimum < 0) {
        record.error = errno != 0 ? errno : EINVAL;
        return record;
    }
    const int maximum = sched_get_priority_max(SCHED_FIFO);
    if (maximum < 0) {
        record.error = errno != 0 ? errno : EINVAL;
        return record;
    }
    int wanted = static_cast<int>(requested);
    if (wanted < minimum) {
        wanted = minimum;
    }
    if (wanted > maximum) {
        wanted = maximum;
    }

    struct sched_param parameter;
    std::memset(&parameter, 0, sizeof(parameter));
    parameter.sched_priority = wanted;
    const int set_result =
        pthread_setschedparam(pthread_self(), SCHED_FIFO, &parameter);
    if (set_result != 0) {
        record.error = set_result;
    }

    int actual_policy = 0;
    struct sched_param actual_parameter;
    std::memset(&actual_parameter, 0, sizeof(actual_parameter));
    const int get_result =
        pthread_getschedparam(pthread_self(), &actual_policy,
                              &actual_parameter);
    if (get_result == 0) {
        record.policy = actual_policy;
        record.priority = actual_parameter.sched_priority;
    } else if (record.error == 0) {
        record.error = get_result;
    }
    return record;
}

inline int64_t monotonic_us() {
    const int64_t ns = monotonic_ns();
    return ns < 0 ? -1 : ns / 1000;
}

inline void record_skip(EvidenceRecord* record, int64_t release_ns,
                        int64_t observed_ns, int error) {
    std::memset(record, 0, sizeof(*record));
    record->release_us = release_ns >= 0 ? release_ns / 1000 : -1;
    record->start_us = observed_ns >= 0 ? observed_ns / 1000 : -1;
    record->finish_us = record->start_us;
    record->sample_seq = -1;
    record->sample_time_us = -1;
    record->speed_mm_s = -1;
    record->err = error;
    record->state = static_cast<uint8_t>(CycleState::Skip);
}

inline void record_cycle(EvidenceRecord* record, int64_t release_ns,
                         int64_t start_ns, int64_t finish_ns,
                         CycleState state, int error, int64_t sample_seq,
                         int64_t sample_time_us, int32_t speed_mm_s,
                         bool rpc_ok) {
    std::memset(record, 0, sizeof(*record));
    record->release_us = release_ns >= 0 ? release_ns / 1000 : -1;
    record->start_us = start_ns >= 0 ? start_ns / 1000 : -1;
    record->finish_us = finish_ns >= 0 ? finish_ns / 1000 : -1;
    record->sample_seq = sample_seq;
    record->sample_time_us = sample_time_us;
    record->speed_mm_s = speed_mm_s;
    record->err = error;
    record->state = static_cast<uint8_t>(state);
    record->rpc_ok = rpc_ok ? 1 : 0;
}

inline void fill_remaining_skips(EvidenceRecord* records, size_t from,
                                 size_t to, int64_t t0_ns, int64_t period_ns,
                                 int64_t observed_ns, int error) {
    if (observed_ns < 0) {
        observed_ns = monotonic_ns();
    }
    for (size_t i = from; i < to; ++i) {
        const int64_t release = t0_ns + static_cast<int64_t>(i) * period_ns;
        record_skip(&records[i], release, observed_ns, error);
    }
}

inline bool wait_until_common_close(int64_t deadline_ns,
                                    pid_t supervisor_pid) {
    for (;;) {
        if (stop_requested(supervisor_pid)) {
            return false;
        }
        const int64_t now = monotonic_ns();
        if (now < 0) {
            return false;
        }
        if (now >= deadline_ns) {
            return true;
        }
        int64_t chunk = now + 100000000LL;
        if (chunk > deadline_ns) {
            chunk = deadline_ns;
        }
        const int sleep_rc = sleep_until(chunk);
        if (sleep_rc != 0) {
            return false;
        }
    }
}

inline const char* cycle_state_name(uint8_t state) {
    switch (static_cast<CycleState>(state)) {
    case CycleState::Skip: return "SKIP";
    case CycleState::Valid: return "VALID";
    case CycleState::Invalid: return "INVALID";
    case CycleState::Normal: return "NORMAL";
    case CycleState::Degraded: return "DEGRADED";
    case CycleState::Unavailable: return "UNAVAILABLE";
    default: return "UNKNOWN";
    }
}

inline bool state_counts_valid(WorkloadRole role, uint8_t state) {
    switch (static_cast<CycleState>(state)) {
    case CycleState::Valid:
        return role == WorkloadRole::Sensor || role == WorkloadRole::Fusion;
    case CycleState::Normal:
    case CycleState::Degraded:
        return role == WorkloadRole::Control;
    default:
        return false;
    }
}

inline int dump_evidence_range(int fd, const char* run_id, const char* service,
                               const EvidenceRecord* records, size_t first,
                               size_t count) {
    char line[256];
    for (size_t i = first; i < count; ++i) {
        const EvidenceRecord& record = records[i];
        const int length = std::snprintf(
            line, sizeof(line),
            "T02 cycle run_id=%s service=%s index=%u release_us=%lld "
            "start_us=%lld finish_us=%lld state=%s err=%d sample_seq=%lld "
            "sample_time_us=%lld speed_mm_s=%d\n",
            run_id, service, static_cast<unsigned>(i),
            static_cast<long long>(record.release_us),
            static_cast<long long>(record.start_us),
            static_cast<long long>(record.finish_us),
            cycle_state_name(record.state), record.err,
            static_cast<long long>(record.sample_seq),
            static_cast<long long>(record.sample_time_us),
            record.speed_mm_s);
        if (length <= 0 || static_cast<size_t>(length) >= sizeof(line)) {
            return EOVERFLOW;
        }
        const int write_rc = write_all(fd, line, static_cast<size_t>(length));
        if (write_rc != 0) {
            return write_rc;
        }
    }
    return 0;
}

inline int dump_evidence(int fd, const char* run_id, const char* service,
                         const EvidenceRecord* records, size_t count) {
    return dump_evidence_range(fd, run_id, service, records, 0, count);
}

inline Summary build_summary_range(const EvidenceRecord* records,
                                   size_t first, size_t count,
                                   int64_t period_us, WorkloadRole role,
                                   uint32_t rpc_ok, const SchedRecord& sched) {
    Summary summary;
    std::memset(&summary, 0, sizeof(summary));
    summary.rpc_ok = rpc_ok;
    summary.requested_priority = sched.requested_priority;
    summary.policy = sched.policy;
    summary.priority = sched.priority;
    summary.sched_error = sched.error;

    for (size_t i = first; i < count; ++i) {
        const EvidenceRecord& record = records[i];
        if (static_cast<CycleState>(record.state) == CycleState::Skip) {
            ++summary.skipped;
            ++summary.misses;
            continue;
        }
        ++summary.completed;
        if (record.finish_us > record.release_us + period_us) {
            ++summary.misses;
        }
        if (state_counts_valid(role, record.state)) {
            ++summary.valid;
        }
        if (static_cast<CycleState>(record.state) == CycleState::Degraded) {
            ++summary.degraded;
        }
    }
    return summary;
}

inline Summary build_summary(const EvidenceRecord* records, size_t count,
                             int64_t period_us, WorkloadRole role,
                             uint32_t rpc_ok, const SchedRecord& sched) {
    return build_summary_range(records, 0, count, period_us, role, rpc_ok,
                               sched);
}

/* Common server receive loop.  Handles rcvid==0 pulses (disconnect detach)
 * and leaves all valid message rcvids to the handler, which must reply or
 * call MsgError. */
template <typename Handler>
inline void run_server_loop(ServerChannel* channel,
                            const std::atomic<int32_t>* expected_peer,
                            std::atomic<bool>* stop, Handler handler) {
    union MessageBuffer {
        Request request;
        struct _pulse pulse;
    };
    while (!stop->load(std::memory_order_acquire)) {
        MessageBuffer buffer;
        std::memset(&buffer, 0, sizeof(buffer));
        struct _msg_info info;
        std::memset(&info, 0, sizeof(info));
        int receive_error = 0;
        const rcvid_t rcvid =
            channel->receive(&buffer, sizeof(buffer), &info,
                             kServerReceiveSliceNs, &receive_error);
        if (rcvid == -2) {
            if (receive_error == EINTR) {
                continue;
            }
            break;
        }
        if (rcvid == -1) {
            if (receive_error == EINTR || receive_error == ETIMEDOUT) {
                continue;
            }
            break;
        }
        if (rcvid == 0) {
            if (buffer.pulse.code == _PULSE_CODE_DISCONNECT) {
                (void)ConnectDetach(buffer.pulse.scoid);
            }
            continue;
        }
        if (reject_system_message(rcvid, buffer.request, info)) {
            continue;
        }
        const pid_t peer =
            static_cast<pid_t>(expected_peer->load(std::memory_order_acquire));
        handler(rcvid, buffer.request, info, peer);
    }
}

}  // namespace rl
