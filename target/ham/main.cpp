/*
 * rl-ham: optional HAM (High Availability Manager) recovery backend.
 *
 * The Supervisor remains the default and only recovery backend for normal
 * runs.  This tool is an explicit, opt-in comparison backend:
 *
 *   RL_HAM_BACKEND=1 rl-ham --run <canonical-lowercase-uuid>
 *
 * It claims an exclusive per-run marker (runs/<run_id>/run-owner), refuses a
 * run directory that already holds supervisor evidence (events.ndjson), asks
 * the HAM to start the fixed sibling probe rl-hamprobe, attaches a CONDDEATH
 * restart action, and waits for the CONDRESTART signal that proves the HAM
 * restarted the process.  It never accepts an arbitrary PID, path or command
 * line: the only process it can affect is the probe it asked the HAM to own.
 *
 *   rl-ham --check        read-only HAM manager availability probe
 *
 * Exit codes: 0 pass, 2 runtime/verification failure, 3 permission or HAM
 * manager blocker, 5 run ownership guard, 64 bad parameters.
 */

#include <ha/ham.h>

#include <cerrno>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <fcntl.h>
#include <limits.h>
#include <string>
#include <sys/stat.h>
#include <unistd.h>

namespace {

constexpr int kExitOk = 0;
constexpr int kExitFail = 2;
constexpr int kExitBlocked = 3;
constexpr int kExitGuard = 5;
constexpr int kExitUsage = 64;

constexpr int kRestartSignal = SIGUSR1;
constexpr int kDeathSignal = SIGUSR2;
constexpr int64_t kRestartWaitNs = 10000000000LL;
constexpr int64_t kProbeLifetimeNs = 1500000000LL;

int64_t monotonic_ns() {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return -1;
    return static_cast<int64_t>(now.tv_sec) * 1000000000LL + now.tv_nsec;
}

bool canonical_uuid(const char* text) {
    if (text == nullptr) return false;
    const size_t length = std::strlen(text);
    if (length != 36) return false;
    for (size_t i = 0; i < length; ++i) {
        const char ch = text[i];
        if (i == 8 || i == 13 || i == 18 || i == 23) {
            if (ch != '-') return false;
        } else if (!((ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'f'))) {
            return false;
        }
    }
    return true;
}

/* The owner marker is shared with host/resiliencelab/ham.py. */
constexpr const char* kOwnerFile = "run-owner";
constexpr const char* kSupervisorEvidence = "events.ndjson";

struct OwnerMarker {
    int fd = -1;
    std::string path;

