/*
 * rl-cpuload: P1-01 bounded, registered CPU-load worker.
 *
 * The supervisor spawns this process only from the frozen ``cpu-load``
 * preset and writes one Registration plus one CpuLoadParams record on stdin.
 * There is no IPC endpoint, no fault target and no signal sent to any other
 * process; the worker burns CPU only in its own thread and exits at its
 * declared deadline.  The supervisor independently kills this exact child at
 * deadline + kCpuLoadKillGraceNs if it is still alive.
 *
 * Scheduling choice (documented in target/common/extended.hpp and the final
 * report): SCHED_OTHER priority 0, explicitly requested and read back.  The
 * supervisor, the gateway and this worker all run SCHED_OTHER, so they share
 * the CPU with normal POSIX time slicing.  The real-time project workloads
 * (Sensor/Fusion/Control, FIFO 10) always preempt this worker, so the load can
 * never starve the supervisor, the gateway or a registered control loop.
 * The duty cycle additionally sleeps every 10 ms slice, so even a 100%
 * request voluntarily yields the CPU.
 *
 * Telemetry: one FAULT_APPLIED at the load start, cumulative CPU_LOAD
 * samples every 500 ms and at the end, one FAULT_CLEARED at the end.  All
 * records are pushed through the same fixed-size non-blocking telemetry
 * daemon as the other workloads.
 */

#include "workload_common.hpp"
#include "../common/extended.hpp"

#include <sched.h>

#include <cstdio>
#include <cstring>

namespace {

using namespace rl;

telemetry::Daemon g_telemetry;

inline int64_t thread_cpu_ns() {
    struct timespec value;
    std::memset(&value, 0, sizeof(value));
    if (clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &value) != 0) {
        return -1;
    }
    return static_cast<int64_t>(value.tv_sec) * 1000000000LL +
           static_cast<int64_t>(value.tv_nsec);
}

/* Explicit non-real-time request with an actual read-back record. */
SchedRecord request_other_policy() {
    SchedRecord record;
    record.requested_priority = 0;
    record.policy = 0;
    record.priority = 0;
    record.error = 0;

    struct sched_param parameter;
    std::memset(&parameter, 0, sizeof(parameter));
    parameter.sched_priority = 0;
    const int set_result =
        pthread_setschedparam(pthread_self(), SCHED_OTHER, &parameter);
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

inline void push_fault(uint32_t generation, telemetry::EventCode kind,
                       telemetry::ReasonCode reason, bool has_actual,
                       int64_t actual_us, int64_t mono_us) {
    if (!g_telemetry.active()) {
        return;
    }
    telemetry::Record record = telemetry::make_record(
        kind, telemetry::SourceCode::Cpuload, generation,
        telemetry::SeverityCode::Warn, mono_us);
    record.payload.fault.type =
        static_cast<uint8_t>(telemetry::FaultTypeCode::CpuLoad);
    record.payload.fault.target =
        static_cast<uint8_t>(telemetry::SourceCode::Cpuload);
    record.payload.fault.has_actual = has_actual ? 1 : 0;
    record.payload.fault.reason = static_cast<uint16_t>(reason);
    record.payload.fault.actual_time_us = actual_us;
    std::memset(record.payload.fault.fault_id, 0,
                sizeof(record.payload.fault.fault_id));
    std::memcpy(record.payload.fault.fault_id, kCpuLoadFaultId,
                std::strlen(kCpuLoadFaultId) + 1);
    (void)g_telemetry.push(record);
}

inline void push_load(uint32_t generation, int32_t intensity_percent,
                      int64_t busy_us, int64_t wall_us, int64_t mono_us) {
    if (!g_telemetry.active() || wall_us <= 0) {
        return;
    }
    int64_t milli = busy_us * 100000 / wall_us;
    if (milli < 0) {
        milli = 0;
    }
    if (milli > 100000) {
        milli = 100000;
    }
    telemetry::Record record = telemetry::make_record(
        telemetry::EventCode::CpuLoadSample, telemetry::SourceCode::Cpuload,
        generation, telemetry::SeverityCode::Info, mono_us);
    record.payload.cpu_load.intensity_percent = intensity_percent;
    record.payload.cpu_load.window_ms =
        static_cast<int32_t>(wall_us / 1000);
    record.payload.cpu_load.busy_us = busy_us;
    record.payload.cpu_load.wall_us = wall_us;
    record.payload.cpu_load.measured_milli_percent =
        static_cast<int32_t>(milli);
    (void)g_telemetry.push(record);
}

/* Real, non-elidable integer work. */
volatile uint64_t g_burn_sink = 0;

inline void burn_until(int64_t deadline_ns) {
    uint64_t value = g_burn_sink;
    for (;;) {
        for (int step = 0; step < 4096; ++step) {
            value ^= value << 13;
            value ^= value >> 7;
            value ^= value << 17;
            value += 0x9e3779b97f4a7c15ULL;
        }
        g_burn_sink = value;
        if (monotonic_ns() >= deadline_ns) {
            break;
        }
    }
}

}  // namespace

