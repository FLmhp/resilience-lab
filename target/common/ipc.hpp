#pragma once

/*
 * T02 native IPC contract and helpers.
 *
 * Business channels are created explicitly with _NTO_CHF_DISCONNECT and
 * without _NTO_CHF_UNBLOCK, then registered with the QNX name service.
 * Name ownership follows the QNX 8 split passed to name_attach():
 *   - attached:      name_detach(attach, 0) owns dpp and chid
 *   - dpp allocated: dispatch_destroy(dpp) owns chid
 *   - chid only:     ChannelDestroy(chid)
 *
 * Clients arm _NTO_TIMEOUT_SEND|_NTO_TIMEOUT_REPLY immediately before each
 * MsgSend and require the server's positive reply status to equal
 * sizeof(Reply), so a short or native-error reply is never usable.
 */

#include "baseline.hpp"
#include "timing.hpp"
#include "../workloads/fallback.hpp"

#include <errno.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include <atomic>
#include <cstdarg>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>

namespace rl {

inline constexpr uint32_t kProtocolMagic = 0x524c5432u; /* "RLT2" */
inline constexpr uint16_t kProtocolVersion = 1;
inline constexpr uint32_t kGeneration = 1;
inline constexpr uint32_t kSeed = 42;
inline constexpr int32_t kSpeedMinMmS = 8000;
inline constexpr int32_t kSpeedMaxMmS = 10000;
inline constexpr int64_t kMaxSampleAgeUs = 60000;
inline constexpr int64_t kControlDeadlineUs = 10000;
inline constexpr uint64_t kProtectedRpcTimeoutNs = 3000000ULL;
inline constexpr uint64_t kUnprotectedRpcTimeoutNs = 30000000ULL;
/* Frozen fusion-crash preset: the injected fault is scheduled at 4000 ms. */
inline constexpr int64_t kCrashFaultAtNs = 4000000000LL;
inline constexpr uint64_t kServerReceiveSliceNs = 50000000ULL;
inline constexpr int kFusionHeartbeatPulse = _PULSE_CODE_MINAVAIL + 12;
inline constexpr int kDelayAppliedPulse = _PULSE_CODE_MINAVAIL + 20;
inline constexpr int kDelayClearedPulse = _PULSE_CODE_MINAVAIL + 21;

enum class MessageType : uint16_t {
    SensorFetch = 1,
    FusionControl = 2,
};

enum class ReplyStatus : int32_t {
    Ok = 0,
    NoSample = 1,
    Stale = 2,
    Invalid = 3,
    WrongGeneration = 4,
    /* P1-02 additive statuses: exact injected-sensor reason carried from
     * Sensor to Fusion to Control.  Older readers only compare against the
     * frozen values above, so appending is backward compatible. */
    StaleTimestamp = 5,
    InvalidStatus = 6,
    ValueAnomaly = 7,
    DelayedUpdate = 8,
};

/* In-process classification of an intentionally faulty virtual sample. */
enum class SampleFault : uint8_t {
    None = 0,
    StaleTimestamp = 1,
    InvalidStatus = 2,
    ValueAnomaly = 3,
    DelayedUpdate = 4,
};

inline ReplyStatus reply_status_for_fault(SampleFault fault) {
    switch (fault) {
    case SampleFault::StaleTimestamp: return ReplyStatus::StaleTimestamp;
    case SampleFault::InvalidStatus: return ReplyStatus::InvalidStatus;
    case SampleFault::ValueAnomaly: return ReplyStatus::ValueAnomaly;
    case SampleFault::DelayedUpdate: return ReplyStatus::DelayedUpdate;
    default: return ReplyStatus::Ok;
    }
}

inline SampleFault fault_for_reply_status(ReplyStatus status) {
    switch (status) {
    case ReplyStatus::StaleTimestamp: return SampleFault::StaleTimestamp;
    case ReplyStatus::InvalidStatus: return SampleFault::InvalidStatus;
    case ReplyStatus::ValueAnomaly: return SampleFault::ValueAnomaly;
    case ReplyStatus::DelayedUpdate: return SampleFault::DelayedUpdate;
    default: return SampleFault::None;
    }
}

struct Request {
    uint32_t magic;
    uint16_t version;
    uint16_t type;
    uint32_t request_id;
    uint32_t generation;
};

struct Reply {
    uint32_t magic;
    uint16_t version;
    uint16_t type;
    uint32_t length;
    uint32_t request_id;
    uint32_t generation;
    int32_t status;
    uint32_t sample_seq;
    /* P1-02 additive: when status is NoSample because the cached sensor
     * sample is unusable, this carries the exact injected sensor status
     * (ReplyStatus value) so Control can name the reason.  Zero otherwise;
     * the field keeps the frozen 48-byte wire layout and offset 32. */
    int32_t upstream_status;
    int64_t sample_time_us;
    int32_t speed_mm_s;
    int32_t reserved1;
};

static_assert(sizeof(Request) == 16, "Request must stay fixed width");
static_assert(sizeof(Reply) == 48, "Reply must stay fixed width");
static_assert(offsetof(Reply, sample_time_us) == 32,
              "Reply sample_time_us offset is part of the wire contract");

struct SampleView {
    uint32_t sample_seq;
    int64_t sample_time_us;
    int32_t speed_mm_s;
    uint32_t generation;
};

enum class SampleCheck : int32_t {
    Ok = 0,
    Stale = 1,
    Future = 2,
    SequenceRegression = 3,
    SequenceTimeChanged = 4,
    InvalidValue = 5,
    WrongGeneration = 6,
};

struct SampleSnapshot {
    bool valid;
    uint32_t sample_seq;
    int64_t sample_time_us;
    int32_t speed_mm_s;
    uint32_t generation;
    uint8_t injected; /* rl::SampleFault; 0 for a normal sample */
};

inline const char* errno_name(int err) {
    switch (err) {
    case 0: return "OK";
    case EINTR: return "EINTR";
    case EINVAL: return "EINVAL";
    case EPERM: return "EPERM";
    case EACCES: return "EACCES";
    case ESRCH: return "ESRCH";
    case EEXIST: return "EEXIST";
    case ENOENT: return "ENOENT";
    case ENOMEM: return "ENOMEM";
    case EAGAIN: return "EAGAIN";
    case ETIMEDOUT: return "ETIMEDOUT";
    case EPIPE: return "EPIPE";
    case EBADF: return "EBADF";
    case ENOTCONN: return "ENOTCONN";
    case EMSGSIZE: return "EMSGSIZE";
    case EPROTO: return "EPROTO";
    default: return "OTHER_ERRNO";
    }
}

inline bool permission_error(int err) {
    return err == EPERM || err == EACCES;
}

inline int map_permission_exit(int err) {
    return permission_error(err) ? 3 : 2;
}

inline bool canonical_uuid(const char* uuid) {
    if (uuid == nullptr || std::strlen(uuid) != 36) {
        return false;
    }
    for (int i = 0; i < 36; ++i) {
        const char c = uuid[i];
        if (i == 8 || i == 13 || i == 18 || i == 23) {
            if (c != '-') {
                return false;
            }
        } else if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) {
            return false;
        }
    }
    return true;
}

