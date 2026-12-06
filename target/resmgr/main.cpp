/*
 * rl-sensor-resmgr: optional QNX 8.0 resource manager exposing a virtual
 * sensor at /dev/resiliencelab/sensor0.  The data node returns fixed-width
 * text records; the control node accepts bounded, self-expiring fault
 * commands; devctl reports the current sample status.
 *
 * This program is never part of target/Makefile's default build.  It attaches
 * a real pathname node and never imitates the node with a plain file.  If the
 * running account lacks PROCMGR_AID_PATHSPACE it prints one RESMGR_UNAVAILABLE
 * line and exits with a documented non-zero code.
 */

#include "protocol.hpp"
#include "sensor_state.hpp"

#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#include <sys/resmgr.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include <atomic>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

namespace {

using rl::resmgr::FaultMode;
using rl::resmgr::Sample;
using rl::resmgr::SensorState;
using rl::resmgr::SensorStatus;

constexpr int kExitOk = 0;
constexpr int kExitUsage = 2;
constexpr int kExitPathspace = 20;
constexpr int kExitAttach = 21;
constexpr int kExitDispatch = 22;
constexpr int kExitRuntime = 23;
constexpr int kExitClient = 24;

constexpr std::uint64_t kNanosecondsPerSecond = 1'000'000'000ULL;

volatile sig_atomic_t g_stop = 0;
volatile sig_atomic_t g_stop_signal = 0;
volatile sig_atomic_t g_tick = 0;

iofunc_attr_t g_directory_attr;
iofunc_attr_t g_data_attr;
iofunc_attr_t g_control_attr;
SensorState g_state;
char g_record[rl::resmgr::kRecordSize + 1];
timer_t g_timer{};
bool g_timer_active = false;
std::uint64_t g_watchdog_deadline_ns = 0;
std::atomic<bool> g_shutdown_complete{false};
constexpr std::uint64_t kWatchdogGraceNs = 5 * kNanosecondsPerSecond;

std::uint64_t monotonic_ns() {
    struct timespec now {};
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) {
        return 0;
    }
    return static_cast<std::uint64_t>(now.tv_sec) * kNanosecondsPerSecond +
           static_cast<std::uint64_t>(now.tv_nsec);
}

// Last-resort bound: if the dispatch loop cannot reach its own lifetime check
// (for example a blocked stdout write), force process exit after the clean
// deadline plus a short grace period.  QNX removes the pathname attachments
// when the process dies, so this cannot leave the nodes behind.
void* watchdog_main(void*) {
    sigset_t blocked;
    sigemptyset(&blocked);
    sigaddset(&blocked, SIGTERM);
    sigaddset(&blocked, SIGINT);
    sigaddset(&blocked, SIGALRM);
    pthread_sigmask(SIG_BLOCK, &blocked, nullptr);
    while (!g_shutdown_complete.load(std::memory_order_acquire)) {
        if (monotonic_ns() >= g_watchdog_deadline_ns) {
            std::_Exit(kExitRuntime);
        }
        struct timespec pause {};
        pause.tv_nsec = 100'000'000;
        nanosleep(&pause, nullptr);
    }
    return nullptr;
}

void format_record(const Sample& sample) {
    std::snprintf(g_record, sizeof g_record,
                  "seq=%012llu ts_ns=%019llu speed_mm_s=%+08d status=%-7s\n",
                  static_cast<unsigned long long>(sample.seq),
                  static_cast<unsigned long long>(sample.ts_ns),
                  static_cast<int>(sample.speed_mm_s),
                  rl::resmgr::status_name(sample.mode));
}

void print_status(const Sample& sample) {
    std::printf(
        "RESMGR status seq=%llu ts_ns=%llu speed_mm_s=%d state=%s fault=%s "
        "remaining_ms=%u\n",
        static_cast<unsigned long long>(sample.seq),
        static_cast<unsigned long long>(sample.ts_ns),
        static_cast<int>(sample.speed_mm_s),
        rl::resmgr::status_name(sample.mode), rl::resmgr::mode_name(sample.mode),
        static_cast<unsigned>(sample.remaining_ms));
    std::fflush(stdout);
}

