/*
 * Codelab client: connects to the named codelab server, arms a send/reply
 * timer, receives heartbeat pulses, and observes the failure modes used in
 * the ResilienceLab design (ETIMEDOUT, ESRCH, ENOENT).
 *
 * Build:  qcc -Vgcc_ntox86_64 -lang-c++ -Wall -Wextra -std=gnu++17
 * Run:    ./codelab-client <ping|bench|stall|kill|hold> [options]
 */

#include "common.hpp"

#include <cstdlib>
#include <cstring>

using namespace codelab;

namespace {

struct Outcome {
    long rc;
    int timer_rc;
    int err;
    int64_t start_ns;
    int64_t end_ns;
};

void usage(const char* argv0) {
    std::fprintf(stderr,
                 "usage: %s <command> [--name NAME] [--count N] [--period-ms M] [--seconds N]\n"
                 "  ping   send N requests and wait for heartbeat pulses (default N=5)\n"
                 "  bench  send N requests on an absolute M ms period (default N=200, M=10)\n"
                 "  stall  request a late reply; expect ETIMEDOUT, then prove recovery\n"
                 "  kill   ask the server to exit; expect the next send to fail\n"
                 "  hold   connect and sleep, so you can kill this client externally\n",
                 argv0);
}

Outcome rpc(int coid, const Request& request, Reply* reply,
            uint64_t timeout_ns) {
    Outcome outcome;
    outcome.rc = -1;
    outcome.timer_rc = -1;
    outcome.err = 0;
    outcome.start_ns = monotonic_ns();
    outcome.end_ns = -1;

    uint64_t timeout = timeout_ns;
    errno = 0;
    outcome.timer_rc =
        TimerTimeout(CLOCK_MONOTONIC,
                     _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY, nullptr,
                     &timeout, nullptr);
    if (outcome.timer_rc == -1) {
        outcome.err = errno;
        outcome.end_ns = monotonic_ns();
        return outcome;
    }

    errno = 0;
    outcome.rc = MsgSend(coid, &request, sizeof(request), reply, sizeof(*reply));
    outcome.err = outcome.rc < 0 ? errno : 0;
    outcome.end_ns = monotonic_ns();
    return outcome;
}

/* Wait for one heartbeat pulse, ignoring disconnects and other pulses. */
bool wait_heartbeat(int chid, int wait_ms) {
    const int64_t deadline = monotonic_ns() + static_cast<int64_t>(wait_ms) * 1000000LL;
    for (;;) {
        const int64_t now = monotonic_ns();
        if (now < 0 || now >= deadline) {
            return false;
        }
        uint64_t timeout = static_cast<uint64_t>(deadline - now);
        if (TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_RECEIVE, nullptr,
                         &timeout, nullptr) == -1) {
            return false;
        }
        struct _pulse pulse;
        std::memset(&pulse, 0, sizeof(pulse));
        struct _msg_info info;
        std::memset(&info, 0, sizeof(info));
        errno = 0;
        const rcvid_t rcvid = MsgReceive(chid, &pulse, sizeof(pulse), &info);
        if (rcvid == 0) {
            if (pulse.code == kHeartbeatPulse) {
                std::printf("CLB client pulse=HEARTBEAT value=%d\n",
                            static_cast<int>(pulse.value.sival_int));
                std::fflush(stdout);
                return true;
            }
            if (pulse.code == _PULSE_CODE_DISCONNECT) {
                (void)ConnectDetach(pulse.scoid);
            }
            continue;
        }
        if (rcvid == -1 && errno == ETIMEDOUT) {
            return false;
        }
        return false;
    }
}

int open_client(const char* name, int* error_out) {
    errno = 0;
    const int coid = name_open(name, 0);
    if (coid == -1) {
        *error_out = errno;
        return -1;
    }
    *error_out = 0;
    std::printf("CLB client connected name=%s coid=%d pid=%d\n", name, coid,
                static_cast<int>(getpid()));
    std::fflush(stdout);
    return coid;
}