inline bool build_run_name(char* out, size_t capacity, const char* uuid,
                           const char* suffix) {
    char hex[33];
    size_t at = 0;
    if (!canonical_uuid(uuid) || suffix == nullptr) {
        return false;
    }
    for (int i = 0; i < 36; ++i) {
        if (uuid[i] != '-') {
            hex[at++] = uuid[i];
        }
    }
    hex[at] = '\0';
    const int n = std::snprintf(out, capacity, "rl-%s-%s", hex, suffix);
    return n > 0 && static_cast<size_t>(n) < capacity;
}

inline int32_t sensor_speed_mm_s(uint32_t sample_seq) {
    const uint32_t span = static_cast<uint32_t>(kSpeedMaxMmS - kSpeedMinMmS + 1);
    const uint32_t value = (kSeed + 17u * sample_seq) % span;
    return kSpeedMinMmS + static_cast<int32_t>(value);
}

inline SampleCheck validate_sample(const SampleView& sample,
                                   const SampleView* previous,
                                   int64_t now_us,
                                   uint32_t expected_generation = kGeneration) {
    if (sample.generation != expected_generation) {
        return SampleCheck::WrongGeneration;
    }
    if (sample.sample_time_us < 0) {
        return SampleCheck::InvalidValue;
    }
    if (sample.sample_time_us > now_us) {
        return SampleCheck::Future;
    }
    if (now_us - sample.sample_time_us > kMaxSampleAgeUs) {
        return SampleCheck::Stale;
    }
    if (sample.speed_mm_s < kSpeedMinMmS ||
        sample.speed_mm_s > kSpeedMaxMmS) {
        return SampleCheck::InvalidValue;
    }
    if (previous != nullptr) {
        if (sample.sample_seq < previous->sample_seq) {
            return SampleCheck::SequenceRegression;
        }
        if (sample.sample_seq == previous->sample_seq &&
            sample.sample_time_us != previous->sample_time_us) {
            return SampleCheck::SequenceTimeChanged;
        }
        if (sample.sample_seq > previous->sample_seq &&
            sample.sample_time_us < previous->sample_time_us) {
            return SampleCheck::SequenceRegression;
        }
    }
    return SampleCheck::Ok;
}

inline const char* sample_check_name(SampleCheck check) {
    switch (check) {
    case SampleCheck::Ok: return "Ok";
    case SampleCheck::Stale: return "Stale";
    case SampleCheck::Future: return "Future";
    case SampleCheck::SequenceRegression: return "SequenceRegression";
    case SampleCheck::SequenceTimeChanged: return "SequenceTimeChanged";
    case SampleCheck::InvalidValue: return "InvalidValue";
    case SampleCheck::WrongGeneration: return "WrongGeneration";
    default: return "Unknown";
    }
}

inline int write_all(int fd, const void* buffer, size_t length) {
    const auto* bytes = static_cast<const unsigned char*>(buffer);
    size_t left = length;
    while (left > 0) {
        const ssize_t n = write(fd, bytes, left);
        if (n > 0) {
            bytes += n;
            left -= static_cast<size_t>(n);
            continue;
        }
        if (n < 0 && errno == EINTR) {
            continue;
        }
        return n == 0 ? EPIPE : errno;
    }
    return 0;
}

inline int read_all_timeout(int fd, void* buffer, size_t length, int timeout_ms) {
    auto* bytes = static_cast<unsigned char*>(buffer);
    size_t left = length;
    while (left > 0) {
        struct pollfd pfd;
        pfd.fd = fd;
        pfd.events = POLLIN;
        pfd.revents = 0;
        const int pr = poll(&pfd, 1, timeout_ms);
        if (pr < 0) {
            if (errno == EINTR) {
                continue;
            }
            return errno;
        }
        if (pr == 0) {
            return ETIMEDOUT;
        }
        const ssize_t n = read(fd, bytes, left);
        if (n > 0) {
            bytes += n;
            left -= static_cast<size_t>(n);
            continue;
        }
        if (n < 0 && errno == EINTR) {
            continue;
        }
        return n == 0 ? EPIPE : errno;
    }
    return 0;
}

class SampleSlot {
  public:
    /*
     * Double-buffered handoff. The producer fills the cell that is not
     * currently published and only then switches the index, so a reader
     * normally copies a quiescent cell. Per-cell seqlock versions plus a
     * yielding, bounded retry detect the rare wrap-around overwrite; there
     * is no lock, allocation or I/O. The yield matters because the producer
     * and the server-side reader can share a FIFO priority: a reader that
     * observes an in-progress publish must let that producer finish instead
     * of burning its retry budget.
     */
    void publish(const SampleSnapshot& sample) {
        const uint32_t current = index_.load(std::memory_order_relaxed);
        const uint32_t next = current ^ 1u;
        const uint32_t version =
            versions_[next].load(std::memory_order_relaxed);
        versions_[next].store(version + 1, std::memory_order_relaxed);
        std::atomic_thread_fence(std::memory_order_seq_cst);
        Cell& cell = cells_[next];
        cell.valid.store(sample.valid, std::memory_order_relaxed);
        cell.sample_seq.store(sample.sample_seq, std::memory_order_relaxed);
        cell.sample_time_us.store(sample.sample_time_us,
                                  std::memory_order_relaxed);
        cell.speed_mm_s.store(sample.speed_mm_s, std::memory_order_relaxed);
        cell.generation.store(sample.generation, std::memory_order_relaxed);
        cell.injected.store(sample.injected, std::memory_order_relaxed);
        versions_[next].store(version + 2, std::memory_order_release);
        index_.store(next, std::memory_order_release);
    }

