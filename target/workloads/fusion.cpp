/*
 * rl-fusion: 20 ms bounded fetch from Sensor and cached answer for Control.
 * The receiver thread serves Control from the cache; the discovery thread
 * owns reconnection and coid retirement so the cycle thread never performs
 * name lookups.
 *
 * In fusion-crash mode this process is the fault target.  It owns a
 * generation, sends a 50 ms supervisor heartbeat, and its first cycle after
 * a restart starts at the current release index (never re-runs the past).
 * In fusion-delay mode the same binary instead arms a bounded reply window
 * from the supervisor notice pipe: replies are parked in a fixed pending
 * ring and released after the declared delay; heartbeat and receive loop
 * never block.
 */

#include "workload_common.hpp"

#include <fcntl.h>
#include <poll.h>
#include <sys/neutrino.h>

#include <atomic>
#include <cstdio>
#include <cstring>

namespace {

using namespace rl;

/* One-cycle startup grace: the first fetch starts after the Sensor's
 * first 10 ms sample (released at the same T0) has been published.
 * The cycle still finishes well inside its 20 ms window. */
inline constexpr int64_t kFusionStartupGraceNs = 1000000LL;

std::atomic<bool> g_server_stop{false};
std::atomic<bool> g_heartbeat_stop{false};
std::atomic<int32_t> g_expected_peer{0};
/* P1-02: exact reason from the last non-Ok Sensor fetch, forwarded to
 * Control only when the cached sample is unusable.  Zero means "none". */
std::atomic<int32_t> g_last_sensor_status{0};
telemetry::Daemon g_telemetry;

/* --------------------------------------------------------------------- */
/* fusion-delay: bounded pending-reply window                            */
/* --------------------------------------------------------------------- */

/*
 * The supervisor arms one fixed window through the notice pipe.  While the
 * window is active, the server thread moves each validated reply into this
 * fixed SPSC ring instead of blocking; one non-critical thread replies when
 * the per-request delay matures.  The receive loop, heartbeat and clock
 * never block.  A reply that matures after the client's timeout fails with
 * ESRCH and is recorded as LATE_REPLY with its original request_id, which is
 * the proof that the client's timeout fired in the REPLY phase.
 */
inline constexpr uint32_t kDelayPendingCapacity = 256;
inline constexpr int64_t kDelayMaxWindowNs = 2000000000LL;
inline constexpr int32_t kDelayMaxMs = 30;
inline constexpr const char* kDelayFaultId = "delay-1";

struct PendingReply {
    rcvid_t rcvid;
    uint32_t request_id;
    int64_t received_us;
    int64_t due_ns;
    Reply reply;
};

/* 0 = idle, 1 = active, 2 = cleared. */
std::atomic<int> g_delay_state{0};
std::atomic<int> g_delay_coid{-1};
std::atomic<int64_t> g_delay_end_ns{0};
std::atomic<int64_t> g_delay_step_ns{0};
std::atomic<uint32_t> g_delay_generation{0};
std::atomic<bool> g_delay_stop{false};
SpscRing<PendingReply, kDelayPendingCapacity> g_pending_replies;

void push_ipc_result(uint32_t generation, uint32_t request_id,
                     telemetry::IpcResultCode result, int error,
                     int64_t elapsed_us, int64_t mono_us) {
    if (!g_telemetry.active()) {
        return;
    }
    telemetry::Record record = telemetry::make_record(
        telemetry::EventCode::IpcResult, telemetry::SourceCode::Fusion,
        generation, telemetry::SeverityCode::Warn, mono_us);
    record.payload.ipc.request_id = request_id;
    record.payload.ipc.peer =
        static_cast<uint8_t>(telemetry::ServiceCode::Control);
    record.payload.ipc.result = static_cast<uint8_t>(result);
    record.payload.ipc.error = error;
    record.payload.ipc.elapsed_us = elapsed_us;
    (void)g_telemetry.push(record);
}

void push_fault(uint32_t generation, telemetry::EventCode kind,
                telemetry::ReasonCode reason, bool has_actual,
                int64_t actual_us, int64_t mono_us) {
    if (!g_telemetry.active()) {
        return;
    }
    telemetry::Record record = telemetry::make_record(
        kind, telemetry::SourceCode::Fusion, generation,
        telemetry::SeverityCode::Warn, mono_us);
    record.payload.fault.type =
        static_cast<uint8_t>(telemetry::FaultTypeCode::IpcDelay);
    record.payload.fault.target =
        static_cast<uint8_t>(telemetry::SourceCode::Fusion);
    record.payload.fault.has_actual = has_actual ? 1 : 0;
    record.payload.fault.reason = static_cast<uint16_t>(reason);
    record.payload.fault.actual_time_us = actual_us;
    std::memset(record.payload.fault.fault_id, 0,
                sizeof(record.payload.fault.fault_id));
    std::memcpy(record.payload.fault.fault_id, kDelayFaultId,
                std::strlen(kDelayFaultId) + 1);
    (void)g_telemetry.push(record);
}

void send_delay_ack(int pulse_code, uint32_t generation) {
    const int coid = g_delay_coid.load(std::memory_order_acquire);
    if (coid >= 0) {
        (void)MsgSendPulse(coid, SIGEV_PULSE_PRIO_INHERIT, pulse_code,
                           static_cast<int>(generation));
    }
}

/* One-shot transition out of the active window. */
void clear_delay_window(telemetry::ReasonCode reason) {
    int expected = 1;
    if (!g_delay_state.compare_exchange_strong(expected, 2,
                                               std::memory_order_acq_rel)) {
        return;
    }
    int64_t now_ns = monotonic_ns();
    const int64_t end_ns = g_delay_end_ns.load(std::memory_order_acquire);
    if (now_ns < end_ns) {
        now_ns = end_ns;
    }
    if (now_ns < 0) {
        now_ns = 0;
    }
    const int64_t actual_us = now_ns / 1000;
    const uint32_t generation =
        g_delay_generation.load(std::memory_order_acquire);
    push_fault(generation, telemetry::EventCode::FaultCleared, reason, false,
               actual_us, actual_us);
    send_delay_ack(kDelayClearedPulse, generation);
}

void* delay_reply_thread(void* argument) {
    (void)argument;
    struct sched_param parameter = {};
    (void)pthread_setschedparam(pthread_self(), SCHED_OTHER, &parameter);
    PendingReply current{};
    bool have_current = false;
    while (!g_delay_stop.load(std::memory_order_acquire)) {
        if (g_delay_state.load(std::memory_order_acquire) == 1) {
            const int64_t now_ns = monotonic_ns();
            if (now_ns >= 0 &&
                now_ns >= g_delay_end_ns.load(std::memory_order_acquire)) {
                clear_delay_window(telemetry::ReasonCode::HoldExpired);
            }
        }
        if (!have_current) {
            if (!g_pending_replies.pop(&current)) {
                const int64_t now_ns = monotonic_ns();
                int64_t wake_ns = now_ns >= 0 ? now_ns + 2000000LL : 0;
                if (g_delay_state.load(std::memory_order_acquire) == 1) {
                    const int64_t end_ns =
                        g_delay_end_ns.load(std::memory_order_acquire);
                    if (wake_ns > end_ns || wake_ns == 0) {
                        wake_ns = end_ns;
                    }
                }
                if (wake_ns > 0) {
                    (void)sleep_until(wake_ns);
                }
                continue;
            }
            have_current = true;
        }
        const int64_t now_ns = monotonic_ns();
        if (now_ns < current.due_ns) {
            int64_t wake_ns = now_ns + 2000000LL;
            if (wake_ns > current.due_ns) {
                wake_ns = current.due_ns;
            }
            (void)sleep_until(wake_ns);
            continue;
        }
        errno = 0;
        const int reply_rc =
            MsgReply(current.rcvid, static_cast<long>(sizeof(Reply)),
                     &current.reply, sizeof(current.reply));
        const int reply_error = errno;
        if (reply_rc < 0) {
            const int64_t observed_ns = monotonic_ns();
            const int64_t observed_us =
                observed_ns >= 0 ? observed_ns / 1000 : current.received_us;
            int64_t elapsed_us = observed_us - current.received_us;
            if (elapsed_us < 0) {
                elapsed_us = 0;
            }
            push_ipc_result(
                g_delay_generation.load(std::memory_order_acquire),
                current.request_id,
                reply_error == ESRCH ? telemetry::IpcResultCode::LateReply
                                     : telemetry::IpcResultCode::Error,
                reply_error != 0 ? reply_error : EIO, elapsed_us,
                observed_us);
        }
        have_current = false;
    }
    return nullptr;
}

struct DelayNoticeContext {
    const char* run_id;
    uint32_t generation;
};

void* delay_notice_thread(void* argument) {
    struct sched_param parameter = {};
    (void)pthread_setschedparam(pthread_self(), SCHED_OTHER, &parameter);
    auto* context = static_cast<DelayNoticeContext*>(argument);
    const uint64_t token = run_token_for(context->run_id);
    const uint32_t generation = context->generation;
    while (!g_delay_stop.load(std::memory_order_acquire)) {
        struct pollfd descriptor;
        descriptor.fd = kNoticeFd;
        descriptor.events = POLLIN;
        descriptor.revents = 0;
        const int ready = poll(&descriptor, 1, 20);
        if (ready < 0 && errno == EINTR) {
            continue;
        }
        if (ready == 0) {
            continue;
        }
        if (ready < 0) {
            break;
        }
        SupervisionNotice notice;
        std::memset(&notice, 0, sizeof(notice));
        const int read_error =
            read_all_timeout(kNoticeFd, &notice, sizeof(notice), 100);
        if (read_error != 0) {
            break;
        }
        if (notice.type != static_cast<uint32_t>(NoticeType::DelayWindow) ||
            notice.service !=
                static_cast<uint32_t>(telemetry::ServiceCode::Fusion) ||
            notice.generation != generation || notice.run_token != token) {
            continue;
        }
        if (notice.delay_ms < 1 || notice.delay_ms > kDelayMaxMs ||
            notice.hold_ms < 1 || notice.hold_ms > 2000) {
            continue;
        }
        if (g_delay_state.load(std::memory_order_acquire) != 0) {
            continue; /* one window per run; duplicate notices are ignored */
        }
        const int64_t now_ns = monotonic_ns();
        if (now_ns < 0) {
            continue;
        }
        int64_t step_ns = static_cast<int64_t>(notice.delay_ms) * 1000000LL;
        int64_t end_ns = now_ns + static_cast<int64_t>(notice.hold_ms) * 1000000LL;
        if (end_ns - now_ns > kDelayMaxWindowNs) {
            end_ns = now_ns + kDelayMaxWindowNs;
        }
        g_delay_step_ns.store(step_ns, std::memory_order_release);
        g_delay_end_ns.store(end_ns, std::memory_order_release);
        g_delay_generation.store(generation, std::memory_order_release);
        int expected = 0;
        if (!g_delay_state.compare_exchange_strong(expected, 1,
                                                   std::memory_order_acq_rel)) {
            continue;
        }
        const int64_t actual_us = now_ns / 1000;
        push_fault(generation, telemetry::EventCode::FaultApplied,
                   telemetry::ReasonCode::FaultApplied, true, actual_us,
                   actual_us);
        send_delay_ack(kDelayAppliedPulse, generation);
    }
    /* Supervisor stop or pipe close: cancel any still-active window. */
    clear_delay_window(telemetry::ReasonCode::Canceled);
    return nullptr;
}


struct HeartbeatContext {
    int coid;
    uint32_t generation;
};

void* heartbeat_thread(void* argument) {
    auto* context = static_cast<HeartbeatContext*>(argument);
    int64_t next_ns = monotonic_ns();
    if (next_ns < 0) {
        return nullptr;
    }
    while (!g_heartbeat_stop.load(std::memory_order_acquire)) {
        next_ns += 50000000LL;
        const int sleep_rc = sleep_until(next_ns);
        if (sleep_rc != 0 && sleep_rc != EINTR) {
            break;
        }
        if (MsgSendPulse(context->coid, SIGEV_PULSE_PRIO_INHERIT,
                         kFusionHeartbeatPulse,
                         static_cast<int>(context->generation)) != 0) {
            break;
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
        telemetry::EventCode::CycleSkipped, telemetry::SourceCode::Fusion,
        generation, telemetry::SeverityCode::Warn, mono_us);
    record.payload.skipped.first_cycle = index;
    record.payload.skipped.count = count;
    record.payload.skipped.reason = static_cast<uint16_t>(reason);
    (void)g_telemetry.push(record);
}

struct FusionContext {
    ServerChannel* channel;
    SampleSlot* cache;
    uint32_t generation;
};

void* fusion_server(void* argument) {
    auto* context = static_cast<FusionContext*>(argument);
    run_server_loop(
        context->channel, &g_expected_peer, &g_server_stop,
        [context](rcvid_t rcvid, const Request& request,
                  const struct _msg_info& info, pid_t expected_peer) {
            if (!request_structure_ok(
                    request, static_cast<long>(info.msglen), info,
                    static_cast<uint16_t>(MessageType::FusionControl),
                    expected_peer, context->generation)) {
                (void)MsgError(rcvid, EINVAL);
                return;
            }
            SampleSnapshot sample{};
            const bool cache_ok = context->cache->read(&sample);
            ReplyStatus status = ReplyStatus::NoSample;
            int32_t upstream_status = 0;
            if (cache_ok && sample.valid && sample.generation == kGeneration) {
                const int64_t now_us = monotonic_us();
                if (now_us >= 0 && sample.sample_time_us >= 0 &&
                    sample.sample_time_us <= now_us &&
                    now_us - sample.sample_time_us <= kMaxSampleAgeUs) {
                    status = ReplyStatus::Ok;
                } else {
                    status = ReplyStatus::Stale;
                }
            } else if (cache_ok && sample.generation == kGeneration) {
                /* P1-02: the cached sample carries the injected sensor
                 * fault; Control receives NoSample plus the exact upstream
                 * status so its FALLBACK_ENTER names the real reason. */
                upstream_status = static_cast<int32_t>(reply_status_for_fault(
                    static_cast<SampleFault>(sample.injected)));
            }
            Reply reply;
            fill_reply(&reply, static_cast<uint16_t>(MessageType::FusionControl),
                       request.request_id, status,
                       cache_ok ? sample : SampleSnapshot{},
                       context->generation, upstream_status);
            if (g_delay_state.load(std::memory_order_acquire) == 1) {
                const int64_t now_ns = monotonic_ns();
                const int64_t end_ns =
                    g_delay_end_ns.load(std::memory_order_acquire);
                const int64_t step_ns =
                    g_delay_step_ns.load(std::memory_order_acquire);
                if (now_ns >= 0 && step_ns > 0 && now_ns < end_ns) {
                    PendingReply pending;
                    pending.rcvid = rcvid;
                    pending.request_id = request.request_id;
                    pending.received_us = now_ns / 1000;
                    pending.due_ns = now_ns + step_ns;
                    pending.reply = reply;
                    if (g_pending_replies.push(pending)) {
                        return;
                    }
                    /* Bounded state exhausted: serve immediately and log the
                     * overflow instead of dropping the request silently. */
                    push_ipc_result(context->generation, request.request_id,
                                    telemetry::IpcResultCode::DelayOverflow,
                                    ENOMEM, 0, now_ns / 1000);
                }
            }
            (void)MsgReply(rcvid, static_cast<long>(sizeof(Reply)), &reply,
                           sizeof(reply));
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
    const int wire_error = read_registration(&registration);
    if (wire_error != 0) {
        (void)report_ready(wire_error);
        return 2;
    }
    if (registration.t0_ns <= 0 || registration.upstream_pid <= 0 ||
        registration.downstream_pid <= 0) {
        (void)report_ready(EINVAL);
        return 2;
    }
    const bool crash_mode = registration.mode != kModeBaseline;
    if (crash_mode && registration.mode != kModeProtected &&
        registration.mode != kModeUnprotected) {
        (void)report_ready(EINVAL);
        return 2;
    }
    const uint32_t generation =
        registration.generation > 0 ? static_cast<uint32_t>(registration.generation)
                                    : static_cast<uint32_t>(kGeneration);
    /*
     * The delay hook is armed only when the supervisor actually attached
     * both fixed control descriptors; baseline and fusion-crash runs leave
     * them closed.  The heartbeat is only enabled when the supervisor
     * registered a live health channel (fusion-crash).
     */
    const bool heartbeat_mode =
        crash_mode && registration.supervisor_chid > 0 &&
        (registration.reserved & kRegistrationHeartbeat) != 0;
    const bool delay_mode =
        crash_mode && generation == 1 &&
        (registration.reserved & kRegistrationDelayControl) != 0 &&
        fcntl(kNoticeFd, F_GETFD) >= 0;

    char sensor_name[64];
    char fusion_name[64];
    if (!build_run_name(sensor_name, sizeof(sensor_name), run_id, "sensor") ||
        !build_run_name(fusion_name, sizeof(fusion_name), run_id, "fusion")) {
        (void)report_ready(EINVAL);
        return 2;
    }

    ServerChannel channel;
    int create_error = 0;
    if (!channel.create(fusion_name, &create_error)) {
        (void)report_ready(create_error);
        return map_permission_exit(create_error);
    }

    SampleSlot cache;
    FusionContext context;
    context.channel = &channel;
    context.cache = &cache;
    context.generation = generation;
    g_expected_peer.store(registration.downstream_pid,
                          std::memory_order_release);

    const SchedRecord sched = request_fifo_priority(10);

    pthread_t server_thread;
    const int thread_create =
        pthread_create(&server_thread, nullptr, &fusion_server, &context);
    if (thread_create != 0) {
        (void)report_ready(thread_create);
        channel.destroy();
        return 2;
    }

    int heartbeat_coid = -1;
    if (heartbeat_mode || delay_mode) {
        heartbeat_coid = ConnectAttach(0, supervisor_pid,
                                       registration.supervisor_chid, 0, 0);
        if (heartbeat_coid < 0) {
            const int heartbeat_error = errno != 0 ? errno : EINVAL;
            (void)report_ready(heartbeat_error);
            g_server_stop.store(true, std::memory_order_release);
            (void)pthread_join(server_thread, nullptr);
            channel.destroy();
            return map_permission_exit(heartbeat_error);
        }
        g_delay_coid.store(heartbeat_coid, std::memory_order_release);
    }

    /*
     * Publish first, then open upstream.  Readiness can therefore never
     * deadlock with Sensor, which publishes before it opens anything.
     */
    int64_t now_ns = monotonic_ns();
    if (now_ns < 0) {
        (void)report_ready(EINVAL);
        g_server_stop.store(true, std::memory_order_release);
        (void)pthread_join(server_thread, nullptr);
        if (heartbeat_coid >= 0) {
            (void)ConnectDetach(heartbeat_coid);
        }
        channel.destroy();
        return 2;
    }
    int64_t ready_deadline = registration.t0_ns - 100000000LL;
    if (ready_deadline < now_ns + 50000000LL) {
        ready_deadline = now_ns + 1000000000LL;
    }
    int open_error = 0;
    const int sensor_coid =
        open_endpoint_until(sensor_name, registration.upstream_pid,
                            ready_deadline, &open_error);
    if (sensor_coid < 0) {
        (void)report_ready(open_error);
        g_server_stop.store(true, std::memory_order_release);
        (void)pthread_join(server_thread, nullptr);
        if (heartbeat_coid >= 0) {
            (void)ConnectDetach(heartbeat_coid);
        }
        channel.destroy();
        return map_permission_exit(open_error);
    }

    EndpointLink sensor_link;
    sensor_link.set_initial(sensor_coid, kGeneration);
    if (!sensor_link.start_discovery(sensor_name, registration.upstream_pid,
                                     kGeneration)) {
        (void)report_ready(EAGAIN);
        sensor_link.shutdown();
        g_server_stop.store(true, std::memory_order_release);
        (void)pthread_join(server_thread, nullptr);
        if (heartbeat_coid >= 0) {
            (void)ConnectDetach(heartbeat_coid);
        }
        channel.destroy();
        return 2;
    }

    if (report_ready(0) != 0) {
        sensor_link.shutdown();
        g_server_stop.store(true, std::memory_order_release);
        (void)pthread_join(server_thread, nullptr);
        if (heartbeat_coid >= 0) {
            (void)ConnectDetach(heartbeat_coid);
        }
        channel.destroy();
        return 2;
    }

    if (crash_mode) {
        if (!g_telemetry.configure(kTelemetryFd, run_id,
                                   registration.target_boot_id,
                                   telemetry::SourceCode::Fusion, generation) ||
            !g_telemetry.start()) {
            sensor_link.shutdown();
            g_server_stop.store(true, std::memory_order_release);
            (void)pthread_join(server_thread, nullptr);
            if (heartbeat_coid >= 0) {
                (void)ConnectDetach(heartbeat_coid);
            }
            channel.destroy();
            return 2;
        }
    }

    HeartbeatContext heartbeat_context;
    heartbeat_context.coid = heartbeat_coid;
    heartbeat_context.generation = generation;
    pthread_t heartbeat = 0;
    bool heartbeat_started = false;
    if (heartbeat_mode) {
        const int heartbeat_rc = pthread_create(
            &heartbeat, nullptr, &heartbeat_thread, &heartbeat_context);
        if (heartbeat_rc != 0) {
            g_telemetry.stop();
            sensor_link.shutdown();
            g_server_stop.store(true, std::memory_order_release);
            (void)pthread_join(server_thread, nullptr);
            if (heartbeat_coid >= 0) {
                (void)ConnectDetach(heartbeat_coid);
            }
            channel.destroy();
            return 2;
        }
        heartbeat_started = true;
    }

    DelayNoticeContext delay_context;
    delay_context.run_id = run_id;
    delay_context.generation = generation;
    pthread_t delay_notice = 0;
    pthread_t delay_reply = 0;
    bool delay_started = false;
    if (delay_mode) {
        if (pthread_create(&delay_reply, nullptr, &delay_reply_thread,
                           nullptr) != 0) {
            g_telemetry.stop();
            sensor_link.shutdown();
            g_server_stop.store(true, std::memory_order_release);
            (void)pthread_join(server_thread, nullptr);
            if (heartbeat_coid >= 0) {
                (void)ConnectDetach(heartbeat_coid);
            }
            channel.destroy();
            return 2;
        }
        if (pthread_create(&delay_notice, nullptr, &delay_notice_thread,
                           &delay_context) != 0) {
            g_delay_stop.store(true, std::memory_order_release);
            (void)pthread_join(delay_reply, nullptr);
            g_telemetry.stop();
            sensor_link.shutdown();
            g_server_stop.store(true, std::memory_order_release);
            (void)pthread_join(server_thread, nullptr);
            if (heartbeat_coid >= 0) {
                (void)ConnectDetach(heartbeat_coid);
            }
            channel.destroy();
            return 2;
        }
        delay_started = true;
    }

    static EvidenceRecord records[kFusionCycles];
    const int64_t period_ns = kFusionPeriodNs;
    size_t first_index = 0;
    if (generation > 1) {
        const int64_t now = monotonic_ns();
        if (now > registration.t0_ns) {
            const int64_t elapsed = now - registration.t0_ns;
            const int64_t cycles =
                (elapsed + period_ns - 1) / period_ns; /* ceil */
            /* Skip one more boundary so the first release is unambiguously
             * after the supervisor recorded PROCESS_STARTED for this
             * generation. */
            first_index = static_cast<size_t>(cycles + 1);
            if (first_index > kFusionCycles) {
                first_index = kFusionCycles;
            }
        }
    }

    SampleView previous;
    std::memset(&previous, 0, sizeof(previous));
    bool previous_valid = false;
    size_t executed = first_index;
    bool interrupted = false;

    for (size_t i = first_index; i < kFusionCycles; ++i) {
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
                      telemetry::ReasonCode::LateRelease,
                      now >= 0 ? now / 1000 : -1);
            ++executed;
            continue;
        }
        const int64_t wake_ns =
            release_ns +
            (i == first_index ? kFusionStartupGraceNs : 0);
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

        if (sensor_link.refresh()) {
            previous_valid = false;
            SampleSnapshot invalidated;
            std::memset(&invalidated, 0, sizeof(invalidated));
            invalidated.generation = kGeneration;
            cache.publish(invalidated);
        }
        const int coid = sensor_link.coid();
        CycleState state = CycleState::Invalid;
        int cycle_error = ENOTCONN;
        bool rpc_ok = false;
        SampleSnapshot fetched;
        std::memset(&fetched, 0, sizeof(fetched));

        if (coid >= 0) {
            const Request request =
                make_request(static_cast<uint16_t>(MessageType::SensorFetch),
                             request_id_for_cycle(i));
            Reply reply;
            std::memset(&reply, 0, sizeof(reply));
            const RpcOutcome outcome =
                rpc_send(coid, &request, sizeof(request), &reply,
                         sizeof(reply), kProtectedRpcTimeoutNs);
            const bool structural =
                outcome.rc >= 0 &&
                reply_structure_ok(
                    reply, outcome.rc,
                    static_cast<uint16_t>(MessageType::SensorFetch),
                    request.request_id, kGeneration);
            rpc_ok = structural;
            if (structural &&
                reply.status == static_cast<int32_t>(ReplyStatus::Ok)) {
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
                    kGeneration);
                if (check == SampleCheck::Ok) {
                    state = CycleState::Valid;
                    cycle_error = 0;
                    previous = view;
                    previous_valid = true;
                    fetched.valid = true;
                    fetched.sample_seq = view.sample_seq;
                    fetched.sample_time_us = view.sample_time_us;
                    fetched.speed_mm_s = view.speed_mm_s;
                    fetched.generation = view.generation;
                    g_last_sensor_status.store(0, std::memory_order_release);
                } else {
                    cycle_error = EINVAL;
                    previous_valid = false;
                    fetched.injected = static_cast<uint8_t>(
                        check == SampleCheck::Stale ? SampleFault::StaleTimestamp
                                                    : SampleFault::ValueAnomaly);
                    g_last_sensor_status.store(
                        static_cast<int32_t>(reply_status_for_fault(
                            static_cast<SampleFault>(fetched.injected))),
                        std::memory_order_release);
                }
            } else if (structural) {
                cycle_error = EAGAIN;
                const ReplyStatus upstream =
                    static_cast<ReplyStatus>(reply.status);
                const SampleFault fault = fault_for_reply_status(upstream);
                if (fault != SampleFault::None) {
                    fetched.injected = static_cast<uint8_t>(fault);
                    g_last_sensor_status.store(reply.status,
                                               std::memory_order_release);
                } else if (upstream == ReplyStatus::Stale) {
                    fetched.injected =
                        static_cast<uint8_t>(SampleFault::StaleTimestamp);
                    g_last_sensor_status.store(reply.status,
                                               std::memory_order_release);
                }
            } else {
                cycle_error = outcome.rc < 0 ? outcome.err : EPROTO;
            }
            if (outcome.rc < 0 &&
                (outcome.err == ESRCH || outcome.err == EBADF ||
                 outcome.err == ENOTCONN || outcome.err == EPIPE)) {
                sensor_link.mark_failed();
            }
        }

        if (state != CycleState::Valid) {
            const uint8_t injected = fetched.injected;
            std::memset(&fetched, 0, sizeof(fetched));
            fetched.valid = false;
            fetched.generation = kGeneration;
            fetched.injected = injected;
        }
        cache.publish(fetched);

        const int64_t finish_ns = monotonic_ns();
        record_cycle(&records[i], release_ns, start_ns,
                     finish_ns >= 0 ? finish_ns : start_ns, state,
                     cycle_error,
                     fetched.valid ? static_cast<int64_t>(fetched.sample_seq)
                                   : -1,
                     fetched.valid ? fetched.sample_time_us : -1,
                     fetched.valid ? fetched.speed_mm_s : -1, rpc_ok);
        ++executed;
    }

    if (interrupted || executed < kFusionCycles) {
        int64_t observed = monotonic_ns();
        if (observed < 0) {
            observed = registration.t0_ns;
        }
        if (executed < kFusionCycles) {
            fill_remaining_skips(records, executed, kFusionCycles,
                                 registration.t0_ns, period_ns, observed,
                                 ECANCELED);
            push_skip(generation, static_cast<uint32_t>(executed),
                      static_cast<uint32_t>(kFusionCycles - executed),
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

    if (delay_started) {
        g_delay_stop.store(true, std::memory_order_release);
        (void)pthread_join(delay_reply, nullptr);
        (void)pthread_join(delay_notice, nullptr);
    }
    /*
     * The heartbeat must stay alive through evidence dump, summary report
     * and process teardown.  The supervisor treats three missed 50 ms
     * pulses (150 ms) as a dead Fusion; stopping the heartbeat before the
     * dump makes a healthy child look dead for the duration of the teardown
     * (under QEMU/TCG this reliably exceeded 150 ms) and the supervisor
     * killed it before the generation-2 summary arrived, producing
     * `run-incomplete` instead of a completed protected run.
     */
    g_server_stop.store(true, std::memory_order_release);
    (void)pthread_join(server_thread, nullptr);
    sensor_link.shutdown();
    channel.destroy();

    g_telemetry.stop();

    int exit_code = interrupted ? 2 : 0;
    const int dump_rc =
        dump_evidence_range(STDOUT_FILENO, run_id, "fusion", records,
                            first_index, kFusionCycles);
    if (dump_rc != 0) {
        std::fprintf(stderr, "rl-fusion evidence write failed: %s (%d)\n",
                     errno_name(dump_rc), dump_rc);
        exit_code = 2;
    }

    uint32_t rpc_ok = 0;
    for (size_t i = first_index; i < kFusionCycles; ++i) {
        if (records[i].rpc_ok != 0) {
            ++rpc_ok;
        }
    }
    const Summary summary =
        build_summary_range(records, first_index, kFusionCycles,
                            period_ns / 1000, WorkloadRole::Fusion, rpc_ok,
                            sched);
    if (report_summary(summary) != 0) {
        exit_code = 2;
    }
    if (heartbeat_started) {
        g_heartbeat_stop.store(true, std::memory_order_release);
        (void)pthread_join(heartbeat, nullptr);
    }
    if (heartbeat_coid >= 0) {
        (void)ConnectDetach(heartbeat_coid);
    }
    /* Scheduler permission is reported through Summary.sched_error so the
     * supervisor can distinguish a permission blocker from a child crash. */
    return exit_code;
}
