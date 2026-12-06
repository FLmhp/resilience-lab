#pragma once

/*
 * Shared wire format and clock helpers for the ResilienceLab codelab.
 *
 * This is a deliberately small, self-contained counterpart to
 * target/common/ipc.hpp: fixed-width messages, native QNX channels, and an
 * absolute CLOCK_MONOTONIC deadline helper.  It is not part of the product
 * build.
 */

/* QNX headers hide POSIX declarations under strict -std=c++17. */
#ifndef _QNX_SOURCE
#define _QNX_SOURCE 1
#endif

#include <errno.h>
#include <signal.h>
#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>
#include <time.h>
#include <unistd.h>

#include <cstdint>
#include <cstdio>

namespace codelab {

inline constexpr uint32_t kMagic = 0x434c4231u; /* "CLB1" */
inline constexpr uint16_t kVersion = 1;

enum class MsgType : uint16_t {
    Ping = 1,
    Stall = 2,
    Kill = 3,
};

/* Application pulse codes start above the system-reserved range. */
inline constexpr int kHeartbeatPulse = _PULSE_CODE_MINAVAIL + 1;

struct Request {
    uint32_t magic;
    uint16_t version;
    uint16_t type;
    uint32_t seq;
    int32_t client_pid;
    int32_t client_chid;
};

struct Reply {
    uint32_t magic;
    uint16_t version;
    uint16_t type;
    uint32_t seq;
    int32_t server_pid;
    int32_t status;
};

static_assert(sizeof(Request) == 20, "Request must stay fixed-width");
static_assert(sizeof(Reply) == 20, "Reply must stay fixed-width");

inline int64_t monotonic_ns() {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        return -1;
    }
    return static_cast<int64_t>(ts.tv_sec) * 1000000000LL +
           static_cast<int64_t>(ts.tv_nsec);
}

/* Sleep until an absolute CLOCK_MONOTONIC deadline; EINTR retries it. */
inline int sleep_until(int64_t deadline_ns) {
    struct timespec deadline;
    int rc;

    if (deadline_ns < 0) {
        return EINVAL;
    }
    deadline.tv_sec = static_cast<time_t>(deadline_ns / 1000000000LL);
    deadline.tv_nsec = static_cast<long>(deadline_ns % 1000000000LL);
    do {
        rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &deadline,
                             nullptr);
    } while (rc == EINTR);
    return rc;
}

inline const char* err_name(int err) {
    switch (err) {
    case 0: return "OK";
    case EINTR: return "EINTR";
    case EINVAL: return "EINVAL";
    case EPERM: return "EPERM";
    case EACCES: return "EACCES";
    case ESRCH: return "ESRCH";
    case EEXIST: return "EEXIST";
    case ENOENT: return "ENOENT";
    case ETIMEDOUT: return "ETIMEDOUT";
    case EBADF: return "EBADF";
    case ENOTCONN: return "ENOTCONN";
    case EPIPE: return "EPIPE";
    case EBADMSG: return "EBADMSG";
    case ENOSYS: return "ENOSYS";
    default: return "OTHER_ERRNO";
    }
}

inline Request make_request(MsgType type, uint32_t seq, int client_chid) {
    Request request;
    request.magic = kMagic;
    request.version = kVersion;
    request.type = static_cast<uint16_t>(type);
    request.seq = seq;
    request.client_pid = static_cast<int32_t>(getpid());
    request.client_chid = client_chid;
    return request;
}

}  // namespace codelab