    bool read(SampleSnapshot* out) const {
        for (int attempt = 0; attempt < 64; ++attempt) {
            const uint32_t index = index_.load(std::memory_order_acquire);
            const uint32_t before =
                versions_[index].load(std::memory_order_acquire);
            if ((before & 1u) != 0) {
                (void)sched_yield();
                continue;
            }
            const Cell& cell = cells_[index];
            SampleSnapshot snapshot{};
            snapshot.valid = cell.valid.load(std::memory_order_relaxed);
            snapshot.sample_seq =
                cell.sample_seq.load(std::memory_order_relaxed);
            snapshot.sample_time_us =
                cell.sample_time_us.load(std::memory_order_relaxed);
            snapshot.speed_mm_s =
                cell.speed_mm_s.load(std::memory_order_relaxed);
            snapshot.generation =
                cell.generation.load(std::memory_order_relaxed);
            snapshot.injected =
                cell.injected.load(std::memory_order_relaxed);
            std::atomic_thread_fence(std::memory_order_acquire);
            const uint32_t after =
                versions_[index].load(std::memory_order_relaxed);
            if (before == after) {
                *out = snapshot;
                return true;
            }
            (void)sched_yield();
        }
        return false;
    }

  private:
    struct Cell {
        std::atomic<bool> valid{false};
        std::atomic<uint32_t> sample_seq{0};
        std::atomic<int64_t> sample_time_us{0};
        std::atomic<int32_t> speed_mm_s{0};
        std::atomic<uint32_t> generation{0};
        /* P1-02: the injected sensor-fault kind must survive the cache hop so
         * Fusion can forward the exact upstream status to Control. */
        std::atomic<uint8_t> injected{0};
    };

    Cell cells_[2];
    std::atomic<uint32_t> versions_[2]{{0}, {0}};
    std::atomic<uint32_t> index_{0};
};

class ServerChannel {
  public:
    ServerChannel() = default;
    ServerChannel(const ServerChannel&) = delete;
    ServerChannel& operator=(const ServerChannel&) = delete;

    ~ServerChannel() { destroy(); }

    bool create(const char* name, int* error_out) {
        int err = 0;
        int chid = ChannelCreate(_NTO_CHF_DISCONNECT);
        if (chid == -1) {
            err = errno;
        } else {
            dispatch_t* dpp = dispatch_create_channel(chid, 0);
            if (dpp == nullptr) {
                err = errno;
                (void)ChannelDestroy(chid);
            } else {
                name_attach_t* attach = name_attach(dpp, name, 0);
                if (attach == nullptr) {
                    err = errno;
                    (void)dispatch_destroy(dpp);
                } else {
                    chid_ = chid;
                    dpp_ = dpp;
                    attach_ = attach;
                    return true;
                }
            }
        }
        if (error_out != nullptr) {
            *error_out = err != 0 ? err : EINVAL;
        }
        return false;
    }

    void destroy() {
        if (attach_ != nullptr) {
            (void)name_detach(attach_, 0);
            attach_ = nullptr;
            dpp_ = nullptr;
            chid_ = -1;
        } else if (dpp_ != nullptr) {
            (void)dispatch_destroy(dpp_);
            dpp_ = nullptr;
            chid_ = -1;
        } else if (chid_ >= 0) {
            (void)ChannelDestroy(chid_);
            chid_ = -1;
        }
    }

    int chid() const { return chid_; }

    rcvid_t receive(void* buffer, size_t size, struct _msg_info* info,
                    uint64_t timeout_ns, int* error_out) {
        if (timeout_ns != 0) {
            uint64_t timeout = timeout_ns;
            const int tr = TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_RECEIVE,
                                        nullptr, &timeout, nullptr);
            if (tr == -1) {
                if (error_out != nullptr) {
                    *error_out = errno;
                }
                return -2;
            }
        }
        errno = 0;
        const rcvid_t rcvid = MsgReceive(chid_, buffer, size, info);
        if (error_out != nullptr) {
            *error_out = errno;
        }
        return rcvid;
    }

  private:
    int chid_ = -1;
    dispatch_t* dpp_ = nullptr;
    name_attach_t* attach_ = nullptr;
};

inline bool request_structure_ok(const Request& request, long received,
                                 const struct _msg_info& info,
                                 uint16_t expected_type,
                                 pid_t expected_peer_pid,
                                 uint32_t expected_generation = kGeneration) {
    return received == static_cast<long>(sizeof(Request)) &&
           info.msglen == static_cast<int64_t>(sizeof(Request)) &&
           info.srcmsglen == static_cast<int64_t>(sizeof(Request)) &&
           request.magic == kProtocolMagic &&
           request.version == kProtocolVersion &&
           request.type == expected_type &&
           request.generation == expected_generation &&
           request.request_id != 0 &&
           expected_peer_pid > 0 && info.pid == expected_peer_pid;
}

inline bool reject_system_message(rcvid_t rcvid, const Request& request,
                                  const struct _msg_info& info) {
    // QNX name_open can probe the channel with _IO_DEVCTL before returning.
    // This is not a workload request and must not terminate the server.
    if (info.msglen < static_cast<int64_t>(sizeof(uint16_t)) ||
        static_cast<uint16_t>(request.magic) > _IO_MAX) {
        return false;
    }
    (void)MsgError(rcvid, ENOSYS);
    return true;
}

inline void fill_reply(Reply* reply, uint16_t type, uint32_t request_id,
                       ReplyStatus status, const SampleSnapshot& sample,
                       uint32_t generation = kGeneration,
                       int32_t upstream_status = 0) {
    std::memset(reply, 0, sizeof(*reply));
    reply->magic = kProtocolMagic;
    reply->version = kProtocolVersion;
    reply->type = type;
    reply->length = static_cast<uint32_t>(sizeof(Reply));
    reply->request_id = request_id;
    reply->generation = generation;
    reply->status = static_cast<int32_t>(status);
    reply->sample_seq = sample.valid ? sample.sample_seq : 0;
    reply->sample_time_us = sample.valid ? sample.sample_time_us : 0;
    reply->speed_mm_s = sample.valid ? sample.speed_mm_s : 0;
    reply->upstream_status = upstream_status;
}

