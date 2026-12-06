/*
 * rl-sensor: 10 ms deterministic sample generator with a real cross-process
 * sample.fetch server.  Samples are published to a bounded single-writer
 * slot; the receiver thread serves Fusion and remains available through the
 * common window plus bounded tail.
 */

#include "workload_common.hpp"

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
            if (slot_ok && sample.valid && sample.generation == kGeneration) {
                const int64_t now_us = monotonic_us();
                if (now_us >= 0 && sample.sample_time_us >= 0 &&
                    sample.sample_time_us <= now_us &&
                    now_us - sample.sample_time_us <= kMaxSampleAgeUs) {
                    status = ReplyStatus::Ok;
                } else {
                    status = ReplyStatus::Stale;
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

        SampleSnapshot sample;
        std::memset(&sample, 0, sizeof(sample));
        sample.valid = true;
        sample.sample_seq = static_cast<uint32_t>(i);
        sample.sample_time_us = start_ns / 1000;
        sample.speed_mm_s = sensor_speed_mm_s(sample.sample_seq);
        sample.generation = kGeneration;
        slot.publish(sample);

        const int64_t finish_ns = monotonic_ns();
        record_cycle(&records[i], release_ns, start_ns,
                     finish_ns >= 0 ? finish_ns : start_ns, CycleState::Valid,
                     0, static_cast<int64_t>(sample.sample_seq),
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