void report_expired() {
    const FaultMode expired = g_state.take_expired();
    if (expired == FaultMode::None) {
        return;
    }
    std::printf("RESMGR_FAULT result=expired mode=%s\n",
                rl::resmgr::mode_name(expired));
    std::fflush(stdout);
}

FaultMode fault_mode_from_name(const char* text) {
    if (std::strcmp(text, "stale") == 0) {
        return FaultMode::Stale;
    }
    if (std::strcmp(text, "invalid") == 0) {
        return FaultMode::Invalid;
    }
    if (std::strcmp(text, "anomaly") == 0) {
        return FaultMode::Anomaly;
    }
    return FaultMode::None;
}

int sensor_read(resmgr_context_t* ctp, io_read_t* msg, iofunc_ocb_t* ocb) {
    if (ocb->attr == &g_directory_attr) {
        return EISDIR;
    }
    if (ocb->attr == &g_control_attr) {
        return EACCES;
    }
    int nonblock = 0;
    int status = iofunc_read_verify(ctp, msg, ocb, &nonblock);
    if (status != EOK) {
        return status;
    }
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) {
        return ENOSYS;
    }
    const std::size_t requested = static_cast<std::size_t>(_IO_READ_GET_NBYTES(msg));
    if (requested == 0) {
        _IO_SET_READ_NBYTES(ctp, 0);
        return EOK;
    }
    const Sample sample = g_state.sample(monotonic_ns());
    report_expired();
    format_record(sample);
    const std::size_t reply = requested < rl::resmgr::kRecordSize
                                  ? requested
                                  : rl::resmgr::kRecordSize;
    _IO_SET_READ_NBYTES(ctp, reply);
    SETIOV(ctp->iov, g_record, reply);
    return _RESMGR_NPARTS(1);
}

int sensor_write(resmgr_context_t* ctp, io_write_t* msg, iofunc_ocb_t* ocb) {
    if (ocb->attr == &g_directory_attr) {
        return EISDIR;
    }
    if (ocb->attr != &g_control_attr) {
        return EACCES;
    }
    int nonblock = 0;
    int status = iofunc_write_verify(ctp, msg, ocb, &nonblock);
    if (status != EOK) {
        return status;
    }
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) {
        return ENOSYS;
    }
    const std::size_t count = static_cast<std::size_t>(_IO_WRITE_GET_NBYTES(msg));
    if (count == 0) {
        _IO_SET_WRITE_NBYTES(ctp, 0);
        return EOK;
    }
    if (count > rl::resmgr::kMaxControlBytes) {
        std::printf("RESMGR_CONTROL result=rejected reason=oversized bytes=%zu\n",
                    count);
        std::fflush(stdout);
        return EMSGSIZE;
    }
    char command[rl::resmgr::kMaxControlBytes + 1] = {};
    const ssize_t received = resmgr_msgread(ctp, command, count, sizeof(io_write_t));
    if (received < 0) {
        return errno;
    }
    if (static_cast<std::size_t>(received) != count) {
        return EINVAL;
    }
    std::string text(command, count);
    while (!text.empty() &&
           (text.back() == '\n' || text.back() == '\r' || text.back() == ' ' ||
            text.back() == '\t')) {
        text.pop_back();
    }
    while (!text.empty() && (text.front() == ' ' || text.front() == '\t')) {
        text.erase(text.begin());
    }

    if (text == "clear") {
        g_state.clear_fault();
        std::printf("RESMGR_FAULT mode=none result=cleared\n");
        std::fflush(stdout);
        _IO_SET_WRITE_NBYTES(ctp, count);
        return EOK;
    }

    char mode_text[16] = {};
    unsigned seconds = 0;
    char extra = 0;
    if (std::sscanf(text.c_str(), "fault %15s %u %c", mode_text, &seconds, &extra) != 2) {
        std::printf("RESMGR_CONTROL result=rejected reason=invalid_command\n");
        std::fflush(stdout);
        return EINVAL;
    }
    const FaultMode mode = fault_mode_from_name(mode_text);
    if (mode == FaultMode::None ||
        !g_state.apply_fault(mode, seconds, monotonic_ns())) {
        std::printf(
            "RESMGR_CONTROL result=rejected reason=invalid_fault mode=%s "
            "seconds=%u max_seconds=%u\n",
            mode_text, seconds, rl::resmgr::kMaxFaultSeconds);
        std::fflush(stdout);
        return EINVAL;
    }
    std::printf("RESMGR_FAULT result=active mode=%s seconds=%u remaining_ms=%u\n",
                rl::resmgr::mode_name(mode), seconds,
                static_cast<unsigned>(g_state.remaining_ms(monotonic_ns())));
    std::fflush(stdout);
    _IO_SET_WRITE_NBYTES(ctp, count);
    return EOK;
}

