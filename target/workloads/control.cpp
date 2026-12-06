/*
 * rl-control: 10 ms periodic real RPC to Fusion.  A reply is usable only
 * after structure, version, length, request_id, generation, peer endpoint
 * and sample sequence/time validation; any failure produces the local
 * fallback output in protected mode and an explicit UNAVAILABLE output in
 * the unprotected comparison.  Discovery/reconnect runs off the cycle
 * thread; the supervisor's notice pipe is the only source of a new
 * Fusion generation/PID.
 *
 * Every executed cycle pushes exactly one IPC_RESULT and one CONTROL_CYCLE
 * fixed record into a preallocated SPSC ring.  No allocation, JSON, file or
 * network I/O happens in the cycle loop.
 *
 * In a fusion-delay run the supervisor notice pipe also announces the
 * no-restart delay window and its real clear instant; protected recovery
 * then requires three consecutive valid cycles after that clear.
 */

#include "workload_common.hpp"

#include <poll.h>
#include <sys/neutrino.h>

#include <atomic>
#include <cstdio>
#include <cstring>

namespace {

using namespace rl;

/* One-cycle startup grace: cycle 0 still releases and finishes
 * inside its normal 10 ms window, but begins after the Fusion's
 * first 20 ms fetch (released at the same T0) has a real sample
 * to serve. No sample or timestamp is synthesized. */
inline constexpr int64_t kControlStartupGraceNs = 5000000LL;

std::atomic<bool> g_notice_stop{false};
/* fusion-delay observation: the supervisor announces a no-restart delay
 * window and its real clear instant; only the protected policy uses this to
 * gate RECOVERY_STABLE on three post-clear valid cycles. */
std::atomic<bool> g_no_restart_fault{false};
std::atomic<int64_t> g_delay_clear_us{0};
std::atomic<int64_t> g_delay_expected_clear_us{0};
telemetry::Daemon g_telemetry;

struct NoticeContext {
    int fd;
    EndpointLink* link;
    uint64_t run_token;
    uint32_t generation;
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
            (void)context->link->update_target(
                static_cast<pid_t>(notice.pid), notice.generation);
            continue;
        }
        if (notice.run_token != context->run_token ||
            notice.generation != context->generation) {
            continue;
        }
        if (notice.type == static_cast<uint32_t>(NoticeType::DelayWindow) &&
            notice.service ==
                static_cast<uint32_t>(telemetry::ServiceCode::Fusion) &&
            notice.delay_ms >= 1 && notice.delay_ms <= 30 &&
            notice.hold_ms >= 1 && notice.hold_ms <= 2000) {
            const int64_t now_us = monotonic_us();
            if (now_us >= 0) {
                g_delay_expected_clear_us.store(
                    now_us + static_cast<int64_t>(notice.hold_ms) * 1000,
                    std::memory_order_release);
            }
            g_no_restart_fault.store(true, std::memory_order_release);
        } else if (notice.type ==
                       static_cast<uint32_t>(NoticeType::DelayCleared) &&
                   notice.service ==
                       static_cast<uint32_t>(telemetry::ServiceCode::Fusion)) {
            const int64_t now_us = monotonic_us();
            if (now_us >= 0) {
                g_delay_clear_us.store(now_us, std::memory_order_release);
            }
        }
    }
    return nullptr;
}

inline void push_skip(uint32_t generation, uint32_t index, uint32_t count,
                      telemetry::ReasonCode reason, int64_t mono_us) {
    if (!g_telemetry.active()) {
        return;
    }
    telemetry::Record record = telemetry::make_record(
        telemetry::EventCode::CycleSkipped, telemetry::SourceCode::Control,
        generation, telemetry::SeverityCode::Warn, mono_us);
    record.payload.skipped.first_cycle = index;
    record.payload.skipped.count = count;
    record.payload.skipped.reason = static_cast<uint16_t>(reason);
    (void)g_telemetry.push(record);
}