int main(int argc, char** argv) {
    using namespace rl;
    const pid_t supervisor_pid = getppid();
    install_stop_handlers();
    (void)alarm(60);

    if (argc != 2 || !canonical_uuid(argv[1])) {
        return 64;
    }
    const char* run_id = argv[1];

    Registration registration;
    std::memset(&registration, 0, sizeof(registration));
    const int wire_error = read_registration(&registration);
    if (wire_error != 0) {
        (void)report_ready(wire_error);
        return 2;
    }
    /*
     * Refuse to run unless this is a real registered project run: the
     * supervisor must have supplied the explicit CPU-load feature flag and
     * a protected/unprotected mode.  A baseline or manually started process
     * can never turn into a CPU burner.
     */
    if ((registration.reserved & kRegistrationCpuLoad) == 0 ||
        registration.t0_ns <= 0 ||
        (registration.mode != kModeProtected &&
         registration.mode != kModeUnprotected) ||
        registration.upstream_pid != 0 ||
        registration.downstream_pid != 0) {
        (void)report_ready(EINVAL);
        return 2;
    }

    CpuLoadParams params;
    std::memset(&params, 0, sizeof(params));
    const int params_error =
        read_all_timeout(STDIN_FILENO, &params, sizeof(params), 1000);
    if (params_error != 0 ||
        params.intensity_percent < kCpuLoadMinPercent ||
        params.intensity_percent > kCpuLoadMaxPercent ||
        params.duration_ns <= 0 ||
        params.duration_ns > kCpuLoadMaxDurationNs) {
        (void)report_ready(EINVAL);
        return 2;
    }

    const uint32_t generation =
        registration.generation > 0
            ? static_cast<uint32_t>(registration.generation)
            : static_cast<uint32_t>(kGeneration);
    if (!g_telemetry.configure(kTelemetryFd, run_id,
                               registration.target_boot_id,
                               telemetry::SourceCode::Cpuload, generation)) {
        (void)report_ready(EINVAL);
        return 2;
    }

    const SchedRecord sched = request_other_policy();

    if (report_ready(0) != 0) {
        return 2;
    }
    if (!g_telemetry.start()) {
        return 2;
    }

    const int64_t start_ns = registration.t0_ns;
    const int64_t end_ns = start_ns + params.duration_ns;
    int64_t now_ns = monotonic_ns();
    if (now_ns < 0) {
        g_telemetry.stop();
        return 2;
    }
    bool interrupted = false;
    if (now_ns < start_ns) {
        if (sleep_until(start_ns) != 0) {
            interrupted = true;
        }
        now_ns = monotonic_ns();
    }
    if (now_ns < 0) {
        interrupted = true;
    }

    bool applied = false;
    if (!interrupted && now_ns < end_ns) {
        const int64_t actual_us = now_ns / 1000;
        push_fault(generation, telemetry::EventCode::FaultApplied,
                   telemetry::ReasonCode::CpuLoadStarted, true, actual_us,
                   actual_us);
        applied = true;
    }

    int64_t busy_us_total = 0;
    int64_t wall_us_total = 0;
    int64_t next_sample_ns = start_ns + kCpuLoadSamplePeriodNs;
    uint32_t completed_slices = 0;
    uint32_t missed_slices = 0;

    while (!interrupted) {
        now_ns = monotonic_ns();
        if (now_ns < 0 || now_ns >= end_ns) {
            break;
        }
        if (stop_requested(supervisor_pid)) {
            interrupted = true;
            break;
        }
        const int64_t slice_start_ns = now_ns;
        int64_t slice_end_ns = slice_start_ns + kCpuLoadSliceNs;
        if (slice_end_ns > end_ns) {
            slice_end_ns = end_ns;
        }
        const int64_t slice_ns = slice_end_ns - slice_start_ns;
        if (slice_ns <= 0) {
            break;
        }
        const int64_t busy_target_ns =
            slice_ns * params.intensity_percent / kCpuLoadMaxPercent;
        const int64_t cpu_before_ns = thread_cpu_ns();
        if (busy_target_ns > 0) {
            burn_until(slice_start_ns + busy_target_ns);
        }
        const int64_t cpu_after_ns = thread_cpu_ns();
        if (cpu_before_ns >= 0 && cpu_after_ns >= cpu_before_ns) {
            busy_us_total += (cpu_after_ns - cpu_before_ns) / 1000;
        }
        now_ns = monotonic_ns();
        if (now_ns >= 0 && now_ns < slice_end_ns) {
            (void)sleep_until(slice_end_ns);
        }
        const int64_t observed_ns = monotonic_ns();
        const int64_t observed_wall_ns =
            observed_ns >= 0 ? observed_ns - slice_start_ns : slice_ns;
        wall_us_total +=
            (observed_wall_ns > 0 ? observed_wall_ns : slice_ns) / 1000;
        if (observed_wall_ns > slice_ns + 1000000LL) {
            ++missed_slices;
        }
        ++completed_slices;
        /* Explicit voluntary yield: even at intensity 100 (where the sleep
         * deadline has already passed) the equal-priority supervisor and
         * gateway get a turn before the next slice. */
        (void)sched_yield();

        const int64_t sample_now_ns = monotonic_ns();
        if (applied && sample_now_ns >= next_sample_ns) {
            push_load(generation, params.intensity_percent, busy_us_total,
                      wall_us_total,
                      sample_now_ns >= 0 ? sample_now_ns / 1000 : -1);
            next_sample_ns = sample_now_ns + kCpuLoadSamplePeriodNs;
        }
    }

    const int64_t finish_ns = monotonic_ns();
    const int64_t finish_us =
        finish_ns >= 0 ? finish_ns / 1000 : start_ns / 1000;
    if (applied) {
        push_load(generation, params.intensity_percent, busy_us_total,
                  wall_us_total, finish_us);
        /* The loop exits on the first monotonic reading >= end_ns; a strict
         * microseconds comparison would mislabel a same-deadline self-stop
         * as Canceled. One millisecond covers scheduler return granularity. */
        const bool on_time =
            !interrupted && finish_ns >= 0 &&
            finish_ns <= end_ns + 1000000LL;
        push_fault(generation, telemetry::EventCode::FaultCleared,
                   on_time ? telemetry::ReasonCode::CpuLoadStopped
                           : telemetry::ReasonCode::Canceled,
                   true, finish_us, finish_us);
    }
    g_telemetry.stop();

    Summary summary;
    std::memset(&summary, 0, sizeof(summary));
    summary.completed = completed_slices;
    summary.skipped = 0;
    summary.rpc_ok = 0;
    summary.valid = completed_slices;
    summary.degraded = 0;
    summary.misses = missed_slices;
    summary.requested_priority = sched.requested_priority;
    summary.policy = sched.policy;
    summary.priority = sched.priority;
    summary.sched_error = sched.error;
    if (report_summary(summary) != 0) {
        return 2;
    }
    return interrupted ? 2 : 0;
}