inline bool reply_structure_ok(const Reply& reply, long received,
                               uint16_t expected_type,
                               uint32_t expected_request_id,
                               uint32_t expected_generation = kGeneration) {
    return received == static_cast<long>(sizeof(Reply)) &&
           reply.magic == kProtocolMagic &&
           reply.version == kProtocolVersion &&
           reply.type == expected_type &&
           reply.length == static_cast<uint32_t>(sizeof(Reply)) &&
           reply.request_id == expected_request_id &&
           reply.generation == expected_generation;
}

inline bool reply_is_usable(const Reply& reply, long received,
                            uint16_t expected_type,
                            uint32_t expected_request_id,
                            uint32_t expected_generation = kGeneration) {
    return reply_structure_ok(reply, received, expected_type,
                              expected_request_id, expected_generation) &&
           reply.status == static_cast<int32_t>(ReplyStatus::Ok);
}

inline uint32_t request_id_for_cycle(size_t index) {
    return static_cast<uint32_t>(index + 1u);
}

inline Request make_request(uint16_t type, uint32_t request_id) {
    Request request;
    request.magic = kProtocolMagic;
    request.version = kProtocolVersion;
    request.type = type;
    request.request_id = request_id;
    request.generation = kGeneration;
    return request;
}

struct RpcOutcome {
    long rc;
    int timer_rc;
    int timer_err;
    int err;
    int64_t start_ns;
    int64_t end_ns;
};

inline RpcOutcome rpc_send(int coid, const void* request, size_t request_size,
                           void* reply, size_t reply_size,
                           uint64_t timeout_ns) {
    RpcOutcome outcome;
    outcome.rc = -1;
    outcome.timer_rc = -1;
    outcome.timer_err = 0;
    outcome.err = 0;
    outcome.start_ns = monotonic_ns();
    outcome.end_ns = -1;
    if (outcome.start_ns < 0) {
        outcome.err = EINVAL;
        return outcome;
    }

    uint64_t timeout = timeout_ns;
    errno = 0;
    outcome.timer_rc =
        TimerTimeout(CLOCK_MONOTONIC,
                     _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY, nullptr,
                     &timeout, nullptr);
    outcome.timer_err = outcome.timer_rc == -1 ? errno : 0;
    if (outcome.timer_rc == -1) {
        outcome.err = outcome.timer_err != 0 ? outcome.timer_err : EINVAL;
        outcome.end_ns = monotonic_ns();
        return outcome;
    }

    errno = 0;
    outcome.rc = MsgSend(coid, request, request_size, reply, reply_size);
    outcome.err = outcome.rc < 0 ? errno : 0;
    outcome.end_ns = monotonic_ns();
    return outcome;
}

inline int open_endpoint_once(const char* name, pid_t expected_pid,
                              struct _server_info* server_info_out,
                              int* error_out) {
    if (expected_pid <= 0) {
        if (error_out != nullptr) {
            *error_out = EINVAL;
        }
        return -1;
    }
    errno = 0;
    const int coid = name_open(name, 0);
    if (coid == -1) {
        if (error_out != nullptr) {
            *error_out = errno != 0 ? errno : ENOENT;
        }
        return -1;
    }

    struct _server_info info;
    std::memset(&info, 0, sizeof(info));
    errno = 0;
    const int info_rc = ConnectServerInfo(0, coid, &info);
    const int info_err = errno;
    if (server_info_out != nullptr) {
        *server_info_out = info;
    }
    if (info_rc != coid || info.pid != expected_pid ||
        (info.flags & _NTO_COF_DEAD) != 0) {
        (void)name_close(coid);
        if (error_out != nullptr) {
            *error_out = info_rc != coid
                             ? (info_err != 0 ? info_err : ESRCH)
                             : ESRCH;
        }
        return -1;
    }
    if (error_out != nullptr) {
        *error_out = 0;
    }
    return coid;
}

inline int open_endpoint_until(const char* name, pid_t expected_pid,
                               int64_t deadline_ns, int* error_out) {
    int last_error = ETIMEDOUT;
    for (;;) {
        int one_error = 0;
        const int coid =
            open_endpoint_once(name, expected_pid, nullptr, &one_error);
        if (coid >= 0) {
            if (error_out != nullptr) {
                *error_out = 0;
            }
            return coid;
        }
        last_error = one_error != 0 ? one_error : ENOENT;
        if (permission_error(last_error)) {
            break;
        }
        const int64_t now = monotonic_ns();
        if (now < 0) {
            last_error = EINVAL;
            break;
        }
        if (now >= deadline_ns) {
            break;
        }
        int64_t next = now + 10000000LL;
        if (next > deadline_ns) {
            next = deadline_ns;
        }
        const int sleep_rc = sleep_until(next);
        if (sleep_rc != 0) {
            last_error = sleep_rc;
            break;
        }
    }
    if (error_out != nullptr) {
        *error_out = last_error;
    }
    return -1;
}

template <typename T, uint32_t Capacity>
class SpscRing {
  public:
    bool push(const T& value) {
        const uint32_t tail = tail_.load(std::memory_order_relaxed);
        const uint32_t next = (tail + 1u) % Capacity;
        if (next == head_.load(std::memory_order_acquire)) {
            return false;
        }
        buffer_[tail] = value;
        tail_.store(next, std::memory_order_release);
        return true;
    }

    bool pop(T* value) {
        const uint32_t head = head_.load(std::memory_order_relaxed);
        if (head == tail_.load(std::memory_order_acquire)) {
            return false;
        }
        *value = buffer_[head];
        head_.store((head + 1u) % Capacity, std::memory_order_release);
        return true;
    }

  private:
    std::atomic<uint32_t> head_{0};
    std::atomic<uint32_t> tail_{0};
    T buffer_[Capacity]{};
};

class EndpointLink {
  public:
    EndpointLink() = default;
    EndpointLink(const EndpointLink&) = delete;
    EndpointLink& operator=(const EndpointLink&) = delete;
    ~EndpointLink() { shutdown(); }

    bool set_initial(int coid, uint32_t generation) {
        if (coid < 0 || generation == 0) {
            return false;
        }
        cur_coid_ = coid;
        cur_generation_ = generation;
        active_.store(pack(coid, generation), std::memory_order_release);
        return true;
    }

    bool start_discovery(const char* name, pid_t expected_pid,
                         uint32_t generation) {
        if (started_ || name == nullptr || expected_pid <= 0 ||
            generation == 0) {
            return false;
        }
        const size_t length = std::strlen(name);
        if (length >= sizeof(name_)) {
            return false;
        }
        std::memcpy(name_, name, length + 1);
        target_.store(pack(expected_pid, generation), std::memory_order_release);
        stop_.store(false, std::memory_order_release);
        const int rc = pthread_create(&thread_, nullptr,
                                      &EndpointLink::thread_main, this);
        if (rc != 0) {
            return false;
        }
        started_ = true;
        return true;
    }