inline void push_ipc(uint32_t generation, uint32_t request_id, bool attempted,
                     telemetry::IpcResultCode result, int error,
                     int64_t elapsed_us, int64_t mono_us) {
    if (!g_telemetry.active()) {
        return;
    }
    telemetry::Record record = telemetry::make_record(
        telemetry::EventCode::IpcResult, telemetry::SourceCode::Control,
        generation,
        result == telemetry::IpcResultCode::Ok
            ? telemetry::SeverityCode::Info
            : telemetry::SeverityCode::Warn,
        mono_us);
    record.payload.ipc.request_id = request_id;
    record.payload.ipc.peer =
        static_cast<uint8_t>(telemetry::ServiceCode::Fusion);
    record.payload.ipc.result = static_cast<uint8_t>(result);
    record.payload.ipc.error = attempted ? error : ENOTCONN;
    record.payload.ipc.elapsed_us = elapsed_us;
    (void)g_telemetry.push(record);
}

inline void push_cycle(uint32_t generation, uint32_t cycle_index,
                       int64_t release_us, int64_t start_us, int64_t finish_us,
                       int64_t deadline_us, CycleState state, int32_t speed_mm_s,
                       uint32_t request_id, bool has_sample_age,
                       int64_t sample_age_us) {
    if (!g_telemetry.active()) {
        return;
    }
    telemetry::Record record = telemetry::make_record(
        telemetry::EventCode::ControlCycle, telemetry::SourceCode::Control,
        generation, telemetry::SeverityCode::Info, finish_us);
    telemetry::CycleFields& fields = record.payload.cycle;
    fields.cycle_index = cycle_index;
    fields.release_us = release_us;
    fields.start_us = start_us;
    fields.finish_us = finish_us;
    fields.deadline_us = deadline_us;
    fields.output_mode = static_cast<uint8_t>(
        state == CycleState::Normal
            ? telemetry::OutputModeCode::Normal
            : (state == CycleState::Degraded
                   ? telemetry::OutputModeCode::Degraded
                   : telemetry::OutputModeCode::Unavailable));
    fields.output_valid =
        state == CycleState::Normal || state == CycleState::Degraded ? 1 : 0;
    fields.request_id = request_id;
    fields.flags = telemetry::kCycleHasRequest;
    if (has_sample_age) {
        fields.flags |= telemetry::kCycleHasSampleAge;
        fields.sample_age_us = sample_age_us;
    }
    fields.speed_mm_s = speed_mm_s;
    (void)g_telemetry.push(record);
}

inline void push_fallback(uint32_t generation, telemetry::EventCode kind,
                          telemetry::ReasonCode reason, uint32_t cycle_index,
                          int64_t mono_us) {
    if (!g_telemetry.active()) {
        return;
    }
    telemetry::Record record = telemetry::make_record(
        kind, telemetry::SourceCode::Control, generation,
        telemetry::SeverityCode::Warn, mono_us);
    record.payload.fallback.service =
        static_cast<uint8_t>(telemetry::ServiceCode::Control);
    record.payload.fallback.cycle_index = cycle_index;
    record.payload.fallback.reason = static_cast<uint16_t>(reason);
    (void)g_telemetry.push(record);
}