    OwnerMarker() = default;
    OwnerMarker(const OwnerMarker&) = delete;
    OwnerMarker& operator=(const OwnerMarker&) = delete;
    ~OwnerMarker() {
        if (fd >= 0) close(fd);
        if (!path.empty()) unlink(path.c_str());
    }
};

bool ensure_run_directory(const std::string& run_id, std::string* directory) {
    if (mkdir("runs", 0775) != 0 && errno != EEXIST) return false;
    *directory = std::string("runs/") + run_id;
    if (mkdir(directory->c_str(), 0775) != 0 && errno != EEXIST) return false;
    return true;
}

bool claim_run(const std::string& directory, OwnerMarker* marker, const char** reason) {
    const std::string evidence = directory + "/" + kSupervisorEvidence;
    if (access(evidence.c_str(), F_OK) == 0) {
        *reason = "supervisor-run-evidence";
        return false;
    }
    marker->path = directory + "/" + kOwnerFile;
    marker->fd = open(marker->path.c_str(), O_CREAT | O_EXCL | O_WRONLY, 0644);
    if (marker->fd < 0) {
        *reason = (errno == EEXIST) ? "another-owner" : std::strerror(errno);
        marker->path.clear();
        return false;
    }
    char record[64];
    const int length = std::snprintf(record, sizeof record, "backend=ham\npid=%ld\n",
                                     static_cast<long>(getpid()));
    if (length <= 0 || write(marker->fd, record, static_cast<size_t>(length)) != length) {
        *reason = "owner-marker-write-failed";
        return false;
    }
    return true;
}

bool sibling_probe(const char* argv0, std::string* path) {
    char resolved[PATH_MAX];
    if (realpath("/proc/self/exe", resolved) == nullptr) {
        if (realpath(argv0, resolved) == nullptr) {
            char cwd[PATH_MAX];
            if (getcwd(cwd, sizeof cwd) == nullptr) return false;
            const std::string candidate = std::string(cwd) + "/" + argv0;
            if (realpath(candidate.c_str(), resolved) == nullptr) return false;
        }
    }
    std::string exe(resolved);
    const size_t slash = exe.rfind('/');
    if (slash == std::string::npos) return false;
    *path = exe.substr(0, slash) + "/rl-hamprobe";
    return access(path->c_str(), X_OK) == 0;
}

int check_manager() {
    if (ham_connect(0) != 0) {
        std::printf("RL_HAM check=BLOCKED errno=%d detail=%s\n", errno, std::strerror(errno));
        return kExitBlocked;
    }
    ham_disconnect(0);
    std::printf("RL_HAM check=PASS\n");
    return kExitOk;
}

int run_once(const char* argv0, const char* run_id) {
    if (std::getenv("RL_HAM_BACKEND") == nullptr ||
        std::strcmp(std::getenv("RL_HAM_BACKEND"), "1") != 0) {
        std::printf("RL_HAM result=GUARD run_id=%s reason=explicit-opt-in-required\n", run_id);
        return kExitUsage;
    }
    if (!canonical_uuid(run_id)) {
        std::printf("RL_HAM result=FAIL reason=run-id-not-canonical-uuid\n");
        return kExitUsage;
    }
    std::string probe;
    if (!sibling_probe(argv0, &probe)) {
        /* Fall back to the invoked path when /proc/self/exe is unavailable. */
        std::printf("RL_HAM result=BLOCKED run_id=%s reason=probe-not-found\n", run_id);
        return kExitBlocked;
    }

    std::string directory;
    if (!ensure_run_directory(run_id, &directory)) {
        std::printf("RL_HAM result=BLOCKED run_id=%s reason=run-directory-unavailable errno=%d\n",
                    run_id, errno);
        return kExitBlocked;
    }
    OwnerMarker marker;
    const char* reason = "";
    if (!claim_run(directory, &marker, &reason)) {
        std::printf("RL_HAM result=GUARD run_id=%s reason=%s\n", run_id, reason);
        return kExitGuard;
    }

    sigset_t restart_set;
    sigemptyset(&restart_set);
    sigaddset(&restart_set, kRestartSignal);
    sigaddset(&restart_set, kDeathSignal);
    if (sigprocmask(SIG_BLOCK, &restart_set, nullptr) != 0) {
        std::printf("RL_HAM result=BLOCKED run_id=%s reason=signal-mask errno=%d\n", run_id, errno);
        return kExitBlocked;
    }

    if (ham_connect(0) != 0) {
        std::printf("RL_HAM result=BLOCKED run_id=%s reason=ham-manager-unavailable errno=%d detail=%s\n",
                    run_id, errno, std::strerror(errno));
        return kExitBlocked;
    }

    const std::string entity_name = std::string("rl-ham-") + run_id;
    const int64_t attach_ns = monotonic_ns();
    ham_entity_t* entity = ham_attach(entity_name.c_str(), 0, 0, probe.c_str(), 0);
    if (entity == nullptr) {
        std::printf("RL_HAM result=FAIL run_id=%s reason=ham-attach errno=%d detail=%s\n",
                    run_id, errno, std::strerror(errno));
        ham_disconnect(0);
        return kExitFail;
    }

    ham_condition_t* death =
        ham_condition(entity, CONDDEATH, "death", HREARMAFTERRESTART);
    ham_action_t* death_notify =
        death == nullptr
            ? nullptr
            : ham_action_notify_signal(death, "death-notify", 0, getpid(),
                                       kDeathSignal, 0, 0, 0);
    ham_action_t* restart =
        death == nullptr ? nullptr
                         : ham_action_restart(death, "restart", probe.c_str(),
                                              HREARMAFTERRESTART);
    ham_condition_t* restarted = ham_condition(entity, CONDRESTART, "restarted", 0);
    ham_action_t* notify =
        restarted == nullptr
            ? nullptr
            : ham_action_notify_signal(restarted, "notify", 0, getpid(),
                                       kRestartSignal, 0, 0, 0);
    if (death == nullptr || death_notify == nullptr || restart == nullptr ||
        restarted == nullptr || notify == nullptr) {
        std::printf("RL_HAM result=FAIL run_id=%s reason=ham-condition-or-action errno=%d detail=%s\n",
                    run_id, errno, std::strerror(errno));
        ham_detach(entity, 0);
        ham_disconnect(0);
        return kExitFail;
    }

    struct timespec timeout;
    timeout.tv_sec = static_cast<time_t>(kRestartWaitNs / 1000000000LL);
    timeout.tv_nsec = static_cast<long>(kRestartWaitNs % 1000000000LL);
    int64_t death_ns = 0;
    int64_t restart_ns = 0;
    for (int i = 0; i < 3 && restart_ns == 0; ++i) {
        const int received = sigtimedwait(&restart_set, nullptr, &timeout);
        if (received == kRestartSignal) {
            restart_ns = monotonic_ns();
        } else if (received == kDeathSignal) {
            death_ns = monotonic_ns();
        } else {
            break;
        }
    }
    if (restart_ns != 0 && death_ns == 0) {
        struct timespec brief;
        brief.tv_sec = 0;
        brief.tv_nsec = 200000000L;
        const int late = sigtimedwait(&restart_set, nullptr, &brief);
        if (late == kDeathSignal) death_ns = monotonic_ns();
    }

    int result;
    if (restart_ns != 0) {
        const int64_t attach_to_restart_us =
            attach_ns > 0 ? (restart_ns - attach_ns) / 1000 : -1;
        const int64_t death_to_restart_us =
            (death_ns > 0 && restart_ns > death_ns) ? (restart_ns - death_ns) / 1000 : -1;
        if (death_to_restart_us >= 0) {
            std::printf("RL_HAM result=PASS run_id=%s backend=ham entity=%s event=restart "
                        "attach_to_restart_us=%lld restart_latency_us=%lld "
                        "latency_method=death-notify-to-restart-signal\n",
                        run_id, entity_name.c_str(),
                        static_cast<long long>(attach_to_restart_us),
                        static_cast<long long>(death_to_restart_us));
        } else {
            const int64_t estimate =
                attach_to_restart_us > 0 ? attach_to_restart_us - kProbeLifetimeNs / 1000 : -1;
            std::printf("RL_HAM result=PASS run_id=%s backend=ham entity=%s event=restart "
                        "attach_to_restart_us=%lld restart_latency_us=%lld "
                        "latency_method=attach-plus-probe-lifetime-estimate\n",
                        run_id, entity_name.c_str(),
                        static_cast<long long>(attach_to_restart_us),
                        static_cast<long long>(estimate));
        }
        result = kExitOk;
    } else {
        std::printf("RL_HAM result=FAIL run_id=%s reason=no-restart event=timeout\n", run_id);
        result = kExitFail;
    }

    if (ham_detach(entity, 0) != 0) {
        std::printf("RL_HAM result=WARN run_id=%s detail=ham-detach errno=%d\n", run_id, errno);
    }
    ham_disconnect(0);
    return result;
}

void usage() {
    std::fprintf(stderr,
                 "usage: rl-ham --check\n"
                 "       RL_HAM_BACKEND=1 rl-ham --run <canonical-lowercase-uuid>\n");
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--check") == 0) {
        return check_manager();
    }
    if (argc == 3 && std::strcmp(argv[1], "--run") == 0) {
        return run_once(argv[0], argv[2]);
    }
    usage();
    return kExitUsage;
}