    int coid() const { return cur_coid_; }
    uint32_t generation() const { return cur_generation_; }

    /*
     * Non-critical discovery path: the supervisor told this process which
     * Fusion generation/PID to trust next.  Any live connection whose
     * generation differs is retired before it can be used again.
     */
    bool update_target(pid_t pid, uint32_t generation) {
        if (pid <= 0 || generation == 0) {
            return false;
        }
        const uint64_t current = target_.load(std::memory_order_acquire);
        if (generation <= static_cast<uint32_t>(current >> 32)) {
            return false;
        }
        target_.store(pack(pid, generation), std::memory_order_release);
        stale_.store(true, std::memory_order_release);
        return true;
    }

    /* Consumer side: consume at most one bounded published handover. */
    bool refresh() {
        bool changed = false;
        if (stale_.exchange(false, std::memory_order_acq_rel)) {
            const int old = cur_coid_;
            cur_coid_ = -1;
            cur_generation_ = 0;
            active_.store(0, std::memory_order_release);
            if (old >= 0) {
                retire(old);
            }
            const uint64_t discarded =
                published_.exchange(0, std::memory_order_acquire);
            if (discarded != 0) {
                (void)name_close(
                    static_cast<int>(static_cast<uint32_t>(discarded)));
            }
            changed = true;
        }
        const uint64_t value =
            published_.exchange(0, std::memory_order_acquire);
        if (value == 0) {
            return changed;
        }
        const uint32_t generation = static_cast<uint32_t>(value >> 32);
        const int coid = static_cast<int>(static_cast<uint32_t>(value));
        const uint64_t target = target_.load(std::memory_order_acquire);
        if (coid < 0 || generation == 0 ||
            generation != static_cast<uint32_t>(target >> 32)) {
            (void)name_close(coid);
            return changed;
        }
        const int old = cur_coid_;
        cur_coid_ = coid;
        cur_generation_ = generation;
        active_.store(value, std::memory_order_release);
        if (old >= 0) {
            retire(old);
        }
        return true;
    }

    /* Consumer side: retire a connection after its last use. */
    void mark_failed() {
        const int old = cur_coid_;
        if (old < 0) {
            return;
        }
        uint64_t expected = pack(old, cur_generation_);
        uint64_t desired = 0;
        if (active_.compare_exchange_strong(expected, desired,
                                            std::memory_order_acq_rel)) {
            cur_coid_ = -1;
            retire(old);
        }
    }

    void shutdown() {
        stop_.store(true, std::memory_order_release);
        if (started_) {
            (void)pthread_join(thread_, nullptr);
            started_ = false;
        }
        const uint64_t published =
            published_.exchange(0, std::memory_order_acquire);
        if (published != 0) {
            (void)name_close(static_cast<int>(static_cast<uint32_t>(published)));
        }
        if (cur_coid_ >= 0) {
            retire(cur_coid_);
            cur_coid_ = -1;
        }
        active_.store(0, std::memory_order_release);
        drain_retired();
    }

  private:
    static uint64_t pack(int coid, uint32_t generation) {
        return (static_cast<uint64_t>(generation) << 32) |
               static_cast<uint32_t>(coid);
    }

    static void* thread_main(void* context) {
        /*
         * The discovery thread performs blocking name_open/ConnectServerInfo
         * calls; it must not inherit the producer's FIFO priority or it could
         * preempt a critical cycle while the endpoint is unavailable.
         */
        struct sched_param parameter = {};
        (void)pthread_setschedparam(pthread_self(), SCHED_OTHER, &parameter);
        static_cast<EndpointLink*>(context)->discovery_loop();
        return nullptr;
    }

    void retire(int coid) {
        if (coid < 0) {
            return;
        }
        if (!retired_.push(coid)) {
            /* Bounded fallback: the discovery thread is not draining. */
            (void)name_close(coid);
        }
    }

    void drain_retired() {
        int coid = -1;
        while (retired_.pop(&coid)) {
            (void)name_close(coid);
        }
    }

    void discovery_loop() {
        while (!stop_.load(std::memory_order_acquire)) {
            drain_retired();
            const uint64_t target = target_.load(std::memory_order_acquire);
            const pid_t pid = static_cast<pid_t>(static_cast<uint32_t>(target));
            const uint32_t generation = static_cast<uint32_t>(target >> 32);
            if (pid > 0 && generation != 0 &&
                active_.load(std::memory_order_acquire) == 0 &&
                published_.load(std::memory_order_acquire) == 0) {
                int error = 0;
                const int coid =
                    open_endpoint_once(name_, pid, nullptr, &error);
                if (coid >= 0) {
                    published_.store(pack(coid, generation),
                                     std::memory_order_release);
                }
            }
            const int64_t now = monotonic_ns();
            if (now < 0) {
                break;
            }
            const int sleep_rc = sleep_until(now + 10000000LL);
            if (sleep_rc != 0 && sleep_rc != EINTR) {
                break;
            }
        }
        drain_retired();
    }

    std::atomic<uint64_t> active_{0};
    std::atomic<uint64_t> published_{0};
    std::atomic<uint64_t> target_{0}; /* (generation << 32) | pid */
    std::atomic<bool> stale_{false};
    std::atomic<bool> stop_{false};
    SpscRing<int, 8> retired_{};
    char name_[64]{};
    pthread_t thread_{};
    bool started_ = false;
    int cur_coid_ = -1;
    uint32_t cur_generation_ = 0;
};

/*
 * Fixed name-check preflight.  It forks a distinct child that publishes a
 * run-scoped name, verifies duplicate registration is rejected, opens that
 * name, and forces a real cross-process MsgSend to time out in REPLY while
 * the child still holds the rcvid.  The child then proves the late MsgReply
 * fails with ESRCH and that no _PULSE_CODE_UNBLOCK was delivered (the
 * channel was created without _NTO_CHF_UNBLOCK).  Pure sample/fallback
 * checks are printed as separately labelled functional checks.
 *
 * Returns 0 PASS, 2 verification failure, 3 permission blocker, 64 bad uuid,
 * and never prints the final "result=" marker (the supervisor owns it).
 */