int sensor_devctl(resmgr_context_t* ctp, io_devctl_t* msg, iofunc_ocb_t* ocb) {
    const int default_status = iofunc_devctl_default(ctp, msg, ocb);
    if (default_status != _RESMGR_DEFAULT) {
        return default_status;
    }
    if (msg->i.dcmd != DCMD_RL_SENSOR_STATUS) {
        return ENOTSUP;
    }
    if (msg->i.nbytes < sizeof(SensorStatus)) {
        return EINVAL;
    }
    const Sample sample = g_state.sample(monotonic_ns());
    report_expired();
    auto* result = static_cast<SensorStatus*>(_DEVCTL_DATA(msg->o));
    result->seq = sample.seq;
    result->ts_ns = sample.ts_ns;
    result->speed_mm_s = sample.speed_mm_s;
    result->mode = static_cast<std::uint32_t>(sample.mode);
    result->remaining_ms = sample.remaining_ms;
    result->reserved = 0;
    std::memset(&msg->o, 0, sizeof msg->o);
    msg->o.nbytes = static_cast<unsigned>(sizeof(SensorStatus));
    SETIOV(ctp->iov, &msg->o, sizeof msg->o + sizeof(SensorStatus));
    return _RESMGR_NPARTS(1);
}

void on_signal(int signo) {
    if (signo == SIGALRM) {
        g_tick = 1;
        return;
    }
    g_stop = 1;
    g_stop_signal = signo;
}

void remove_timer() {
    if (g_timer_active) {
        timer_delete(g_timer);
        g_timer_active = false;
    }
}

bool install_signal_timer() {
    struct sigaction action {};
    action.sa_handler = on_signal;
    sigemptyset(&action.sa_mask);
    action.sa_flags = 0;
    if (sigaction(SIGTERM, &action, nullptr) != 0 ||
        sigaction(SIGINT, &action, nullptr) != 0 ||
        sigaction(SIGALRM, &action, nullptr) != 0) {
        return false;
    }
    struct sigevent event {};
    event.sigev_notify = SIGEV_SIGNAL;
    event.sigev_signo = SIGALRM;
    if (timer_create(CLOCK_MONOTONIC, &event, &g_timer) != 0) {
        return false;
    }
    g_timer_active = true;
    struct itimerspec interval {};
    interval.it_value.tv_sec = 1;
    interval.it_interval.tv_sec = 1;
    if (timer_settime(g_timer, 0, &interval, nullptr) != 0) {
        remove_timer();
        return false;
    }
    return true;
}

int attach_failure(const char* node, dispatch_t* dpp, int directory_id,
                   int data_id) {
    const int error = errno;
    const bool denied = (error == EPERM || error == EACCES);
    std::printf("RESMGR_UNAVAILABLE reason=%s node=%s errno=%d detail=%s\n",
                denied ? "pathspace_denied" : "attach_failed", node, error,
                std::strerror(error));
    std::fflush(stdout);
    if (data_id != -1) {
        resmgr_detach(dpp, data_id, _RESMGR_DETACH_ALL);
    }
    if (directory_id != -1) {
        resmgr_detach(dpp, directory_id, _RESMGR_DETACH_ALL);
    }
    dispatch_destroy(dpp);
    return denied ? kExitPathspace : kExitAttach;
}