int command_ping(int coid, int pulse_chid, int count) {
    int ok = 0;
    int heartbeats = 0;

    for (int i = 0; i < count; ++i) {
        const Request request = make_request(MsgType::Ping,
                                             static_cast<uint32_t>(i + 1),
                                             pulse_chid);
        Reply reply;
        std::memset(&reply, 0, sizeof(reply));
        const Outcome outcome = rpc(coid, request, &reply, 250000000ULL);
        const int64_t rtt_ns =
            outcome.end_ns >= outcome.start_ns ? outcome.end_ns - outcome.start_ns : -1;
        if (outcome.rc == static_cast<long>(sizeof(Reply)) &&
            reply.magic == kMagic && reply.seq == request.seq) {
            ++ok;
            std::printf("CLB client reply seq=%u server_pid=%d rtt_us=%lld\n",
                        reply.seq, reply.server_pid,
                        static_cast<long long>(rtt_ns / 1000));
        } else {
            std::printf("CLB client reply_failed seq=%u rc=%ld errno=%s (%d)\n",
                        request.seq, outcome.rc, err_name(outcome.err),
                        outcome.err);
        }
        std::fflush(stdout);

        if (wait_heartbeat(pulse_chid, 100)) {
            ++heartbeats;
        }
    }

    const bool pass = ok == count && heartbeats > 0;
    std::printf("CLB client ping ok=%d/%d heartbeats=%d result=%s\n", ok, count,
                heartbeats, pass ? "PASS" : "FAIL");
    return pass ? 0 : 2;
}

int command_bench(int coid, int count, int period_ms) {
    const int64_t period_ns = static_cast<int64_t>(period_ms) * 1000000LL;
    const int64_t t0 = monotonic_ns();
    int ok = 0;
    int misses = 0;
    int64_t rtt_min = -1;
    int64_t rtt_max = -1;
    int64_t jitter_max = 0;

    for (int i = 0; i < count; ++i) {
        const int64_t deadline = t0 + static_cast<int64_t>(i) * period_ns;
        const int sleep_rc = sleep_until(deadline);
        if (sleep_rc != 0) {
            std::printf("CLB client bench sleep_failed index=%d errno=%s (%d)\n",
                        i, err_name(sleep_rc), sleep_rc);
            return 2;
        }

        const Request request = make_request(MsgType::Ping,
                                             static_cast<uint32_t>(i + 1), 0);
        Reply reply;
        std::memset(&reply, 0, sizeof(reply));
        const Outcome outcome = rpc(coid, request, &reply, 250000000ULL);
        if (outcome.rc != static_cast<long>(sizeof(Reply)) ||
            reply.seq != request.seq) {
            std::printf("CLB client bench reply_failed index=%d errno=%s (%d)\n",
                        i, err_name(outcome.err), outcome.err);
            return 2;
        }
        ++ok;

        const int64_t lateness = outcome.start_ns - deadline;
        const int64_t rtt = outcome.end_ns - outcome.start_ns;
        if (lateness > jitter_max) {
            jitter_max = lateness;
        }
        if (rtt_min < 0 || rtt < rtt_min) {
            rtt_min = rtt;
        }
        if (rtt > rtt_max) {
            rtt_max = rtt;
        }
        /* A cycle misses its deadline when work finishes after the next release. */
        if (outcome.end_ns > deadline + period_ns) {
            ++misses;
        }
    }

    std::printf(
        "CLB client bench cycles=%d period_ms=%d rtt_min_us=%lld rtt_max_us=%lld "
        "start_jitter_max_us=%lld misses=%d result=%s\n",
        ok, period_ms, static_cast<long long>(rtt_min / 1000),
        static_cast<long long>(rtt_max / 1000),
        static_cast<long long>(jitter_max / 1000), misses,
        ok == count ? "PASS" : "FAIL");
    return ok == count ? 0 : 2;
}

int command_stall(int coid) {
    Request request = make_request(MsgType::Stall, 1, 0);
    Reply reply;
    std::memset(&reply, 0, sizeof(reply));

    /* The server sleeps longer than this reply timeout. */
    const Outcome timed_out = rpc(coid, request, &reply, 250000000ULL);
    const bool timeout_ok =
        timed_out.rc == -1 && timed_out.err == ETIMEDOUT;
    std::printf("CLB client stall expected=ETIMEDOUT rc=%ld errno=%s (%d) ok=%d\n",
                timed_out.rc, err_name(timed_out.err), timed_out.err,
                timeout_ok ? 1 : 0);
    std::fflush(stdout);

    /* The server is still sleeping; this send waits for it and succeeds. */
    request = make_request(MsgType::Ping, 2, 0);
    std::memset(&reply, 0, sizeof(reply));
    const Outcome recovered = rpc(coid, request, &reply, 1000000000ULL);
    const bool recovery_ok =
        recovered.rc == static_cast<long>(sizeof(Reply)) && reply.seq == 2;
    std::printf("CLB client stall recovery_ok=%d errno=%s (%d)\n",
                recovery_ok ? 1 : 0, err_name(recovered.err), recovered.err);

    const bool pass = timeout_ok && recovery_ok;
    std::printf("CLB client stall result=%s\n", pass ? "PASS" : "FAIL");
    return pass ? 0 : 2;
}

