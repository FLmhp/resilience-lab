/*
 * rl-sensor: 10 ms deterministic sample generator with a real cross-process
 * sample.fetch server.  Samples are published to a bounded single-writer
 * slot; the receiver thread serves Fusion and remains available through the
 * common window plus bounded tail.
 */

#include "workload_common.hpp"
#include "../common/extended.hpp"

#include <poll.h>
#include <sys/neutrino.h>

#include <atomic>
#include <cstdio>
#include <cstring>

namespace {

using namespace rl;

std::atomic<bool> g_server_stop{false};
std::atomic<bool> g_notice_stop{false};
std::atomic<uint32_t> g_served_rpc{0};
/* Supervisor-registered Fusion PID; updated only by the supervisor's
 * fixed endpoint notice after a restart. */
std::atomic<int32_t> g_expected_peer{0};
std::atomic<uint32_t> g_peer_generation{0};

struct NoticeContext {
    int fd;
};

void* notice_thread(void* argument) {
    auto* context = static_cast<NoticeContext*>(argument);
    while (!g_notice_stop.load(std::memory_order_acquire)) {
        struct pollfd descriptor;
        descriptor.fd = context->fd;
        descriptor.events = POLLIN;
        descriptor.revents = 0;
        const int ready = poll(&descriptor, 1, 20);
        if (ready < 0 && errno == EINTR) {
            continue;
        }
        if (ready <= 0) {
            continue;
        }
        SupervisionNotice notice;
        std::memset(&notice, 0, sizeof(notice));
        const int read_error =
            read_all_timeout(context->fd, &notice, sizeof(notice), 100);
        if (read_error == EPIPE) {
            break;
        }
        if (read_error == ETIMEDOUT) {
            continue;
        }
        if (read_error != 0) {
            break;
        }
        if (notice.type == static_cast<uint32_t>(NoticeType::Endpoint) &&
            notice.service ==
                static_cast<uint32_t>(telemetry::ServiceCode::Fusion) &&
            notice.pid > 0 && notice.generation > 1) {
            uint32_t generation =
                g_peer_generation.load(std::memory_order_acquire);
            if (notice.generation > generation &&
                g_peer_generation.compare_exchange_strong(
                    generation, notice.generation, std::memory_order_acq_rel)) {
                g_expected_peer.store(notice.pid, std::memory_order_release);
            }
        }
    }
    return nullptr;
}

telemetry::Daemon g_telemetry;

inline void push_fault(uint32_t generation, telemetry::EventCode kind,
                       telemetry::ReasonCode reason, bool has_actual,
                       int64_t actual_us, int64_t mono_us) {
    if (!g_telemetry.active()) {
        return;
    }
    telemetry::Record record = telemetry::make_record(
        kind, telemetry::SourceCode::Sensor, generation,
        telemetry::SeverityCode::Warn, mono_us);
    record.payload.fault.type =
        static_cast<uint8_t>(telemetry::FaultTypeCode::SensorFault);
    record.payload.fault.target =
        static_cast<uint8_t>(telemetry::SourceCode::Sensor);
    record.payload.fault.has_actual = has_actual ? 1 : 0;
    record.payload.fault.reason = static_cast<uint16_t>(reason);
    record.payload.fault.actual_time_us = actual_us;
    std::memset(record.payload.fault.fault_id, 0,
                sizeof(record.payload.fault.fault_id));
    std::memcpy(record.payload.fault.fault_id, kSensorFaultId,
                std::strlen(kSensorFaultId) + 1);
    (void)g_telemetry.push(record);
}

inline void push_sensor_state(uint32_t generation, SensorFaultMode mode,
                              bool active, uint32_t cycle_index,
                              telemetry::ReasonCode reason, int64_t mono_us) {
    if (!g_telemetry.active()) {
        return;
    }
    telemetry::Record record = telemetry::make_record(
        telemetry::EventCode::SensorFaultState, telemetry::SourceCode::Sensor,
        generation, telemetry::SeverityCode::Warn, mono_us);
    record.payload.sensor_fault.mode = static_cast<uint8_t>(mode);
    record.payload.sensor_fault.active = active ? 1 : 0;
    record.payload.sensor_fault.reason = static_cast<uint16_t>(reason);
    record.payload.sensor_fault.cycle_index = cycle_index;
    (void)g_telemetry.push(record);
}

inline telemetry::ReasonCode reason_for_mode(SensorFaultMode mode) {
    switch (mode) {
    case SensorFaultMode::StaleTimestamp:
        return telemetry::ReasonCode::StaleTimestamp;
    case SensorFaultMode::InvalidStatus:
        return telemetry::ReasonCode::InvalidStatus;
    case SensorFaultMode::BoundedValueAnomaly:
        return telemetry::ReasonCode::ValueAnomaly;
    case SensorFaultMode::DelayedUpdate:
        return telemetry::ReasonCode::DelayedUpdate;
    default:
        return telemetry::ReasonCode::InvalidStatus;
    }
}

inline SampleFault sample_fault_for_mode(SensorFaultMode mode) {
    switch (mode) {
    case SensorFaultMode::StaleTimestamp:
        return SampleFault::StaleTimestamp;
    case SensorFaultMode::InvalidStatus:
        return SampleFault::InvalidStatus;
    case SensorFaultMode::BoundedValueAnomaly:
        return SampleFault::ValueAnomaly;
    case SensorFaultMode::DelayedUpdate:
        return SampleFault::DelayedUpdate;
    default:
        return SampleFault::None;
    }
}

inline void push_skip(uint32_t generation, uint32_t index, uint32_t count,
                      telemetry::ReasonCode reason, int64_t mono_us) {
    if (!g_telemetry.active()) {
        return;
    }
    telemetry::Record record = telemetry::make_record(
        telemetry::EventCode::CycleSkipped, telemetry::SourceCode::Sensor,
        generation, telemetry::SeverityCode::Warn, mono_us);
    record.payload.skipped.first_cycle = index;
    record.payload.skipped.count = count;
    record.payload.skipped.reason = static_cast<uint16_t>(reason);
    (void)g_telemetry.push(record);
}

struct SensorContext {
    ServerChannel* channel;
    SampleSlot* slot;
};

void* sensor_server(void* argument) {
    auto* context = static_cast<SensorContext*>(argument);
    run_server_loop(
        context->channel, &g_expected_peer, &g_server_stop,
        [context](rcvid_t rcvid, const Request& request,
                  const struct _msg_info& info, pid_t expected_peer) {
            if (!request_structure_ok(
                    request, static_cast<long>(info.msglen), info,
                    static_cast<uint16_t>(MessageType::SensorFetch),
                    expected_peer)) {
                (void)MsgError(rcvid, EINVAL);
                return;
            }
            SampleSnapshot sample{};
            const bool slot_ok = context->slot->read(&sample);
            ReplyStatus status = ReplyStatus::NoSample;
            if (slot_ok && sample.generation == kGeneration) {
                const SampleFault injected =
                    static_cast<SampleFault>(sample.injected);
                if (injected != SampleFault::None) {
                    /* The injected reason is reported exactly; the normal
                     * age/value checks below remain the defence for every
                     * non-injected sample. */
                    status = reply_status_for_fault(injected);
                } else if (sample.valid) {
                    const int64_t now_us = monotonic_us();
                    if (now_us >= 0 && sample.sample_time_us >= 0 &&
                        sample.sample_time_us <= now_us &&
                        now_us - sample.sample_time_us <= kMaxSampleAgeUs) {
                        status = ReplyStatus::Ok;
                    } else {
                        status = ReplyStatus::Stale;
                    }
                }
            }
            Reply reply;
            fill_reply(&reply, static_cast<uint16_t>(MessageType::SensorFetch),
                       request.request_id, status,
                       slot_ok ? sample : SampleSnapshot{});
            const int reply_rc = MsgReply(rcvid, static_cast<long>(sizeof(Reply)),
                                          &reply, sizeof(reply));
            if (reply_rc == 0) {
                g_served_rpc.fetch_add(1, std::memory_order_relaxed);
            }
        });
    return nullptr;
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
    int wire_error = read_registration(&registration);
    if (wire_error != 0) {
        (void)report_ready(wire_error);
        return 2;
    }
    if (registration.t0_ns <= 0 || registration.downstream_pid <= 0) {
        (void)report_ready(EINVAL);
        return 2;
    }

    /*
     * P1-02: the supervisor attaches one fixed fault program after the
     * normal Registration record.  The sensor still reads exactly one
     * Registration in every v1 run; the extra record exists only when the
     * feature flag is present.
     */
    SensorFaultParams fault_params;
    std::memset(&fault_params, 0, sizeof(fault_params));
    bool sensor_fault_run = false;
    uint32_t fault_mode_count = 0;
    if ((registration.reserved & kRegistrationSensorFault) != 0) {
        if (registration.mode == kModeBaseline) {
            (void)report_ready(EINVAL);
            return 2;
        }
        const int params_error = read_all_timeout(
            STDIN_FILENO, &fault_params, sizeof(fault_params), 1000);
        if (params_error != 0) {
            (void)report_ready(params_error);
            return 2;
        }
        for (uint32_t mode = 0; mode < kSensorFaultMaxModes; ++mode) {
            if ((fault_params.mode_mask & (1u << mode)) != 0) {
                ++fault_mode_count;
            }
        }
        if (fault_params.mode_mask == 0 ||
            (fault_params.mode_mask & ~kSensorFaultAllModes) != 0 ||
            fault_mode_count == 0 ||
            fault_params.duration_ns <
                static_cast<int64_t>(fault_mode_count) *
                    kSensorFaultMinSegmentNs ||
            fault_params.duration_ns > kSensorFaultMaxDurationNs ||
            fault_params.start_ns < registration.t0_ns ||
            fault_params.start_ns - registration.t0_ns > kDurationNs ||
            fault_params.start_ns + fault_params.duration_ns >
                registration.t0_ns + kDurationNs) {
            (void)report_ready(EINVAL);
            return 2;
        }
        sensor_fault_run = true;
    }

    const uint32_t generation =
        registration.generation > 0 ? static_cast<uint32_t>(registration.generation)
                                    : static_cast<uint32_t>(kGeneration);
    if (registration.mode != kModeBaseline) {
        if (registration.mode != kModeProtected &&
            registration.mode != kModeUnprotected) {
            (void)report_ready(EINVAL);
            return 2;
        }
        if (!g_telemetry.configure(kTelemetryFd, run_id,
                                   registration.target_boot_id,
                                   telemetry::SourceCode::Sensor, generation)) {
            (void)report_ready(EINVAL);
            return 2;
        }
    }

    char name[64];
    if (!build_run_name(name, sizeof(name), run_id, "sensor")) {
        (void)report_ready(EINVAL);
        return 2;
    }

    ServerChannel channel;
    int create_error = 0;
    if (!channel.create(name, &create_error)) {
        (void)report_ready(create_error);
        return map_permission_exit(create_error);
    }

    SampleSlot slot;
    SensorContext context;
    context.channel = &channel;
    context.slot = &slot;
    g_expected_peer.store(registration.downstream_pid,
                          std::memory_order_release);
    g_peer_generation.store(1, std::memory_order_release);

    const SchedRecord sched = request_fifo_priority(10);

    pthread_t server_thread;
    const int thread_create =
        pthread_create(&server_thread, nullptr, &sensor_server, &context);
    if (thread_create != 0) {
        (void)report_ready(thread_create);
        channel.destroy();
        return 2;
    }
    if (report_ready(0) != 0) {
        g_server_stop.store(true, std::memory_order_release);
        (void)pthread_join(server_thread, nullptr);
        channel.destroy();
        return 2;
    }
    if (registration.mode != kModeBaseline && !g_telemetry.start()) {
        g_server_stop.store(true, std::memory_order_release);
        (void)pthread_join(server_thread, nullptr);
        channel.destroy();
        return 2;
    }

    NoticeContext notice_context;
    notice_context.fd = kNoticeFd;
    pthread_t notice = 0;
    bool notice_started = false;
    if (registration.mode != kModeBaseline) {
        const int notice_rc =
            pthread_create(&notice, nullptr, &notice_thread, &notice_context);
        if (notice_rc != 0) {
            g_telemetry.stop();
            g_server_stop.store(true, std::memory_order_release);
            (void)pthread_join(server_thread, nullptr);
            channel.destroy();
            return 2;
        }
        notice_started = true;
    }

    static EvidenceRecord records[kMaxCycles];
    const int64_t period_ns = kPeriodNs;
    size_t executed = 0;
    bool interrupted = false;

    const int64_t fault_start_ns = fault_params.start_ns;
    const int64_t fault_end_ns =
        fault_params.start_ns + fault_params.duration_ns;
    const int64_t fault_segment_ns =
        fault_mode_count > 0
            ? fault_params.duration_ns / static_cast<int64_t>(fault_mode_count)
            : 0;
    bool fault_applied = false;
    bool fault_cleared = false;
    bool previous_fault = false;
    uint32_t previous_mode_index = 0;
    bool previous_normal_valid = false;
    SampleSnapshot previous_normal;
    std::memset(&previous_normal, 0, sizeof(previous_normal));

    auto mode_for_index = [](uint32_t wanted) -> SensorFaultMode {
        uint32_t seen = 0;
        for (uint32_t bit = 0; bit < kSensorFaultMaxModes; ++bit) {
            const uint32_t mask = 1u << bit;
            if ((kSensorFaultAllModes & mask) != 0) {
                if (seen == wanted) {
                    return static_cast<SensorFaultMode>(bit + 1);
                }
                ++seen;
            }
        }
        return SensorFaultMode::InvalidStatus;
    };

    for (size_t i = 0; i < kMaxCycles; ++i) {
        if (stop_requested(supervisor_pid)) {
            interrupted = true;
            break;
        }
        const int64_t release_ns =
            registration.t0_ns + static_cast<int64_t>(i) * period_ns;
        int64_t now_ns = monotonic_ns();
        if (now_ns < 0) {
            record_skip(&records[i], release_ns, -1, EINVAL);
            ++executed;
            continue;
        }
        if (now_ns > release_ns + period_ns) {
            record_skip(&records[i], release_ns, now_ns, ETIMEDOUT);
            ++executed;
            continue;
        }
        if (now_ns < release_ns) {
            const int sleep_rc = sleep_until(release_ns);
            if (sleep_rc != 0) {
                record_skip(&records[i], release_ns, monotonic_ns(), sleep_rc);
                ++executed;
                continue;
            }
            now_ns = monotonic_ns();
        }
        const int64_t start_ns = now_ns;
        if (start_ns < 0) {
            record_skip(&records[i], release_ns, -1, EINVAL);
            ++executed;
            continue;
        }
        if (start_ns > release_ns + period_ns) {
            record_skip(&records[i], release_ns, start_ns, ETIMEDOUT);
            ++executed;
            continue;
        }

        const bool in_fault =
            sensor_fault_run && start_ns >= fault_start_ns &&
            start_ns < fault_end_ns;
        SensorFaultMode active_mode = SensorFaultMode::InvalidStatus;
        uint32_t mode_index = 0;
        if (in_fault) {
            if (fault_segment_ns > 0) {
                mode_index = static_cast<uint32_t>(
                    (start_ns - fault_start_ns) / fault_segment_ns);
            }
            if (mode_index >= fault_mode_count) {
                mode_index = fault_mode_count - 1;
            }
            active_mode = mode_for_index(mode_index);
        }

        const int64_t start_us = start_ns / 1000;
        if (sensor_fault_run && in_fault && !fault_applied) {
            push_fault(generation, telemetry::EventCode::FaultApplied,
                       telemetry::ReasonCode::FaultApplied, true, start_us,
                       start_us);
            push_sensor_state(generation, active_mode, true,
                              static_cast<uint32_t>(i),
                              reason_for_mode(active_mode), start_us);
            fault_applied = true;
        } else if (sensor_fault_run && in_fault &&
                   (!previous_fault || mode_index != previous_mode_index)) {
            push_sensor_state(generation, active_mode, true,
                              static_cast<uint32_t>(i),
                              reason_for_mode(active_mode), start_us);
        }
        if (sensor_fault_run && !in_fault && fault_applied && !fault_cleared) {
            push_fault(generation, telemetry::EventCode::FaultCleared,
                       telemetry::ReasonCode::RecoveredValid, true, start_us,
                       start_us);
            push_sensor_state(generation, previous_mode_index < fault_mode_count
                                             ? mode_for_index(previous_mode_index)
                                             : SensorFaultMode::InvalidStatus,
                              false, static_cast<uint32_t>(i),
                              telemetry::ReasonCode::RecoveredValid, start_us);
            fault_cleared = true;
        }

        SampleSnapshot sample;
        std::memset(&sample, 0, sizeof(sample));
        bool cycle_valid = true;
        if (in_fault) {
            const SampleFault injected = sample_fault_for_mode(active_mode);
            sample.injected = static_cast<uint8_t>(injected);
            switch (active_mode) {
            case SensorFaultMode::StaleTimestamp:
                sample.valid = true;
                sample.sample_seq = static_cast<uint32_t>(i);
                sample.sample_time_us =
                    start_us - (kMaxSampleAgeUs + 20000);
                sample.speed_mm_s = sensor_speed_mm_s(sample.sample_seq);
                break;
            case SensorFaultMode::InvalidStatus:
                sample.valid = false;
                sample.sample_seq = static_cast<uint32_t>(i);
                sample.sample_time_us = start_us;
                sample.speed_mm_s = 0;
                cycle_valid = false;
                break;
            case SensorFaultMode::BoundedValueAnomaly:
                sample.valid = true;
                sample.sample_seq = static_cast<uint32_t>(i);
                sample.sample_time_us = start_us;
                /* Outside the healthy 8000..10000 mm/s envelope but still
                 * a bounded int32 value: Control's range check rejects it. */
                sample.speed_mm_s = kSpeedMaxMmS + 3000;
                break;
            case SensorFaultMode::DelayedUpdate:
                sample.valid = true;
                if (previous_normal_valid) {
                    sample.sample_seq = previous_normal.sample_seq;
                    sample.sample_time_us = previous_normal.sample_time_us;
                    sample.speed_mm_s = previous_normal.speed_mm_s;
                } else {
                    sample.sample_seq = static_cast<uint32_t>(i);
                    sample.sample_time_us = start_us - 70000;
                    sample.speed_mm_s = sensor_speed_mm_s(sample.sample_seq);
                }
                break;
            default:
                sample.valid = true;
                sample.sample_seq = static_cast<uint32_t>(i);
                sample.sample_time_us = start_us;
                sample.speed_mm_s = sensor_speed_mm_s(sample.sample_seq);
                break;
            }
        } else {
            sample.valid = true;
            sample.sample_seq = static_cast<uint32_t>(i);
            sample.sample_time_us = start_us;
            sample.speed_mm_s = sensor_speed_mm_s(sample.sample_seq);
            previous_normal = sample;
            previous_normal_valid = true;
        }
        sample.generation = kGeneration;
        slot.publish(sample);
        previous_fault = in_fault;
        previous_mode_index = mode_index;

        const int64_t finish_ns = monotonic_ns();
        record_cycle(&records[i], release_ns, start_ns,
                     finish_ns >= 0 ? finish_ns : start_ns,
                     cycle_valid ? CycleState::Valid : CycleState::Invalid, 0,
                     static_cast<int64_t>(sample.sample_seq),
                     sample.sample_time_us, sample.speed_mm_s, false);
        ++executed;
    }

    if (interrupted || executed < kMaxCycles) {
        int64_t observed = monotonic_ns();
        if (observed < 0) {
            observed = registration.t0_ns;
        }
        fill_remaining_skips(records, executed, kMaxCycles, registration.t0_ns,
                             period_ns, observed, ECANCELED);
        if (!interrupted) {
            interrupted = true;
        }
    }

    if (registration.mode != kModeBaseline) {
        size_t index = 0;
        while (index < kMaxCycles) {
            if (static_cast<CycleState>(records[index].state) !=
                CycleState::Skip) {
                ++index;
                continue;
            }
            size_t end = index;
            while (end < kMaxCycles &&
                   static_cast<CycleState>(records[end].state) ==
                       CycleState::Skip) {
                ++end;
            }
            telemetry::ReasonCode reason = telemetry::ReasonCode::LateRelease;
            if (records[index].err == ECANCELED) {
                reason = telemetry::ReasonCode::Canceled;
            } else if (records[index].err == EINVAL) {
                reason = telemetry::ReasonCode::ClockError;
            } else if (records[index].err != ETIMEDOUT) {
                reason = telemetry::ReasonCode::SleepError;
            }
            push_skip(generation, static_cast<uint32_t>(index),
                      static_cast<uint32_t>(end - index), reason,
                      monotonic_us());
            index = end;
        }
    }

    const int64_t close_ns =
        registration.t0_ns + kDurationNs + kEvidenceDelayNs;
    if (!interrupted) {
        if (!wait_until_common_close(close_ns, supervisor_pid)) {
            interrupted = true;
        }
    }

    if (notice_started) {
        g_notice_stop.store(true, std::memory_order_release);
        (void)pthread_join(notice, nullptr);
    }
    g_server_stop.store(true, std::memory_order_release);
    (void)pthread_join(server_thread, nullptr);
    channel.destroy();

    if (sensor_fault_run && fault_applied && !fault_cleared) {
        const int64_t observed_us = monotonic_us();
        const int64_t clear_us = observed_us >= 0 ? observed_us : 0;
        push_fault(generation, telemetry::EventCode::FaultCleared,
                   telemetry::ReasonCode::Canceled, true, clear_us, clear_us);
    }
    g_telemetry.stop();

    int exit_code = interrupted ? 2 : 0;
    const int dump_rc =
        dump_evidence(STDOUT_FILENO, run_id, "sensor", records, kMaxCycles);
    if (dump_rc != 0) {
        std::fprintf(stderr, "rl-sensor evidence write failed: %s (%d)\n",
                     errno_name(dump_rc), dump_rc);
        exit_code = 2;
    }

    const Summary summary =
        build_summary(records, kMaxCycles, period_ns / 1000,
                      WorkloadRole::Sensor,
                      g_served_rpc.load(std::memory_order_relaxed), sched);
    if (report_summary(summary) != 0) {
        exit_code = 2;
    }
    /* Scheduler permission is reported through Summary.sched_error so the
     * supervisor can distinguish a permission blocker from a child crash. */
    return exit_code;
}