namespace name_check_detail {

enum NcStage : int32_t {
    kNcAttach = 1,
    kNcReceived = 2,
    kNcLateReply = 3,
    kNcDone = 4,
};

struct NcEvent {
    int32_t stage;
    int32_t error;
    int32_t code;
    int32_t flags;
    int64_t rcvid;
    int32_t reply_rc;
    int32_t reply_err;
    int32_t unblock_seen;
    int32_t disconnect_count;
    int64_t srcmsglen;
    Request request;
    int32_t expected_pid;
    int32_t system_messages;
};

static_assert(sizeof(NcEvent) == 72, "NcEvent must stay fixed width");

inline int reap_child(pid_t pid, int timeout_ms, int* status_out) {
    const int64_t first = monotonic_ns();
    const int64_t start_ms = first < 0 ? 0 : first / 1000000LL;
    for (;;) {
        int status = 0;
        const pid_t waited = waitpid(pid, &status, WNOHANG);
        if (waited == pid) {
            if (status_out != nullptr) {
                *status_out = status;
            }
            return 0;
        }
        if (waited < 0 && errno != EINTR) {
            return errno;
        }
        const int64_t measured = monotonic_ns();
        const int64_t now_ms =
            measured < 0 ? start_ms : measured / 1000000LL;
        if (now_ms - start_ms >= timeout_ms) {
            (void)kill(pid, SIGKILL);
            int killed_status = 0;
            while (waitpid(pid, &killed_status, 0) < 0 && errno == EINTR) {
            }
            if (status_out != nullptr) {
                *status_out = killed_status;
            }
            return ETIMEDOUT;
        }
        struct timespec pause;
        pause.tv_sec = 0;
        pause.tv_nsec = 10000000L;
        (void)nanosleep(&pause, nullptr);
    }
}

inline int child_main(const char* name, int event_fd, int control_fd) {
    (void)signal(SIGPIPE, SIG_IGN);
    const pid_t parent_pid = getppid();
    ServerChannel channel;
    int create_error = 0;
    if (!channel.create(name, &create_error)) {
        NcEvent event{};
        event.stage = kNcAttach;
        event.error = create_error;
        (void)write_all(event_fd, &event, sizeof(event));
        return map_permission_exit(create_error);
    }

    NcEvent event{};
    event.stage = kNcAttach;
    event.error = 0;
    event.flags = static_cast<int32_t>(_NTO_CHF_DISCONNECT);
    if (write_all(event_fd, &event, sizeof(event)) != 0) {
        channel.destroy();
        return 2;
    }

    union MessageBuffer {
        Request request;
        struct _pulse pulse;
    } message{};
    struct _msg_info info{};
    int receive_error = 0;
    rcvid_t rcvid = -1;
    int32_t system_messages = 0;
    const int64_t begin_ns = monotonic_ns();
    for (int64_t now_ns = begin_ns;
         begin_ns >= 0 && now_ns >= begin_ns && now_ns - begin_ns < 2000000000LL;
         now_ns = monotonic_ns()) {
        rcvid = channel.receive(&message, sizeof(message), &info,
                                kServerReceiveSliceNs, &receive_error);
        if (rcvid == 0) {
            if (message.pulse.code == _PULSE_CODE_DISCONNECT) {
                (void)ConnectDetach(message.pulse.scoid);
            }
        } else if (rcvid > 0 && reject_system_message(rcvid, message.request, info)) {
            ++system_messages;
            rcvid = -1;
        } else if (rcvid > 0 || (receive_error != EINTR && receive_error != ETIMEDOUT)) {
            break;
        }
    }
    const Request& request = message.request;
    event = NcEvent{};
    event.stage = kNcReceived;
    event.rcvid = rcvid;
    event.code = static_cast<int32_t>(info.msglen);
    event.flags = info.pid;
    event.srcmsglen = info.srcmsglen;
    event.request = request;
    event.expected_pid = parent_pid;
    event.system_messages = system_messages;
    if (rcvid <= 0) {
        event.error = receive_error != 0 ? receive_error : EINVAL;
    } else if (!request_structure_ok(request, info.msglen, info,
                   static_cast<uint16_t>(MessageType::SensorFetch), parent_pid) ||
               request.request_id != 1) {
        event.error = EINVAL;
        (void)MsgError(rcvid, EBADMSG);
    }
    if (write_all(event_fd, &event, sizeof(event)) != 0) {
        channel.destroy();
        return 2;
    }
    if (event.error != 0) {
        channel.destroy();
        return 2;
    }

    char go = 0;
    if (read_all_timeout(control_fd, &go, 1, 2000) != 0 || go != 'R') {
        channel.destroy();
        return 2;
    }

    Reply reply;
    SampleSnapshot sample{};
    fill_reply(&reply, static_cast<uint16_t>(MessageType::SensorFetch), 1,
               ReplyStatus::Ok, sample);
    errno = 0;
    const int reply_rc =
        MsgReply(rcvid, static_cast<long>(sizeof(Reply)), &reply,
                 sizeof(reply));
    const int reply_error = errno;
    event = NcEvent{};
    event.stage = kNcLateReply;
    event.reply_rc = reply_rc;
    event.reply_err = reply_error;
    (void)write_all(event_fd, &event, sizeof(event));

    int unblock_seen = 0;
    int disconnect_count = 0;
    int pulse_error = 0;
    for (int i = 0; i < 200; ++i) {
        uint64_t pulse_timeout = 50000000ULL;
        if (TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_RECEIVE, nullptr,
                         &pulse_timeout, nullptr) != 0) {
            pulse_error = errno;
            break;
        }
        struct _pulse pulse;
        std::memset(&pulse, 0, sizeof(pulse));
        struct _msg_info pulse_info;
        std::memset(&pulse_info, 0, sizeof(pulse_info));
        errno = 0;
        const rcvid_t pulse_rcvid =
            MsgReceive(channel.chid(), &pulse, sizeof(pulse), &pulse_info);
        const int receive_err = errno;
        if (pulse_rcvid == -1) {
            if (receive_err == ETIMEDOUT) {
                break;
            }
            pulse_error = receive_err;
            break;
        }
        if (pulse_rcvid == 0) {
            if (pulse.code == _PULSE_CODE_UNBLOCK) {
                unblock_seen = 1;
            }
            if (pulse.code == _PULSE_CODE_DISCONNECT) {
                (void)ConnectDetach(pulse.scoid);
                ++disconnect_count;
            }
        } else {
            (void)MsgError(pulse_rcvid, EINVAL);
        }
    }

