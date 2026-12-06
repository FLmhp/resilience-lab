/*
 * Codelab server: a named QNX channel that answers fixed-width requests,
 * emits heartbeat pulses, reports client disconnects, and can be stopped by
 * a request so the client can observe ESRCH on the next send.
 *
 * Build:  qcc -Vgcc_ntox86_64 -lang-c++ -Wall -Wextra -std=gnu++17
 * Run:    ./codelab-server [--name NAME] [--stall-ms N]
 */

#include "common.hpp"

#include <cstdlib>
#include <cstring>

using namespace codelab;

namespace {

void usage(const char* argv0) {
    std::fprintf(stderr,
                 "usage: %s [--name NAME] [--stall-ms N]\n"
                 "  NAME       service name (default codelab-echo)\n"
                 "  --stall-ms delay before replying to a Stall request (default 500)\n",
                 argv0);
}

const char* type_name(uint16_t type) {
    switch (static_cast<MsgType>(type)) {
    case MsgType::Ping: return "PING";
    case MsgType::Stall: return "STALL";
    case MsgType::Kill: return "KILL";
    default: return "UNKNOWN";
    }
}

}  // namespace

int main(int argc, char** argv) {
    const char* name = "codelab-echo";
    int stall_ms = 500;

    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--name") == 0 && i + 1 < argc) {
            name = argv[++i];
        } else if (std::strcmp(argv[i], "--stall-ms") == 0 && i + 1 < argc) {
            stall_ms = std::atoi(argv[++i]);
            if (stall_ms < 0) {
                stall_ms = 0;
            }
        } else {
            usage(argv[0]);
            return 64;
        }
    }

    /*
     * Three explicit steps, matching target/common/ipc.hpp:
     *   ChannelCreate -> dispatch_create_channel -> name_attach.
     * _NTO_CHF_DISCONNECT delivers a pulse when a client connection dies.
     */
    const int chid = ChannelCreate(_NTO_CHF_DISCONNECT);
    if (chid == -1) {
        std::fprintf(stderr, "CLB server ChannelCreate failed errno=%s (%d)\n",
                     err_name(errno), errno);
        return 2;
    }
    dispatch_t* dpp = dispatch_create_channel(chid, 0);
    if (dpp == nullptr) {
        const int err = errno;
        (void)ChannelDestroy(chid);
        std::fprintf(stderr,
                     "CLB server dispatch_create_channel failed errno=%s (%d)\n",
                     err_name(err), err);
        return 2;
    }
    name_attach_t* attach = name_attach(dpp, name, 0);
    if (attach == nullptr) {
        const int err = errno;
        (void)dispatch_destroy(dpp);
        std::fprintf(stderr, "CLB server name_attach failed name=%s errno=%s (%d)\n",
                     name, err_name(err), err);
        return 2;
    }

    std::printf("CLB server ready name=%s pid=%d chid=%d stall_ms=%d\n",
                name, static_cast<int>(getpid()), chid, stall_ms);
    std::fflush(stdout);

    union MessageBuffer {
        Request request;
        struct _pulse pulse;
    } message{};
    int exit_code = 0;

    for (;;) {
        /* A receive timer bounds an idle server; ETIMEDOUT is not fatal. */
        uint64_t slice_ns = 1000000000ULL;
        if (TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_RECEIVE, nullptr,
                         &slice_ns, nullptr) == -1) {
            std::fprintf(stderr, "CLB server TimerTimeout failed errno=%s (%d)\n",
                         err_name(errno), errno);
            exit_code = 2;
            break;
        }

        struct _msg_info info;
        std::memset(&info, 0, sizeof(info));
        errno = 0;
        const rcvid_t rcvid =
            MsgReceive(chid, &message, sizeof(message), &info);
        if (rcvid == -1) {
            if (errno == ETIMEDOUT) {
                continue;
            }
            std::fprintf(stderr, "CLB server MsgReceive failed errno=%s (%d)\n",
                         err_name(errno), errno);
            exit_code = 2;
            break;
        }

        if (rcvid == 0) {
            if (message.pulse.code == _PULSE_CODE_DISCONNECT) {
                (void)ConnectDetach(message.pulse.scoid);
                std::printf("CLB server pulse=DISCONNECT scoid=%d\n",
                            static_cast<int>(message.pulse.scoid));
                std::fflush(stdout);
            }
            continue;
        }

        /*
         * name_open can probe the channel with an _IO_* message, identified
         * by a leading 16-bit type at or below _IO_MAX. Answer only that
         * probe with ENOSYS; everything else is validated as a request.
         */
        if (info.msglen >= static_cast<int64_t>(sizeof(uint16_t)) &&
            static_cast<uint16_t>(message.request.magic) <= _IO_MAX) {
            (void)MsgError(rcvid, ENOSYS);
            continue;
        }
        if (info.msglen != static_cast<int64_t>(sizeof(Request)) ||
            message.request.magic != kMagic ||
            message.request.version != kVersion ||
            message.request.client_pid != static_cast<int32_t>(info.pid)) {
            (void)MsgError(rcvid, EBADMSG);
            continue;
        }

        const Request request = message.request;
        Reply reply;
        std::memset(&reply, 0, sizeof(reply));
        reply.magic = kMagic;
        reply.version = kVersion;
        reply.type = request.type;
        reply.seq = request.seq;
        reply.server_pid = static_cast<int32_t>(getpid());
        reply.status = 0;

        const int64_t start_ns = monotonic_ns();
        if (static_cast<MsgType>(request.type) == MsgType::Stall &&
            stall_ms > 0) {
            struct timespec pause;
            pause.tv_sec = stall_ms / 1000;
            pause.tv_nsec = static_cast<long>(stall_ms % 1000) * 1000000L;
            while (nanosleep(&pause, &pause) == -1 && errno == EINTR) {
            }
        }

        errno = 0;
        const int reply_rc =
            MsgReply(rcvid, static_cast<long>(sizeof(Reply)), &reply,
                     sizeof(reply));
        const int reply_error = errno;
        const int64_t end_ns = monotonic_ns();

        if (reply_rc == -1) {
            /* The client's reply timer fired first: a late reply is ESRCH. */
            std::printf("CLB server late_reply seq=%u errno=%s (%d)\n",
                        request.seq, err_name(reply_error), reply_error);
            std::fflush(stdout);
        } else {
            const int64_t service_us =
                end_ns >= start_ns ? (end_ns - start_ns) / 1000 : 0;
            std::printf("CLB server req seq=%u type=%s peer=%d service_us=%lld\n",
                        request.seq, type_name(request.type),
                        static_cast<int>(info.pid),
                        static_cast<long long>(service_us));
            std::fflush(stdout);
        }

        if (request.client_chid > 0) {
            /* Create a sender-side connection to the client's channel. */
            const int pulse_coid =
                ConnectAttach(0, info.pid, request.client_chid,
                              _NTO_SIDE_CHANNEL, 0);
            if (pulse_coid >= 0) {
                const int pulse_rc =
                    MsgSendPulse(pulse_coid, SIGEV_PULSE_PRIO_INHERIT,
                                 kHeartbeatPulse, static_cast<int>(request.seq));
                if (pulse_rc == -1) {
                    std::printf("CLB server pulse_send_failed errno=%s (%d)\n",
                                err_name(errno), errno);
                    std::fflush(stdout);
                }
                (void)ConnectDetach(pulse_coid);
            }
        }

        if (static_cast<MsgType>(request.type) == MsgType::Kill) {
            std::printf("CLB server exit_on_kill seq=%u\n", request.seq);
            std::fflush(stdout);
            break;
        }
    }

    /* name_attach owns dpp and chid, so name_detach releases all three. */
    (void)name_detach(attach, 0);
    std::printf("CLB server stopped\n");
    std::fflush(stdout);
    return exit_code;
}