int run_server(int lifetime_seconds) {
    resmgr_connect_funcs_t connect_funcs {};
    resmgr_io_funcs_t io_funcs {};
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect_funcs,
                     _RESMGR_IO_NFUNCS, &io_funcs);
    io_funcs.read = sensor_read;
    io_funcs.read64 = sensor_read;
    io_funcs.write = sensor_write;
    io_funcs.write64 = sensor_write;
    io_funcs.devctl = sensor_devctl;

    iofunc_attr_init(&g_directory_attr, S_IFDIR | 0755, nullptr, nullptr);
    iofunc_attr_init(&g_data_attr, S_IFCHR | 0644, nullptr, nullptr);
    iofunc_attr_init(&g_control_attr, S_IFCHR | 0600, nullptr, nullptr);

    dispatch_t* dpp = dispatch_create();
    if (dpp == nullptr) {
        std::printf("RESMGR_UNAVAILABLE reason=dispatch_create errno=%d detail=%s\n",
                    errno, std::strerror(errno));
        return kExitDispatch;
    }

    resmgr_attr_t resmgr_attr {};
    resmgr_attr.nparts_max = 4;
    resmgr_attr.msg_max_size = 1024;

    const int directory_id =
        resmgr_attach(dpp, &resmgr_attr, rl::resmgr::kDirectoryPath, _FTYPE_ANY,
                      _RESMGR_FLAG_DIR, &connect_funcs, &io_funcs,
                      &g_directory_attr);
    if (directory_id == -1) {
        return attach_failure(rl::resmgr::kDirectoryPath, dpp, -1, -1);
    }
    const int data_id =
        resmgr_attach(dpp, &resmgr_attr, rl::resmgr::kDataPath, _FTYPE_ANY, 0,
                      &connect_funcs, &io_funcs, &g_data_attr);
    if (data_id == -1) {
        return attach_failure(rl::resmgr::kDataPath, dpp, directory_id, -1);
    }
    const int control_id =
        resmgr_attach(dpp, &resmgr_attr, rl::resmgr::kControlPath, _FTYPE_ANY, 0,
                      &connect_funcs, &io_funcs, &g_control_attr);
    if (control_id == -1) {
        return attach_failure(rl::resmgr::kControlPath, dpp, directory_id,
                              data_id);
    }

    dispatch_context_t* context = dispatch_context_alloc(dpp);
    if (context == nullptr) {
        std::printf("RESMGR_UNAVAILABLE reason=dispatch_context errno=%d detail=%s\n",
                    errno, std::strerror(errno));
        resmgr_detach(dpp, control_id, _RESMGR_DETACH_ALL);
        resmgr_detach(dpp, data_id, _RESMGR_DETACH_ALL);
        resmgr_detach(dpp, directory_id, _RESMGR_DETACH_ALL);
        dispatch_destroy(dpp);
        return kExitDispatch;
    }
    if (!install_signal_timer()) {
        std::printf("RESMGR_UNAVAILABLE reason=signal_timer errno=%d detail=%s\n",
                    errno, std::strerror(errno));
        resmgr_detach(dpp, control_id, _RESMGR_DETACH_ALL);
        resmgr_detach(dpp, data_id, _RESMGR_DETACH_ALL);
        resmgr_detach(dpp, directory_id, _RESMGR_DETACH_ALL);
        dispatch_destroy(dpp);
        return kExitDispatch;
    }

    const std::uint64_t start_ns = monotonic_ns();
    const std::uint64_t lifetime_ns =
        static_cast<std::uint64_t>(lifetime_seconds) * kNanosecondsPerSecond;
    g_watchdog_deadline_ns = start_ns + lifetime_ns + kWatchdogGraceNs;
    pthread_t watchdog{};
    if (pthread_create(&watchdog, nullptr, watchdog_main, nullptr) != 0) {
        std::printf("RESMGR_UNAVAILABLE reason=watchdog_thread errno=%d detail=%s\n",
                    errno, std::strerror(errno));
        resmgr_detach(dpp, control_id, _RESMGR_DETACH_ALL);
        resmgr_detach(dpp, data_id, _RESMGR_DETACH_ALL);
        resmgr_detach(dpp, directory_id, _RESMGR_DETACH_ALL);
        dispatch_destroy(dpp);
        remove_timer();
        return kExitDispatch;
    }
    pthread_detach(watchdog);
    std::printf(
        "RESMGR_READY node=%s ctl=%s uid=%u pid=%d data_mode=0644 ctl_mode=0600 "
        "record_bytes=%zu max_lifetime_s=%d\n",
        rl::resmgr::kDataPath, rl::resmgr::kControlPath,
        static_cast<unsigned>(getuid()), static_cast<int>(getpid()),
        rl::resmgr::kRecordSize, lifetime_seconds);
    std::fflush(stdout);

    const char* stop_reason = "runtime_error";
    int exit_code = kExitOk;
    for (;;) {
        if (g_tick) {
            g_tick = 0;
            print_status(g_state.sample(monotonic_ns()));
            report_expired();
        }
        if (g_stop) {
            stop_reason =
                (g_stop_signal == SIGINT) ? "signal:sigint" : "signal:sigterm";
            break;
        }
        const std::uint64_t now_ns = monotonic_ns();
        if (now_ns - start_ns >= lifetime_ns) {
            stop_reason = "max_lifetime";
            break;
        }
        dispatch_context_t* next = dispatch_block(context);
        if (next == nullptr) {
            if (errno == EINTR) {
                continue;
            }
            std::printf(
                "RESMGR_UNAVAILABLE reason=dispatch_block errno=%d detail=%s\n",
                errno, std::strerror(errno));
            std::fflush(stdout);
            exit_code = kExitRuntime;
            stop_reason = "dispatch_error";
            break;
        }
        context = next;
        if (dispatch_handler(context) == -1) {
            std::printf("RESMGR_WARN event=dispatch_handler errno=%d detail=%s\n",
                        errno, std::strerror(errno));
            std::fflush(stdout);
        }
    }

    resmgr_detach(dpp, control_id, _RESMGR_DETACH_ALL);
    resmgr_detach(dpp, data_id, _RESMGR_DETACH_ALL);
    resmgr_detach(dpp, directory_id, _RESMGR_DETACH_ALL);
    dispatch_destroy(dpp);
    remove_timer();
    std::printf("RESMGR_STOP reason=%s seq=%llu uptime_ms=%llu exit=%d\n",
                stop_reason,
                static_cast<unsigned long long>(g_state.seq()),
                static_cast<unsigned long long>((monotonic_ns() - start_ns) /
                                                1'000'000ULL),
                exit_code);
    std::fflush(stdout);
    g_shutdown_complete.store(true, std::memory_order_release);
    return exit_code;
}