inline void push_recovery_stable(uint32_t envelope_generation,
                                 uint32_t fusion_generation,
                                 uint32_t cycle_index, int64_t mono_us) {
    if (!g_telemetry.active()) {
        return;
    }
    telemetry::Record record = telemetry::make_record(
        telemetry::EventCode::RecoveryStable, telemetry::SourceCode::Control,
        envelope_generation, telemetry::SeverityCode::Info, mono_us);
    record.payload.recovery.service =
        static_cast<uint8_t>(telemetry::ServiceCode::Fusion);
    record.payload.recovery.generation = fusion_generation;
    record.payload.recovery.reason =
        static_cast<uint16_t>(telemetry::ReasonCode::StableCycles3);
    record.payload.recovery.has_fault = 0;
    (void)g_telemetry.push(record);
    push_fallback(envelope_generation, telemetry::EventCode::FallbackExit,
                  telemetry::ReasonCode::Recovered, cycle_index, mono_us);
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
    if (registration.t0_ns <= 0 || registration.upstream_pid <= 0) {
        (void)report_ready(EINVAL);
        return 2;
    }
    const bool crash_mode = registration.mode != kModeBaseline;
    if (crash_mode && registration.mode != kModeProtected &&
        registration.mode != kModeUnprotected) {
        (void)report_ready(EINVAL);
        return 2;
    }
    const bool protected_mode = registration.mode != kModeUnprotected;
    const uint64_t rpc_timeout =
        protected_mode ? kProtectedRpcTimeoutNs : kUnprotectedRpcTimeoutNs;
    const uint32_t generation =
        registration.generation > 0 ? static_cast<uint32_t>(registration.generation)
                                    : static_cast<uint32_t>(kGeneration);

    char fusion_name[64];
    if (!build_run_name(fusion_name, sizeof(fusion_name), run_id, "fusion")) {
        (void)report_ready(EINVAL);
        return 2;
    }

    const SchedRecord sched = request_fifo_priority(10);

    int64_t now_ns = monotonic_ns();
    if (now_ns < 0) {
        (void)report_ready(EINVAL);
        return 2;
    }
    int64_t ready_deadline = registration.t0_ns - 100000000LL;
    if (ready_deadline < now_ns + 50000000LL) {
        ready_deadline = now_ns + 1000000000LL;
    }
    int open_error = 0;
    const int fusion_coid =
        open_endpoint_until(fusion_name, registration.upstream_pid,
                            ready_deadline, &open_error);
    if (fusion_coid < 0) {
        (void)report_ready(open_error);
        return map_permission_exit(open_error);
    }

    EndpointLink fusion_link;
    fusion_link.set_initial(fusion_coid, kGeneration);
    if (!fusion_link.start_discovery(fusion_name, registration.upstream_pid,
                                     kGeneration)) {
        (void)report_ready(EAGAIN);
        fusion_link.shutdown();
        return 2;
    }

    if (report_ready(0) != 0) {
        fusion_link.shutdown();
        return 2;
    }

    if (crash_mode) {
        if (!g_telemetry.configure(kTelemetryFd, run_id,
                                   registration.target_boot_id,
                                   telemetry::SourceCode::Control,
                                   generation) ||
            !g_telemetry.start()) {
            fusion_link.shutdown();
            return 2;
        }
    }

    pthread_t notice = 0;
    bool notice_started = false;
    NoticeContext notice_context;
    notice_context.fd = kNoticeFd;
    notice_context.link = &fusion_link;
    notice_context.run_token = run_token_for(run_id);
    notice_context.generation = generation;
    if (crash_mode) {
        const int notice_rc =
            pthread_create(&notice, nullptr, &notice_thread, &notice_context);
        if (notice_rc != 0) {
            g_telemetry.stop();
            fusion_link.shutdown();
            return 2;
        }
        notice_started = true;
    }

    static EvidenceRecord records[kMaxCycles];
    const int64_t period_ns = kPeriodNs;
    SampleView previous;
    std::memset(&previous, 0, sizeof(previous));
    bool previous_valid = false;
    bool fallback_active = false;
    bool fallback_announced = false;
    bool stable_emitted = false;
    uint32_t stable_generation = 0;
    uint32_t stable_streak = 0;
    size_t executed = 0;
    bool interrupted = false;

    for (size_t i = 0; i < kMaxCycles; ++i) {
        if (stop_requested(supervisor_pid)) {
            interrupted = true;
            break;
        }
        const int64_t release_ns =
            registration.t0_ns + static_cast<int64_t>(i) * period_ns;
        int64_t now = monotonic_ns();
        if (now < 0) {
            record_skip(&records[i], release_ns, -1, EINVAL);
            push_skip(generation, static_cast<uint32_t>(i), 1,
                      telemetry::ReasonCode::ClockError, -1);
            ++executed;
            continue;
        }
        if (now > release_ns + period_ns) {
            record_skip(&records[i], release_ns, now, ETIMEDOUT);
            push_skip(generation, static_cast<uint32_t>(i), 1,
                      telemetry::ReasonCode::LateRelease, now / 1000);
            ++executed;
            continue;
        }
        const int64_t wake_ns =
            release_ns + (i == 0 ? kControlStartupGraceNs : 0);
        if (now < wake_ns) {
            const int sleep_rc = sleep_until(wake_ns);
            if (sleep_rc != 0) {
                record_skip(&records[i], release_ns, monotonic_ns(), sleep_rc);
                push_skip(generation, static_cast<uint32_t>(i), 1,
                          telemetry::ReasonCode::SleepError, monotonic_us());
                ++executed;
                continue;
            }
            now = monotonic_ns();
        }
        const int64_t start_ns = now;
        if (start_ns < 0) {
            record_skip(&records[i], release_ns, -1, EINVAL);
            push_skip(generation, static_cast<uint32_t>(i), 1,
                      telemetry::ReasonCode::ClockError, -1);
            ++executed;
            continue;
        }
        if (start_ns > release_ns + period_ns) {
            record_skip(&records[i], release_ns, start_ns, ETIMEDOUT);
            push_skip(generation, static_cast<uint32_t>(i), 1,
                      telemetry::ReasonCode::LateRelease, start_ns / 1000);
            ++executed;
            continue;
        }

        if (fusion_link.refresh()) {
            previous_valid = false;
        }
        const int coid = fusion_link.coid();
        const uint32_t request_id = request_id_for_cycle(i);
        ControlOutput output = fallback();
        CycleState state = protected_mode ? CycleState::Degraded
                                          : CycleState::Unavailable;
        int cycle_error = ENOTCONN;
        bool rpc_ok = false;
        bool valid_output = false;
        bool has_sample_age = false;
        int64_t sample_age_us = 0;
        int64_t sample_seq = -1;
        int64_t sample_time_us = -1;
        int32_t speed_mm_s = 0;
        telemetry::IpcResultCode ipc_result =
            telemetry::IpcResultCode::NoEndpoint;
        int ipc_error = ENOTCONN;
        int64_t elapsed_us = 0;
        telemetry::ReasonCode invalid_reason =
            telemetry::ReasonCode::InvalidSample;

        if (coid >= 0) {
            const Request request =
                make_request(static_cast<uint16_t>(MessageType::FusionControl),
                             request_id);
            Request generation_request = request;
            generation_request.generation = fusion_link.generation();
            Reply reply;
            std::memset(&reply, 0, sizeof(reply));
            const RpcOutcome outcome =
                rpc_send(coid, &generation_request, sizeof(generation_request),
                         &reply, sizeof(reply), rpc_timeout);
            elapsed_us = outcome.end_ns >= outcome.start_ns
                             ? (outcome.end_ns - outcome.start_ns) / 1000
                             : 0;
            const bool structural =
                outcome.rc >= 0 &&
                reply_structure_ok(
                    reply, outcome.rc,
                    static_cast<uint16_t>(MessageType::FusionControl),
                    request_id, generation_request.generation);
            rpc_ok = structural;
            if (outcome.timer_rc == -1) {
                ipc_result = telemetry::IpcResultCode::Error;
                ipc_error = outcome.timer_err != 0 ? outcome.timer_err : EINVAL;
                cycle_error = ipc_error;
            } else if (outcome.rc < 0) {
                if (outcome.err == ETIMEDOUT) {
                    ipc_result = telemetry::IpcResultCode::Timeout;
                } else if (outcome.err == ESRCH || outcome.err == EBADF ||
                           outcome.err == ENOTCONN || outcome.err == EPIPE) {
                    ipc_result = telemetry::IpcResultCode::PeerGone;
                } else {
                    ipc_result = telemetry::IpcResultCode::Error;
                }
                ipc_error = outcome.err != 0 ? outcome.err : EIO;
                cycle_error = ipc_error;
            } else if (!structural) {
                ipc_result = telemetry::IpcResultCode::BadReply;
                ipc_error = EPROTO;
                cycle_error = EPROTO;
            } else if (reply.status !=
                       static_cast<int32_t>(ReplyStatus::Ok)) {
                if (reply.status ==
                    static_cast<int32_t>(ReplyStatus::NoSample)) {
                    ipc_result = telemetry::IpcResultCode::NoSample;
                    ipc_error = EAGAIN;
                    /* P1-02: Fusion forwards the exact injected Sensor
                     * status when its cached sample is unusable. */
                    switch (static_cast<ReplyStatus>(
                        reply.upstream_status)) {
                    case ReplyStatus::StaleTimestamp:
                        ipc_result =
                            telemetry::IpcResultCode::StaleTimestamp;
                        invalid_reason =
                            telemetry::ReasonCode::StaleTimestamp;
                        break;
                    case ReplyStatus::InvalidStatus:
                        ipc_result =
                            telemetry::IpcResultCode::InvalidStatus;
                        invalid_reason =
                            telemetry::ReasonCode::InvalidStatus;
                        break;
                    case ReplyStatus::ValueAnomaly:
                        ipc_result =
                            telemetry::IpcResultCode::ValueAnomaly;
                        invalid_reason =
                            telemetry::ReasonCode::ValueAnomaly;
                        break;
                    case ReplyStatus::DelayedUpdate:
                        ipc_result =
                            telemetry::IpcResultCode::DelayedUpdate;
                        invalid_reason =
                            telemetry::ReasonCode::DelayedUpdate;
                        break;
                    default:
                        invalid_reason = telemetry::ReasonCode::NoSample;
                        break;
                    }
                } else if (reply.status ==
                           static_cast<int32_t>(ReplyStatus::Stale)) {
                    ipc_result = telemetry::IpcResultCode::Stale;
                    ipc_error = EAGAIN;
                    invalid_reason = telemetry::ReasonCode::Stale;
                } else if (reply.status == static_cast<int32_t>(
                                               ReplyStatus::StaleTimestamp)) {
                    ipc_result =
                        telemetry::IpcResultCode::StaleTimestamp;
                    ipc_error = EAGAIN;
                    invalid_reason = telemetry::ReasonCode::StaleTimestamp;
                } else if (reply.status == static_cast<int32_t>(
                                               ReplyStatus::InvalidStatus)) {
                    ipc_result =
                        telemetry::IpcResultCode::InvalidStatus;
                    ipc_error = EAGAIN;
                    invalid_reason = telemetry::ReasonCode::InvalidStatus;
                } else if (reply.status == static_cast<int32_t>(
                                               ReplyStatus::ValueAnomaly)) {
                    ipc_result =
                        telemetry::IpcResultCode::ValueAnomaly;
                    ipc_error = EAGAIN;
                    invalid_reason = telemetry::ReasonCode::ValueAnomaly;
                } else if (reply.status == static_cast<int32_t>(
                                               ReplyStatus::DelayedUpdate)) {
                    ipc_result =
                        telemetry::IpcResultCode::DelayedUpdate;
                    ipc_error = EAGAIN;
                    invalid_reason = telemetry::ReasonCode::DelayedUpdate;
                } else if (reply.status == static_cast<int32_t>(
                                               ReplyStatus::WrongGeneration)) {
                    ipc_result =
                        telemetry::IpcResultCode::WrongGeneration;
                    ipc_error = EPROTO;
                    invalid_reason =
                        telemetry::ReasonCode::WrongGeneration;
                } else {
                    ipc_result = telemetry::IpcResultCode::Error;
                    ipc_error = EPROTO;
                    invalid_reason = telemetry::ReasonCode::InvalidSample;
                }
                cycle_error = ipc_error;
            } else {
                ipc_result = telemetry::IpcResultCode::Ok;
                ipc_error = 0;
                int64_t receipt_ns = outcome.end_ns;
                if (receipt_ns < 0) {
                    receipt_ns = monotonic_ns();
                }
                const int64_t receipt_us =
                    receipt_ns >= 0 ? receipt_ns / 1000 : -1;
                SampleView view;
                view.sample_seq = reply.sample_seq;
                view.sample_time_us = reply.sample_time_us;
                view.speed_mm_s = reply.speed_mm_s;
                view.generation = reply.generation;
                const SampleCheck check = validate_sample(
                    view, previous_valid ? &previous : nullptr, receipt_us,
                    generation_request.generation);
                if (check == SampleCheck::Ok) {
                    valid_output = true;
                    previous = view;
                    previous_valid = true;
                    sample_seq = view.sample_seq;
                    sample_time_us = view.sample_time_us;
                    speed_mm_s = view.speed_mm_s;
                    if (receipt_us >= view.sample_time_us) {
                        sample_age_us = receipt_us - view.sample_time_us;
                        has_sample_age = true;
                    }
                    cycle_error = 0;
                } else {
                    cycle_error = EINVAL;
                    previous_valid = false;
                    switch (check) {
                    case SampleCheck::Stale:
                        invalid_reason =
                            telemetry::ReasonCode::StaleTimestamp;
                        break;
                    case SampleCheck::InvalidValue:
                        invalid_reason =
                            telemetry::ReasonCode::ValueAnomaly;
                        break;
                    default:
                        invalid_reason =
                            telemetry::ReasonCode::InvalidSample;
                        break;
                    }
                }
            }
            if (outcome.rc < 0 &&
                (outcome.err == ESRCH || outcome.err == EBADF ||
                 outcome.err == ENOTCONN || outcome.err == EPIPE)) {
                fusion_link.mark_failed();
            }
        }

        if (valid_output) {
            state = CycleState::Normal;
            output.speed_mm_s = speed_mm_s;
            output.state = OutputState::Normal;
            output.output_valid = true;
        } else if (protected_mode) {
            output = fallback();
            state = CycleState::Degraded;
            speed_mm_s = output.speed_mm_s;
            sample_seq = -1;
            sample_time_us = -1;
            has_sample_age = false;
            previous_valid = false;
        } else {
            output.speed_mm_s = 0;
            output.state = OutputState::Unavailable;
            output.output_valid = false;
            state = CycleState::Unavailable;
            speed_mm_s = output.speed_mm_s;
            sample_seq = -1;
            sample_time_us = -1;
            has_sample_age = false;
            previous_valid = false;
        }

        const int64_t finish_ns = monotonic_ns();
        const int64_t finish_us =
            finish_ns >= 0 ? finish_ns / 1000 : start_ns / 1000;

        push_ipc(generation, request_id, coid >= 0, ipc_result, ipc_error,
                 elapsed_us, finish_us);
        push_cycle(generation, static_cast<uint32_t>(i), release_ns / 1000,
                   start_ns / 1000, finish_us,
                   (release_ns + kControlDeadlineUs * 1000) / 1000, state,
                   speed_mm_s, request_id, has_sample_age, sample_age_us);

        if (protected_mode) {
            if (valid_output) {
                const uint32_t link_generation = fusion_link.generation();
                const bool delay_run =
                    g_no_restart_fault.load(std::memory_order_acquire);
                if (fallback_active && delay_run) {
                    /*
                     * fusion-delay has no restart: the same Fusion
                     * generation must prove three consecutive valid cycles
                     * after the real clear instant before RECOVERY_STABLE.
                     * Until then fallback stays announced.
                     */
                    int64_t clear_us =
                        g_delay_clear_us.load(std::memory_order_acquire);
                    if (clear_us <= 0) {
                        clear_us = g_delay_expected_clear_us.load(
                            std::memory_order_acquire);
                    }
                    if (!stable_emitted && clear_us > 0 &&
                        finish_us >= clear_us) {
                        if (stable_generation != link_generation) {
                            stable_generation = link_generation;
                            stable_streak = 0;
                        }
                        ++stable_streak;
                        if (stable_streak >= 3) {
                            push_recovery_stable(generation, link_generation,
                                                 static_cast<uint32_t>(i),
                                                 finish_us);
                            stable_emitted = true;
                            fallback_active = false;
                            fallback_announced = false;
                        }
                    }
                } else if (fallback_active && link_generation > 1 &&
                           !stable_emitted) {
                    if (stable_generation != link_generation) {
                        stable_generation = link_generation;
                        stable_streak = 0;
                    }
                    ++stable_streak;
                    if (stable_streak >= 3) {
                        push_recovery_stable(generation, link_generation,
                                             static_cast<uint32_t>(i),
                                             finish_us);
                        stable_emitted = true;
                        fallback_active = false;
                        fallback_announced = false;
                    }
                } else if (fallback_active) {
                    fallback_active = false;
                    if (fallback_announced) {
                        push_fallback(generation,
                                      telemetry::EventCode::FallbackExit,
                                      telemetry::ReasonCode::Recovered,
                                      static_cast<uint32_t>(i), finish_us);
                        fallback_announced = false;
                    }
                }
            } else {
                stable_streak = 0;
                stable_generation = 0;
                fallback_active = true;
                if (!fallback_announced) {
                    telemetry::ReasonCode enter_reason =
                        telemetry::ReasonCode::NoEndpoint;
                    switch (ipc_result) {
                    case telemetry::IpcResultCode::NoEndpoint:
                        enter_reason = telemetry::ReasonCode::NoEndpoint;
                        break;
                    case telemetry::IpcResultCode::Timeout:
                        enter_reason = telemetry::ReasonCode::Timeout;
                        break;
                    case telemetry::IpcResultCode::PeerGone:
                        enter_reason = telemetry::ReasonCode::PeerGone;
                        break;
                    case telemetry::IpcResultCode::BadReply:
                        enter_reason = telemetry::ReasonCode::BadReply;
                        break;
                    case telemetry::IpcResultCode::NoSample:
                        enter_reason = telemetry::ReasonCode::NoSample;
                        break;
                    case telemetry::IpcResultCode::Stale:
                        enter_reason = telemetry::ReasonCode::Stale;
                        break;
                    case telemetry::IpcResultCode::WrongGeneration:
                        enter_reason = telemetry::ReasonCode::WrongGeneration;
                        break;
                    case telemetry::IpcResultCode::StaleTimestamp:
                        enter_reason = telemetry::ReasonCode::StaleTimestamp;
                        break;
                    case telemetry::IpcResultCode::InvalidStatus:
                        enter_reason = telemetry::ReasonCode::InvalidStatus;
                        break;
                    case telemetry::IpcResultCode::ValueAnomaly:
                        enter_reason = telemetry::ReasonCode::ValueAnomaly;
                        break;
                    case telemetry::IpcResultCode::DelayedUpdate:
                        enter_reason = telemetry::ReasonCode::DelayedUpdate;
                        break;
                    case telemetry::IpcResultCode::Ok:
                        enter_reason = invalid_reason;
                        break;
                    case telemetry::IpcResultCode::Error:
                    default:
                        enter_reason = telemetry::ReasonCode::PeerGone;
                        break;
                    }
                    push_fallback(generation,
                                  telemetry::EventCode::FallbackEnter,
                                  enter_reason, static_cast<uint32_t>(i),
                                  finish_us);
                    fallback_announced = true;
                }
            }
        }

        record_cycle(&records[i], release_ns, start_ns,
                     finish_ns >= 0 ? finish_ns : start_ns, state,
                     cycle_error, sample_seq, sample_time_us, speed_mm_s,
                     rpc_ok);
        ++executed;
    }

    if (interrupted || executed < kMaxCycles) {
        int64_t observed = monotonic_ns();
        if (observed < 0) {
            observed = registration.t0_ns;
        }
        if (executed < kMaxCycles) {
            fill_remaining_skips(records, executed, kMaxCycles,
                                 registration.t0_ns, period_ns, observed,
                                 ECANCELED);
            push_skip(generation, static_cast<uint32_t>(executed),
                      static_cast<uint32_t>(kMaxCycles - executed),
                      telemetry::ReasonCode::Canceled, observed / 1000);
        }
        interrupted = true;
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
    fusion_link.shutdown();
    g_telemetry.stop();

    int exit_code = interrupted ? 2 : 0;
    const int dump_rc =
        dump_evidence(STDOUT_FILENO, run_id, "control", records, kMaxCycles);
    if (dump_rc != 0) {
        std::fprintf(stderr, "rl-control evidence write failed: %s (%d)\n",
                     errno_name(dump_rc), dump_rc);
        exit_code = 2;
    }

    uint32_t rpc_ok = 0;
    for (size_t i = 0; i < kMaxCycles; ++i) {
        if (records[i].rpc_ok != 0) {
            ++rpc_ok;
        }
    }
    const Summary summary =
        build_summary(records, kMaxCycles, period_ns / 1000,
                      WorkloadRole::Control, rpc_ok, sched);
    if (report_summary(summary) != 0) {
        exit_code = 2;
    }
    /* Scheduler permission is reported through Summary.sched_error so the
     * supervisor can distinguish a permission blocker from a child crash. */
    return exit_code;
}