int command_kill(int coid, const char* name) {
    Request request = make_request(MsgType::Kill, 1, 0);
    Reply reply;
    std::memset(&reply, 0, sizeof(reply));
    const Outcome killed = rpc(coid, request, &reply, 1000000000ULL);
    const bool kill_ok = killed.rc == static_cast<long>(sizeof(Reply));
    std::printf("CLB client kill reply_ok=%d errno=%s (%d)\n",
                kill_ok ? 1 : 0, err_name(killed.err), killed.err);
    std::fflush(stdout);

    /*
     * The server detaches its name just after replying. Poll the name for a
     * bounded time so the next send observes a released endpoint rather than
     * racing the server's exit.
     */
    const int64_t deadline = monotonic_ns() + 1000000000LL;
    for (;;) {
        errno = 0;
        const int probe = name_open(name, 0);
        if (probe == -1) {
            break;
        }
        (void)name_close(probe);
        const int64_t now = monotonic_ns();
        if (now < 0 || now >= deadline) {
            break;
        }
        (void)sleep_until(now + 10000000LL);
    }

    request = make_request(MsgType::Ping, 2, 0);
    std::memset(&reply, 0, sizeof(reply));
    const Outcome after = rpc(coid, request, &reply, 250000000ULL);
    const bool gone = after.rc == -1 &&
                      (after.err == ESRCH || after.err == ETIMEDOUT ||
                       after.err == EBADF);
    std::printf("CLB client kill next_send rc=%ld errno=%s (%d) peer_gone=%d\n",
                after.rc, err_name(after.err), after.err, gone ? 1 : 0);
    std::fflush(stdout);

    /* A fresh lookup must also fail once the server has released its name. */
    errno = 0;
    const int reopened = name_open(name, 0);
    const int reopen_err = reopened == -1 ? errno : 0;
    if (reopened >= 0) {
        (void)name_close(reopened);
    }
    std::printf("CLB client kill reopen_ok=%d errno=%s (%d)\n",
                reopened >= 0 ? 1 : 0, err_name(reopen_err), reopen_err);

    const bool pass = kill_ok && gone && reopened == -1;
    std::printf("CLB client kill result=%s\n", pass ? "PASS" : "FAIL");
    return pass ? 0 : 2;
}

int command_hold(int coid, int seconds) {
    std::printf("CLB client hold pid=%d seconds=%d\n",
                static_cast<int>(getpid()), seconds);
    std::fflush(stdout);
    for (int i = 0; i < seconds; ++i) {
        sleep(1);
    }
    (void)coid;
    std::printf("CLB client hold done\n");
    return 0;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) {
        usage(argv[0]);
        return 64;
    }

    const char* command = argv[1];
    const char* name = "codelab-echo";
    int count = 5;
    int period_ms = 10;
    int seconds = 30;

    for (int i = 2; i < argc; ++i) {
        if (std::strcmp(argv[i], "--name") == 0 && i + 1 < argc) {
            name = argv[++i];
        } else if (std::strcmp(argv[i], "--count") == 0 && i + 1 < argc) {
            count = std::atoi(argv[++i]);
        } else if (std::strcmp(argv[i], "--period-ms") == 0 && i + 1 < argc) {
            period_ms = std::atoi(argv[++i]);
        } else if (std::strcmp(argv[i], "--seconds") == 0 && i + 1 < argc) {
            seconds = std::atoi(argv[++i]);
        } else {
            usage(argv[0]);
            return 64;
        }
    }
    if (count <= 0 || period_ms <= 0 || seconds < 0) {
        usage(argv[0]);
        return 64;
    }

    const int pulse_chid = ChannelCreate(0);
    if (pulse_chid == -1) {
        std::fprintf(stderr, "CLB client ChannelCreate failed errno=%s (%d)\n",
                     err_name(errno), errno);
        return 2;
    }

    int open_error = 0;
    const int coid = open_client(name, &open_error);
    if (coid == -1) {
        std::printf("CLB client connect_failed name=%s errno=%s (%d)\n", name,
                    err_name(open_error), open_error);
        (void)ChannelDestroy(pulse_chid);
        return 2;
    }

    int rc = 64;
    if (std::strcmp(command, "ping") == 0) {
        rc = command_ping(coid, pulse_chid, count);
    } else if (std::strcmp(command, "bench") == 0) {
        rc = command_bench(coid, count, period_ms);
    } else if (std::strcmp(command, "stall") == 0) {
        rc = command_stall(coid);
    } else if (std::strcmp(command, "kill") == 0) {
        rc = command_kill(coid, name);
    } else if (std::strcmp(command, "hold") == 0) {
        rc = command_hold(coid, seconds);
    } else {
        usage(argv[0]);
    }

    (void)name_close(coid);
    (void)ChannelDestroy(pulse_chid);
    return rc;
}