int query_node(const char* node) {
    const int fd = open(node, O_RDONLY);
    if (fd < 0) {
        std::printf("SENSOR_QUERY_FAILED node=%s errno=%d detail=%s\n", node,
                    errno, std::strerror(errno));
        return kExitClient;
    }
    SensorStatus status {};
    if (devctl(fd, DCMD_RL_SENSOR_STATUS, &status, sizeof status, nullptr) == -1) {
        const int error = errno;
        close(fd);
        std::printf("SENSOR_QUERY_FAILED node=%s errno=%d detail=%s\n", node,
                    error, std::strerror(error));
        return kExitClient;
    }
    close(fd);
    const auto mode = static_cast<FaultMode>(status.mode);
    std::printf(
        "SENSOR status node=%s seq=%llu ts_ns=%llu speed_mm_s=%d state=%s "
        "fault=%s remaining_ms=%u\n",
        node, static_cast<unsigned long long>(status.seq),
        static_cast<unsigned long long>(status.ts_ns),
        static_cast<int>(status.speed_mm_s), rl::resmgr::status_name(mode),
        rl::resmgr::mode_name(mode), static_cast<unsigned>(status.remaining_ms));
    return kExitOk;
}

bool read_exact(int fd, char* buffer, std::size_t size) {
    std::size_t done = 0;
    while (done < size) {
        const ssize_t received = read(fd, buffer + done, size - done);
        if (received < 0) {
            if (errno == EINTR) {
                continue;
            }
            return false;
        }
        if (received == 0) {
            return false;
        }
        done += static_cast<std::size_t>(received);
    }
    return true;
}