    event = NcEvent{};
    event.stage = kNcDone;
    event.error = pulse_error;
    event.unblock_seen = unblock_seen;
    event.disconnect_count = disconnect_count;
    (void)write_all(event_fd, &event, sizeof(event));

    const bool pass = unblock_seen == 0 && pulse_error == 0 &&
                      reply_rc == -1 && reply_error == ESRCH;
    channel.destroy();
    return pass ? 0 : 2;
}

inline void print_functional(const char* label, bool pass,
                             const char* expected, const char* actual) {
    std::printf("T02 name-check functional %s=%s expected=%s actual=%s\n",
                label, pass ? "PASS" : "FAIL", expected, actual);
}

inline void print_live(const char* label, const char* fmt, ...) {
    std::printf("T02 name-check live %s ", label);
    va_list args;
    va_start(args, fmt);
    std::vprintf(fmt, args);
    va_end(args);
    std::printf("\n");
}

inline int run_functional_checks() {
    int64_t now_ns = monotonic_ns();
    if (now_ns < 0) {
        std::printf("T02 name-check functional clock=FAIL\n");
        return 2;
    }
    const int64_t now_us = now_ns / 1000;
    int failures = 0;

    SampleView sample{};
    sample.sample_seq = 5;
    sample.sample_time_us = now_us - kMaxSampleAgeUs;
    sample.speed_mm_s = sensor_speed_mm_s(sample.sample_seq);
    sample.generation = kGeneration;
    SampleCheck check = validate_sample(sample, nullptr, now_us);
    print_functional("sample_age_equal_60ms", check == SampleCheck::Ok, "Ok",
                     sample_check_name(check));
    failures += check == SampleCheck::Ok ? 0 : 1;

    sample.sample_time_us = now_us - kMaxSampleAgeUs - 1;
    check = validate_sample(sample, nullptr, now_us);
    print_functional("sample_age_over_60ms", check == SampleCheck::Stale,
                     "Stale", sample_check_name(check));
    failures += check == SampleCheck::Stale ? 0 : 1;

    sample.sample_time_us = now_us + 1;
    check = validate_sample(sample, nullptr, now_us);
    print_functional("sample_future", check == SampleCheck::Future, "Future",
                     sample_check_name(check));
    failures += check == SampleCheck::Future ? 0 : 1;

    sample.sample_time_us = now_us - 1000;
    sample.speed_mm_s = kSpeedMinMmS - 1;
    check = validate_sample(sample, nullptr, now_us);
    print_functional("sample_invalid_value",
                     check == SampleCheck::InvalidValue, "InvalidValue",
                     sample_check_name(check));
    failures += check == SampleCheck::InvalidValue ? 0 : 1;

    sample.speed_mm_s = sensor_speed_mm_s(sample.sample_seq);
    sample.generation = kGeneration + 1;
    check = validate_sample(sample, nullptr, now_us);
    print_functional("sample_generation",
                     check == SampleCheck::WrongGeneration, "WrongGeneration",
                     sample_check_name(check));
    failures += check == SampleCheck::WrongGeneration ? 0 : 1;

    sample.generation = kGeneration;
    SampleView previous = sample;
    check = validate_sample(sample, &previous, now_us);
    print_functional("sample_same_seq_same_time",
                     check == SampleCheck::Ok, "Ok",
                     sample_check_name(check));
    failures += check == SampleCheck::Ok ? 0 : 1;

    sample.sample_time_us = previous.sample_time_us + 1;
    check = validate_sample(sample, &previous, now_us);
    print_functional("sample_same_seq_new_time",
                     check == SampleCheck::SequenceTimeChanged,
                     "SequenceTimeChanged", sample_check_name(check));
    failures += check == SampleCheck::SequenceTimeChanged ? 0 : 1;

    SampleView older = sample;
    older.sample_seq = 4;
    check = validate_sample(older, &previous, now_us);
    print_functional("sample_seq_regression",
                     check == SampleCheck::SequenceRegression,
                     "SequenceRegression", sample_check_name(check));
    failures += check == SampleCheck::SequenceRegression ? 0 : 1;

    const ControlOutput output = fallback();
    const bool fallback_ok = output.speed_mm_s == 0 &&
                             output.state == OutputState::Degraded &&
                             output.output_valid;
    print_functional("fallback_output", fallback_ok,
                     "speed=0,state=DEGRADED,valid=1",
                     fallback_ok ? "speed=0,state=DEGRADED,valid=1"
                                 : "mismatch");
    failures += fallback_ok ? 0 : 1;
    return failures == 0 ? 0 : 2;
}