int read_records(const char* node, unsigned count) {
    const int fd = open(node, O_RDONLY);
    if (fd < 0) {
        std::printf("SENSOR_READ_FAILED node=%s errno=%d detail=%s\n", node,
                    errno, std::strerror(errno));
        return kExitClient;
    }
    for (unsigned index = 0; index < count; ++index) {
        char record[rl::resmgr::kRecordSize];
        if (!read_exact(fd, record, sizeof record)) {
            const int error = errno;
            close(fd);
            std::printf("SENSOR_READ_FAILED node=%s record=%u errno=%d detail=%s\n",
                        node, index, error, std::strerror(error));
            return kExitClient;
        }
        if (std::fwrite(record, 1, sizeof record, stdout) != sizeof record) {
            close(fd);
            return kExitClient;
        }
    }
    close(fd);
    std::fflush(stdout);
    return kExitOk;
}

void usage(const char* program) {
    std::fprintf(
        stderr,
        "usage: %s [-l SECONDS]\n"
        "       %s --query [NODE]\n"
        "       %s --read COUNT [NODE]\n"
        "       %s --help\n"
        "Server lifetime defaults to %d s and is capped at %d s.\n",
        program, program, program, program, rl::resmgr::kDefaultLifetimeSeconds,
        rl::resmgr::kHardMaxLifetimeSeconds);
}

int parse_positive(const char* text, long* value) {
    errno = 0;
    char* end = nullptr;
    const long parsed = std::strtol(text, &end, 10);
    if (errno != 0 || end == text || *end != '\0' || parsed <= 0) {
        return -1;
    }
    *value = parsed;
    return 0;
}

}  // namespace

int main(int argc, char** argv) {
    int lifetime_seconds = rl::resmgr::kDefaultLifetimeSeconds;
    if (argc >= 2) {
        const std::string argument = argv[1];
        if (argument == "--help" || argument == "-h") {
            usage(argv[0]);
            return kExitOk;
        }
        if (argument == "--query") {
            if (argc > 3) {
                usage(argv[0]);
                return kExitUsage;
            }
            return query_node(argc == 3 ? argv[2] : rl::resmgr::kDataPath);
        }
        if (argument == "--read") {
            if (argc < 3 || argc > 4) {
                usage(argv[0]);
                return kExitUsage;
            }
            long count = 0;
            if (parse_positive(argv[2], &count) != 0 ||
                count > static_cast<long>(rl::resmgr::kMaxReadCount)) {
                usage(argv[0]);
                return kExitUsage;
            }
            return read_records(argc == 4 ? argv[3] : rl::resmgr::kDataPath,
                                static_cast<unsigned>(count));
        }
        if (argument == "-l" || argument == "--lifetime") {
            if (argc != 3) {
                usage(argv[0]);
                return kExitUsage;
            }
            long requested = 0;
            if (parse_positive(argv[2], &requested) != 0) {
                usage(argv[0]);
                return kExitUsage;
            }
            if (requested > rl::resmgr::kHardMaxLifetimeSeconds) {
                std::printf("RESMGR_WARN lifetime_clamped requested=%ld max=%d\n",
                            requested, rl::resmgr::kHardMaxLifetimeSeconds);
                requested = rl::resmgr::kHardMaxLifetimeSeconds;
            }
            lifetime_seconds = static_cast<int>(requested);
        } else {
            usage(argv[0]);
            return kExitUsage;
        }
    }
    return run_server(lifetime_seconds);
}