inline int parent_main(const char* name, pid_t child, int event_fd,
                       int control_fd) {
    NcEvent event{};
    int rc = read_all_timeout(event_fd, &event, sizeof(event), 5000);
    if (rc != 0 || event.stage != kNcAttach || event.error != 0) {
        const int detail = rc != 0 ? rc : event.error;
        print_live("attach", "ok=0 errno=%s errno_value=%d",
                   errno_name(detail), detail);
        return map_permission_exit(detail);
    }
    print_live("attach", "ok=1 chflags=DISCONNECT");

    ServerChannel duplicate;
    int duplicate_error = 0;
    const bool duplicate_created = duplicate.create(name, &duplicate_error);
    if (duplicate_created) {
        duplicate.destroy();
    }
    const bool duplicate_ok = !duplicate_created && duplicate_error == EEXIST;
    print_live("duplicate_attach", "rejected=%d errno=%s errno_value=%d",
               duplicate_ok ? 1 : 0, errno_name(duplicate_error),
               duplicate_error);
    if (!duplicate_ok) {
        return permission_error(duplicate_error) ? 3 : 2;
    }

    struct _server_info server_info;
    std::memset(&server_info, 0, sizeof(server_info));
    int open_error = 0;
    const int coid =
        open_endpoint_once(name, child, &server_info, &open_error);
    if (coid < 0) {
        print_live("open", "ok=0 errno=%s errno_value=%d",
                   errno_name(open_error), open_error);
        const int child_read = read_all_timeout(event_fd, &event, sizeof(event), 300);
        print_live("open_identity", "expected_pid=%d reported_pid=%d flags=%d child_event=%d child_errno=%d read_errno=%d",
                   static_cast<int>(child), static_cast<int>(server_info.pid),
                   static_cast<int>(server_info.flags), event.stage, event.error, child_read);
        return map_permission_exit(open_error);
    }
    print_live("open",
               "ok=1 endpoint_pid=%d connect_server_info=ok dead=0",
               static_cast<int>(server_info.pid));

    const Request request =
        make_request(static_cast<uint16_t>(MessageType::SensorFetch), 1);
    Reply reply;
    std::memset(&reply, 0, sizeof(reply));
    const RpcOutcome outcome =
        rpc_send(coid, &request, sizeof(request), &reply, sizeof(reply),
                 kProtectedRpcTimeoutNs);
    const int64_t elapsed_ns =
        outcome.end_ns >= outcome.start_ns ? outcome.end_ns - outcome.start_ns
                                           : -1;
    const int64_t elapsed_us = elapsed_ns >= 0 ? elapsed_ns / 1000 : -1;
    const bool reply_timeout =
        outcome.timer_rc >= 0 && outcome.rc == -1 &&
        outcome.err == ETIMEDOUT && elapsed_us >= 2000 && elapsed_us <= 1000000;
    print_live("rpc",
               "timeout_ns=%llu timer_rc=%d timer_errno=%s "
               "timer_errno_value=%d send_rc=%ld send_errno=%s "
               "send_errno_value=%d elapsed_us=%lld reply_timeout=%d",
               static_cast<unsigned long long>(kProtectedRpcTimeoutNs),
               outcome.timer_rc,
               errno_name(outcome.timer_rc == -1 ? outcome.timer_err : 0),
               outcome.timer_rc == -1 ? outcome.timer_err : 0, outcome.rc,
               errno_name(outcome.err), outcome.err,
               static_cast<long long>(elapsed_us), reply_timeout ? 1 : 0);

    rc = read_all_timeout(event_fd, &event, sizeof(event), 3000);
    const bool received_ok =
        rc == 0 && event.stage == kNcReceived && event.error == 0 &&
        event.rcvid > 0 &&
        event.code == static_cast<int32_t>(sizeof(Request)) &&
        event.flags == static_cast<int32_t>(getpid());
    print_live("server_received",
               "ok=%d rcvid=%lld msglen=%d srcmsglen=%lld src_pid=%d expected_pid=%d "
               "magic=%08x version=%u type=%u request_id=%u generation=%u "
               "system_messages_rejected=%d error=%s",
               received_ok ? 1 : 0, static_cast<long long>(event.rcvid),
               event.code, static_cast<long long>(event.srcmsglen), event.flags,
               event.expected_pid, event.request.magic, event.request.version,
               event.request.type, event.request.request_id, event.request.generation,
               event.system_messages, errno_name(event.error));

    const char go = 'R';
    const int control_rc = write_all(control_fd, &go, 1);
    rc = read_all_timeout(event_fd, &event, sizeof(event), 3000);
    const bool late_ok =
        rc == 0 && event.stage == kNcLateReply && event.reply_rc == -1 &&
        event.reply_err == ESRCH;
    print_live("late_reply", "rc=%d errno=%s errno_value=%d", event.reply_rc,
               errno_name(event.reply_err), event.reply_err);

    rc = read_all_timeout(event_fd, &event, sizeof(event), 3000);
    const bool pulse_ok = rc == 0 && event.stage == kNcDone &&
                          event.unblock_seen == 0 && event.error == 0;
    print_live("pulse_check",
               "unblock_pulse_seen=%d disconnect_pulses=%d error=%s "
               "without_unblock_flag=1",
               event.unblock_seen, event.disconnect_count,
               errno_name(event.error));

    (void)name_close(coid);
    if (control_rc != 0) {
        return 2;
    }
    return (reply_timeout && received_ok && late_ok && pulse_ok) ? 0 : 2;
}

}  // namespace name_check_detail

inline int name_service_check(const char* uuid) {
    using namespace name_check_detail;
    if (!canonical_uuid(uuid)) {
        return 64;
    }
    char name[64];
    if (!build_run_name(name, sizeof(name), uuid, "preflight")) {
        return 64;
    }

    const int functional_rc = run_functional_checks();

    int event_pipe[2] = {-1, -1};
    int control_pipe[2] = {-1, -1};
    if (pipe(event_pipe) != 0) {
        std::printf("T02 name-check live pipe=FAIL errno=%s errno_value=%d\n",
                    errno_name(errno), errno);
        return 2;
    }
    if (pipe(control_pipe) != 0) {
        const int pipe_error = errno;
        (void)close(event_pipe[0]);
        (void)close(event_pipe[1]);
        std::printf("T02 name-check live pipe=FAIL errno=%s errno_value=%d\n",
                    errno_name(pipe_error), pipe_error);
        return 2;
    }

    const pid_t child = fork();
    if (child < 0) {
        const int fork_error = errno;
        (void)close(event_pipe[0]);
        (void)close(event_pipe[1]);
        (void)close(control_pipe[0]);
        (void)close(control_pipe[1]);
        std::printf("T02 name-check live fork=FAIL errno=%s errno_value=%d\n",
                    errno_name(fork_error), fork_error);
        return 2;
    }
    if (child == 0) {
        (void)close(event_pipe[0]);
        (void)close(control_pipe[1]);
        const int child_rc = child_main(name, event_pipe[1], control_pipe[0]);
        (void)close(event_pipe[1]);
        (void)close(control_pipe[0]);
        _exit(child_rc);
    }

    (void)close(event_pipe[1]);
    (void)close(control_pipe[0]);
    int rc = parent_main(name, child, event_pipe[0], control_pipe[1]);
    (void)close(event_pipe[0]);
    (void)close(control_pipe[1]);

    int status = 0;
    const int reap_rc = reap_child(child, 3000, &status);
    if (reap_rc != 0) {
        print_live("child_reap", "ok=0 errno=%s errno_value=%d",
                   errno_name(reap_rc), reap_rc);
        if (rc == 0) {
            rc = 2;
        }
    } else if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) {
        const int child_exit = WIFEXITED(status) ? WEXITSTATUS(status) : 2;
        print_live("child_reap", "ok=0 exit=%d", child_exit);
        if (rc == 0) {
            rc = child_exit == 3 ? 3 : 2;
        }
    } else {
        print_live("child_reap", "ok=1 exit=0");
    }

    if (functional_rc != 0 && rc == 0) {
        rc = functional_rc;
    }
    std::fflush(stdout);
    return rc;
}

}  // namespace rl
