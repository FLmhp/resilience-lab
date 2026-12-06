/*
 * ResilienceLab supervisor.
 *
 * Fixed presets only:
 *   rl-supervisor --preset name-check   --run-id <canonical-lowercase-uuid>
 *   rl-supervisor --preset baseline     --run-id <canonical-lowercase-uuid>
 *   rl-supervisor --preset watchdog-check --run-id <canonical-lowercase-uuid>
 *   RL_EXPERIMENT_MODE=1 rl-supervisor --preset fusion-crash
 *       --mode <protected|unprotected> --run-id <canonical-lowercase-uuid>
 *   RL_EXPERIMENT_MODE=1 rl-supervisor --preset baseline-events
 *       --mode <protected|unprotected> --run-id <canonical-lowercase-uuid>
 *   RL_EXPERIMENT_MODE=1 rl-supervisor --preset fusion-restart-exhaust
 *       --mode protected --run-id <canonical-lowercase-uuid>
 *   RL_EXPERIMENT_MODE=1 rl-supervisor --preset fusion-delay
 *       --mode <protected|unprotected> --run-id <canonical-lowercase-uuid>
 *   RL_EXPERIMENT_MODE=1 rl-supervisor --preset cpu-load
 *       --mode <protected|unprotected> --run-id <canonical-lowercase-uuid>
 *   RL_EXPERIMENT_MODE=1 rl-supervisor --preset sensor-fault
 *       --mode <protected|unprotected> --run-id <canonical-lowercase-uuid>
 *
 * The baseline preset keeps the T02 behaviour unchanged.  The baseline-events
 * preset runs the identical workload with v1 telemetry and no fault.  The
 * fusion-crash preset owns exactly the children it spawns, kills only its own
 * registered Fusion generation once at T0+4000 ms, restarts it with a
 * generation bump and 100 ms backoff under the protected mode, and writes v1
 * event envelopes to runs/<run_id>/events.ndjson through a single
 * non-critical collector.  The fusion-restart-exhaust preset reuses that
 * crash path but kills each protected restart attempt 250 ms after it reports
 * Running, so the frozen max_restarts=3 budget is genuinely exhausted and the
 * supervisor latches without starting a fifth generation.
 * The fusion-delay preset arms one bounded 30 ms REPLY delay window in the
 * registered Fusion generation from T0+4000 ms for 1000 ms, never restarts,
 * and requires Fusion's applied/cleared pulses before reporting success.
 * The cpu-load preset starts the registered rl-cpuload worker with a frozen
 * 50% / 4000 ms duty cycle and kills only that child at deadline + 500 ms.
 * The sensor-fault preset runs one bounded 1600 ms Sensor program covering
 * stale_timestamp, invalid_status, bounded_value_anomaly and delayed_update.
 * No arbitrary PID, command, path, endpoint or fault target is accepted.
 *
 * Exit codes: 0 completed run, 2 verification/runtime failure, 3 permission
 * blocker, 64 bad parameters.
 */

#include <algorithm>
#include <cerrno>
#include <atomic>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <fcntl.h>
#include <openssl/evp.h>
#include <poll.h>
#include <sched.h>
#include <spawn.h>
#include <string>
#include <sys/neutrino.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include "../common/baseline.hpp"
#include "../common/extended.hpp"
#include "../common/ipc.hpp"
#include "../common/telemetry.hpp"
#include "../common/timing.hpp"

/*
 * QNX's <unistd.h> may expose environ either as a variable declaration or,
 * for some link models, as a function-like macro.  Do not redeclare it when
 * the macro form is active.
 */
#if !defined(environ)
extern "C" {
extern char **environ;
}
#endif

namespace {

constexpr int kExitOk = 0;
constexpr int kExitVerify = 2;
constexpr int kExitPermission = 3;
constexpr int kExitUsage = 64;

constexpr int kChildCount = 3;
constexpr int kMaxChildren = 8;

/* Startup reservation: children must be Ready before this shared T0. */
constexpr int64_t kStartupMarginNs = 2000000000LL;
/* Time allowed after the 12 s window for stdout evidence + Summary. */
constexpr int64_t kSummaryGraceNs = 5000000000LL;
/* Hard local watchdog; nothing may block past this. */
constexpr int64_t kWatchdogNs = 60000000000LL;
/* Fixed watchdog diagnostic: spawn after 5 s so the child-side alarm(60)
 * cannot win, then place T0 at +70 s so only the hard deadline can fire. */
constexpr int64_t kWatchdogCheckSpawnDelayNs = 5000000000LL;
constexpr int64_t kWatchdogCheckT0Ns = 70000000000LL;
constexpr int64_t kWaitSliceNs = 50000000LL;

/* fusion-crash preset (experiments/fusion-crash.yaml). The fault instant is
 * shared with the workload side so fallback telemetry lines up with it. */
constexpr int64_t kCrashBackoffNs = 100000000LL;
constexpr int kCrashMaxRestarts = 3;
constexpr uint32_t kCrashExpectedCycles = 1200u; /* duration_us / period_us */
constexpr int64_t kHeartbeatPeriodNs = 50000000LL;
constexpr int64_t kHeartbeatMissNs = 150000000LL;
constexpr const char *kCrashConfigHashProtected =
    "7c3fe4cb4bbd52131e1a30e805001ac702773ec345ab400be383fa2b57ef275f";
constexpr const char *kCrashConfigHashUnprotected =
    "fe043bfb061310bf2ef708c966df7efe92e847d0f8e2d8252d0eb3323a1dc1d8";
constexpr const char *kFaultId = "crash-1";

/* baseline-events preset (experiments/baseline.yaml, fault=null).  The T02
 * ``baseline`` preset above keeps its historical no-event behaviour; the
 * gateway maps the same frozen baseline config bytes to this event-emitting
 * preset so B01/B02 can be verified through the v1 evidence path. */
constexpr const char *kBaselineEventsHashProtected =
    "355121f63820a1b91006bc05b02daceb24498fb7208c3ac015d46cbb0620099b";
constexpr const char *kBaselineEventsHashUnprotected =
    "a43ae2b7178355e3cbfc84b777d48d77155282483d00d460bc1e8f5b53aa2809";

/* fusion-restart-exhaust preset (experiments/fusion-restart-exhaust.yaml).
 * Every restart attempt is killed 250 ms after the new generation reports
 * Running, so the frozen max_restarts=3 budget is genuinely exhausted. */
constexpr const char *kExhaustConfigHashProtected =
    "087d27874257618f2860a151facbd7c40edf92058e821acc3091736c8eff1678";
constexpr int64_t kExhaustKillDelayNs = 250000000LL;
constexpr uint32_t kExhaustAttempts = 3u;

struct ExperimentProfile {
  const char *label;
  const char *hash_protected;
  const char *hash_unprotected;
  bool has_fault;
  const char *fault_id;
  int max_restarts;
  bool exhaust;
};

const ExperimentProfile kCrashProfile = {
    "fusion-crash", kCrashConfigHashProtected, kCrashConfigHashUnprotected,
    true, kFaultId, kCrashMaxRestarts, false};
const ExperimentProfile kBaselineEventsProfile = {
    "baseline-events", kBaselineEventsHashProtected,
    kBaselineEventsHashUnprotected, false, nullptr, 0, false};
const ExperimentProfile kExhaustProfile = {
    "fusion-restart-exhaust", kExhaustConfigHashProtected, nullptr, true,
    kFaultId, kCrashMaxRestarts, true};

/* fusion-delay preset (experiments/fusion-delay.yaml).  The experiment is
 * frozen: 30 ms reply delay for 1000 ms starting at T0+4000 ms, no restart. */
constexpr int64_t kDelayFaultAtNs = 4000000000LL;
constexpr int32_t kDelayMs = 30;
constexpr int32_t kDelayHoldMs = 1000;
constexpr uint32_t kDelayExpectedCycles = 1200u;
constexpr uint32_t kDelayExpectedFusionCycles = 600u;
constexpr const char *kDelayFaultId = "delay-1";
constexpr const char *kDelayConfigHashProtected =
    "23fb1fc9771562ab6b7ae89f26922f6b397f9dfb072e13790b2b830225de525c";
constexpr const char *kDelayConfigHashUnprotected =
    "d59e31ae5fc1278695d445c530a7e6f93cf8ecbbea71f03f03257d561f406518";

/* P1-01 cpu-load preset (experiments/cpu-load.yaml).  Frozen 50% duty cycle
 * for 4000 ms starting at T0+4000 ms.  The worker self-terminates at the
 * deadline; the supervisor kills this exact child at deadline + 500 ms. */
constexpr int64_t kCpuLoadAtNs = 4000000000LL;
constexpr int64_t kCpuLoadDurationNs = 4000000000LL;
constexpr int32_t kCpuLoadIntensity = 50;
constexpr const char *kCpuLoadConfigHashProtected =
    "4017693101e6f3e5f2da239f674f29a8df4a9b02272c79d9200d3d4859a14a4c";
constexpr const char *kCpuLoadConfigHashUnprotected =
    "fb488bbbd962f44c7a9c504fed1d0bb55734a9e3c4cf48d269b20223f16e7d80";

/* P1-02 sensor-fault preset (experiments/sensor-fault.yaml).  One 1600 ms
 * program splits into four 400 ms sub-windows: stale_timestamp,
 * invalid_status, bounded_value_anomaly, delayed_update; then valid again. */
constexpr int64_t kSensorFaultAtNs = 4000000000LL;
constexpr int64_t kSensorFaultDurationNs = 1600000000LL;
constexpr uint32_t kSensorFaultModes = rl::kSensorFaultAllModes;
constexpr const char *kSensorFaultConfigHashProtected =
    "1fed6fb7b9074d6f779e84f728fbf2b6bd570668c6bff31baccb1570d6ec0acd";
constexpr const char *kSensorFaultConfigHashUnprotected =
    "3b93a2fe3488f5c12be400b6c8b3693c2ba659e59a91b287506f8c76123924e5";

/* Optional P1 worker plan attached to the shared experiment runner. */
enum class ExtendedPlanKind { None = 0, CpuLoad = 1, SensorFault = 2 };

struct ExtendedPlan {
  ExtendedPlanKind kind = ExtendedPlanKind::None;
  int64_t at_ns = 0;          /* offset from the shared T0 */
  int64_t duration_ns = 0;
  int32_t intensity_percent = 0;
  uint32_t sensor_mode_mask = 0;
  const char *fault_id = nullptr;
};

const ExperimentProfile kCpuLoadProfile = {
    "cpu-load", kCpuLoadConfigHashProtected, kCpuLoadConfigHashUnprotected,
    false, nullptr, 0, false};
const ExperimentProfile kSensorFaultProfile = {
    "sensor-fault", kSensorFaultConfigHashProtected,
    kSensorFaultConfigHashUnprotected, false, nullptr, 0, false};

constexpr uint32_t kExpectedCycles[kChildCount] = {1200u, 600u, 1200u};
constexpr const char *kServiceNames[kChildCount] = {"sensor", "fusion", "control"};
constexpr const char *kServiceExecutables[kChildCount] = {
    "./rl-sensor", "./rl-fusion", "./rl-control"};

static_assert(sizeof(rl::Registration) == 72,
              "Registration must be a fixed 72-byte wire record");
static_assert(sizeof(rl::Ready) == 4, "Ready must be a fixed 4-byte record");
static_assert(sizeof(rl::Summary) == 40,
              "Summary must be a fixed 40-byte record");
static_assert(rl::kReportFd == 3, "T02 report fd is fixed at 3");

volatile sig_atomic_t g_stop = 0;

void handle_stop_signal(int) { g_stop = 1; }

void install_signal_handlers() {
  struct sigaction action;
  std::memset(&action, 0, sizeof action);
  action.sa_handler = handle_stop_signal;
  sigemptyset(&action.sa_mask);
  action.sa_flags = 0; /* let poll()/sleep observe EINTR promptly */

  (void)sigaction(SIGINT, &action, nullptr);
  (void)sigaction(SIGTERM, &action, nullptr);
  (void)sigaction(SIGHUP, &action, nullptr);
  (void)::signal(SIGPIPE, SIG_IGN);
}

struct Failure {
  bool ok = true;
  int code = 0;
  const char *reason = "";
  char detail[192] = {};
};

Failure failf(int code, const char *reason, const char *format, ...) {
  Failure failure;
  failure.ok = false;
  failure.code = code;
  failure.reason = reason;

  if (format != nullptr) {
    va_list arguments;
    va_start(arguments, format);
    std::vsnprintf(failure.detail, sizeof failure.detail, format, arguments);
    va_end(arguments);
  }
  return failure;
}

struct Child {
  const char *name = nullptr;
  const char *executable = nullptr;
  pid_t pid = -1;
  int reg[2] = {-1, -1};    /* [0] read end -> child stdin, [1] parent write */
  int rep[2] = {-1, -1};    /* [0] parent read, [1] child write -> fd 3 */
  int tel[2] = {-1, -1};    /* [0] collector read, [1] child write -> fd 4 */
  int notice[2] = {-1, -1}; /* [0] child read -> fd 5, [1] parent write */
  bool active = false;
  bool ready = false;
  int ready_error = 0;
  bool summary_received = false;
  bool report_eof = false;
  bool exited = false;
  bool reaped = false;
  bool status_known = false;
  int status = 0;
  uint8_t service = 0; /* telemetry::SourceCode */
  uint32_t generation = 1;
  bool is_fusion = false;
  bool exit_handled = false;
  bool health_running_emitted = false;
  rl::Summary summary = {};
  unsigned char buffer[sizeof(rl::Summary)] = {};
  std::size_t buffer_len = 0;
};

void close_fd(int &fd) {
  if (fd >= 0) {
    (void)::close(fd);
    fd = -1;
  }
}

/*
 * Called only after all children are gone.  It keeps the supervisor's final
 * diagnostics from blocking forever if the SSH stdout/stderr reader has
 * disappeared while the pipe is still full.
 */
void make_terminal_output_nonblocking() {
  for (int fd = STDOUT_FILENO; fd <= STDERR_FILENO; ++fd) {
    const int flags = ::fcntl(fd, F_GETFL);
    if (flags >= 0) {
      (void)::fcntl(fd, F_SETFL, flags | O_NONBLOCK);
    }
  }
}

/* Final markers must never hang on a full/disconnected SSH stream. */
void write_stdout_line(const char *line) {
  make_terminal_output_nonblocking();
  const std::size_t length = std::strlen(line);
  std::size_t written = 0;
  int64_t deadline_ns = rl::monotonic_ns();
  if (deadline_ns >= 0) {
    deadline_ns += 2000000000LL;
  }

  while (written < length) {
    const ssize_t result =
        ::write(STDOUT_FILENO, line + written, length - written);
    if (result > 0) {
      written += static_cast<std::size_t>(result);
      continue;
    }
    if (result < 0 && errno == EINTR) {
      continue;
    }
    if (result < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
      const int64_t now_ns = rl::monotonic_ns();
      if (deadline_ns < 0 || now_ns < 0 || now_ns >= deadline_ns) {
        break;
      }
      struct pollfd descriptor;
      descriptor.fd = STDOUT_FILENO;
      descriptor.events = POLLOUT;
      descriptor.revents = 0;
      const int ready = ::poll(&descriptor, 1, 100);
      if (ready < 0 && errno == EINTR) {
        continue;
      }
      continue;
    }
    break;
  }
}

void sleep_ms(int milliseconds) {
  struct timespec request;
  request.tv_sec = milliseconds / 1000;
  request.tv_nsec = static_cast<long>(milliseconds % 1000) * 1000000L;
  while (::nanosleep(&request, &request) < 0 && errno == EINTR) {
  }
}

bool ensure_standard_fds() {
  for (int fd = 0; fd < 3; ++fd) {
    if (::fcntl(fd, F_GETFD) >= 0) {
      continue;
    }
    int opened = ::open("/dev/null", O_RDWR);
    if (opened < 0) {
      return false;
    }
    if (opened != fd) {
      if (::dup2(opened, fd) < 0) {
        (void)::close(opened);
        return false;
      }
      (void)::close(opened);
    }
  }
  return true;
}

bool canonical_lowercase_uuid(const std::string &value) {
  if (value.size() != 36) {
    return false;
  }
  for (std::size_t i = 0; i < value.size(); ++i) {
    const char character = value[i];
    if (i == 8 || i == 13 || i == 18 || i == 23) {
      if (character != '-') {
        return false;
      }
    } else if (!((character >= '0' && character <= '9') ||
                 (character >= 'a' && character <= 'f'))) {
      return false;
    }
  }
  return true;
}

struct Options {
  std::string preset;
  std::string run_id;
  std::string mode;
};

void print_usage() {
  std::fputs(
      "usage: rl-supervisor --preset <baseline|name-check|watchdog-check> "
      "--run-id <canonical-lowercase-uuid>\n"
      "       RL_EXPERIMENT_MODE=1 rl-supervisor --preset "
      "<fusion-crash|fusion-delay|baseline-events|cpu-load|sensor-fault> "
      "--mode <protected|unprotected> --run-id <canonical-lowercase-uuid>\n"
      "       RL_EXPERIMENT_MODE=1 rl-supervisor --preset "
      "fusion-restart-exhaust --mode protected "
      "--run-id <canonical-lowercase-uuid>\n",
      stderr);
}

bool parse_options(int argc, char **argv, Options *options) {
  bool saw_preset = false;
  bool saw_run_id = false;
  bool saw_mode = false;

  for (int index = 1; index < argc; index += 2) {
    if (index + 1 >= argc) {
      return false;
    }
    const char *flag = argv[index];
    const char *value = argv[index + 1];

    if (std::strcmp(flag, "--preset") == 0 && !saw_preset) {
      options->preset = value;
      saw_preset = true;
    } else if (std::strcmp(flag, "--run-id") == 0 && !saw_run_id) {
      options->run_id = value;
      saw_run_id = true;
    } else if (std::strcmp(flag, "--mode") == 0 && !saw_mode) {
      options->mode = value;
      saw_mode = true;
    } else {
      return false;
    }
  }

  if (!saw_preset || !saw_run_id) {
    return false;
  }
  if (!canonical_lowercase_uuid(options->run_id)) {
    return false;
  }
  if (options->preset == "fusion-crash" ||
      options->preset == "fusion-delay" ||
      options->preset == "baseline-events" ||
      options->preset == "cpu-load" ||
      options->preset == "sensor-fault") {
    return saw_mode &&
           (options->mode == "protected" || options->mode == "unprotected");
  }
  if (options->preset == "fusion-restart-exhaust") {
    return saw_mode && options->mode == "protected";
  }
  if (options->preset != "baseline" && options->preset != "name-check" &&
      options->preset != "watchdog-check") {
    return false;
  }
  return !saw_mode;
}

bool make_pipe(int fds[2]) {
  for (;;) {
    if (::pipe(fds) == 0) {
      return true;
    }
    if (errno != EINTR) {
      return false;
    }
  }
}

bool create_pipes(Child *children, int count) {
  for (int index = 0; index < count; ++index) {
    if (!make_pipe(children[index].reg)) {
      return false;
    }
    if (!make_pipe(children[index].rep)) {
      return false;
    }
  }
  return true;
}

bool write_all(int fd, const void *data, std::size_t size, int *error_out) {
  const unsigned char *cursor = static_cast<const unsigned char *>(data);
  while (size > 0) {
    const ssize_t written = ::write(fd, cursor, size);
    if (written < 0) {
      if (errno == EINTR) {
        continue;
      }
      if (error_out != nullptr) {
        *error_out = errno;
      }
      return false;
    }
    if (written == 0) {
      if (error_out != nullptr) {
        *error_out = EIO;
      }
      return false;
    }
    cursor += written;
    size -= static_cast<std::size_t>(written);
  }
  return true;
}

/*
 * Child file actions deliberately close every pipe end inherited from this
 * supervisor except the two destinations (stdin=0, report=3).  This avoids
 * relying on a platform close-on-exec default and keeps each child's ends
 * private.
 */
int spawn_child(Child &child, const std::string &run_id, const Child *all,
                int count, int telemetry_fd, int notice_read_fd,
                int extra_close_fd) {
  posix_spawn_file_actions_t actions;
  int result = ::posix_spawn_file_actions_init(&actions);
  if (result != 0) {
    return result;
  }

  result = ::posix_spawn_file_actions_adddup2(&actions, child.reg[0], 0);
  if (result == 0) {
    result = ::posix_spawn_file_actions_adddup2(&actions, child.rep[1],
                                                rl::kReportFd);
  }
  if (result == 0 && telemetry_fd >= 0) {
    result = ::posix_spawn_file_actions_adddup2(&actions, telemetry_fd,
                                                rl::kTelemetryFd);
  }
  if (result == 0 && notice_read_fd >= 0) {
    result = ::posix_spawn_file_actions_adddup2(&actions, notice_read_fd,
                                                rl::kNoticeFd);
  }

  const bool keep_telemetry = telemetry_fd >= 0;
  const bool keep_notice = notice_read_fd >= 0;
  auto keep = [&](int fd) {
    return fd == 0 || fd == rl::kReportFd ||
           (keep_telemetry && fd == rl::kTelemetryFd) ||
           (keep_notice && fd == rl::kNoticeFd);
  };
  for (int index = 0; index < count && result == 0; ++index) {
    const int fds[8] = {
        all[index].reg[0], all[index].reg[1], all[index].rep[0],
        all[index].rep[1], all[index].tel[0], all[index].tel[1],
        all[index].notice[0], all[index].notice[1]};
    for (int which = 0; which < 8 && result == 0; ++which) {
      const int fd = fds[which];
      if (fd >= 0 && !keep(fd)) {
        result = ::posix_spawn_file_actions_addclose(&actions, fd);
      }
    }
  }
  if (result == 0 && extra_close_fd >= 0 && !keep(extra_close_fd)) {
    result = ::posix_spawn_file_actions_addclose(&actions, extra_close_fd);
  }

  std::string writable_run_id = run_id;
  char *argv[3];
  argv[0] = const_cast<char *>(child.executable);
  argv[1] = &writable_run_id[0];
  argv[2] = nullptr;

  pid_t pid = -1;
  if (result == 0) {
    result = ::posix_spawn(&pid, child.executable, &actions, nullptr, argv,
                           environ);
  }
  (void)::posix_spawn_file_actions_destroy(&actions);

  if (result != 0) {
    return result;
  }
  child.pid = pid;
  child.active = true;
  return 0;
}

Failure send_registration(Child &child, const rl::Registration &registration,
                          const void *extra = nullptr,
                          std::size_t extra_size = 0) {
  int write_error = 0;
  Failure failure;
  if (!write_all(child.reg[1], &registration, sizeof registration,
                 &write_error)) {
    failure = failf(kExitVerify, "registration-write", "service=%s errno=%d",
                    child.name, write_error);
  } else if (extra != nullptr && extra_size > 0 &&
             !write_all(child.reg[1], extra, extra_size, &write_error)) {
    failure = failf(kExitVerify, "registration-params-write",
                    "service=%s errno=%d", child.name, write_error);
  }
  close_fd(child.reg[1]);
  return failure;
}

Failure send_registrations(Child *children, int count, int64_t t0_ns) {
  Failure failure;
  bool failed = false;

  for (int index = 0; index < count; ++index) {
    if (children[index].pid <= 0) {
      continue;
    }

    rl::Registration registration = {};
    registration.t0_ns = t0_ns;
    registration.upstream_pid =
        (index == 0) ? 0 : static_cast<int32_t>(children[index - 1].pid);
    registration.downstream_pid =
        (index == count - 1)
            ? 0
            : static_cast<int32_t>(children[index + 1].pid);
    registration.supervisor_chid = 0;
    registration.mode = rl::kModeBaseline;
    registration.generation = 1;

    const Failure one = send_registration(children[index], registration);
    if (!one.ok && !failed) {
      failure = one;
      failed = true;
    }
  }

  return failure;
}

bool reap_nonblocking(Child &child) {
  if (child.pid <= 0 || child.reaped || child.exited) {
    return true;
  }

  int status = 0;
  const pid_t result = ::waitpid(child.pid, &status, WNOHANG);
  if (result == child.pid) {
    child.exited = true;
    child.reaped = true;
    child.status = status;
    child.status_known = true;
    return true;
  }
  if (result < 0 && errno == ECHILD) {
    child.exited = true;
    child.reaped = true;
    return true;
  }
  return false;
}

void format_status(const Child &child, char *buffer, std::size_t size) {
  if (!child.status_known) {
    std::snprintf(buffer, size, "unknown");
    return;
  }
  if (WIFEXITED(child.status)) {
    std::snprintf(buffer, size, "exit:%d", WEXITSTATUS(child.status));
  } else if (WIFSIGNALED(child.status)) {
    std::snprintf(buffer, size, "signal:%d", WTERMSIG(child.status));
  } else {
    std::snprintf(buffer, size, "status:%d", child.status);
  }
}

int count_reaped(const Child *children, int count) {
  int reaped = 0;
  for (int index = 0; index < count; ++index) {
    if (children[index].pid > 0 && children[index].reaped) {
      ++reaped;
    }
  }
  return reaped;
}

bool any_unreaped(const Child *children, int count) {
  for (int index = 0; index < count; ++index) {
    if (children[index].pid > 0 && !children[index].reaped) {
      return true;
    }
  }
  return false;
}

void reap_for(Child *children, int count, int iterations) {
  for (int iteration = 0; iteration < iterations; ++iteration) {
    for (int index = 0; index < count; ++index) {
      (void)reap_nonblocking(children[index]);
    }
    if (!any_unreaped(children, count)) {
      return;
    }
    sleep_ms(5);
  }
}

/*
 * Terminate and reap only the exact children this process spawned.  The
 * supervisor never uses waitpid(-1), never signals a PID it did not spawn,
 * and never touches another run's names.
 */
int cleanup_children(Child *children, int count) {
  for (int index = 0; index < count; ++index) {
    if (children[index].pid > 0 && !children[index].reaped &&
        !children[index].exited) {
      (void)::kill(children[index].pid, SIGTERM);
    }
  }
  reap_for(children, count, 100);

  for (int index = 0; index < count; ++index) {
    if (children[index].pid > 0 && !children[index].reaped &&
        !children[index].exited) {
      (void)::kill(children[index].pid, SIGKILL);
    }
  }
  reap_for(children, count, 600);

  for (int index = 0; index < count; ++index) {
    close_fd(children[index].reg[0]);
    close_fd(children[index].reg[1]);
    close_fd(children[index].rep[0]);
    close_fd(children[index].rep[1]);
    close_fd(children[index].tel[1]);
    close_fd(children[index].notice[0]);
    close_fd(children[index].notice[1]);
  }
  return count_reaped(children, count);
}

void print_evidence(const Child *children, int count) {
  for (int index = 0; index < count; ++index) {
    const Child &child = children[index];
    if (child.pid <= 0) {
      continue;
    }

    char status[32];
    format_status(child, status, sizeof status);
    const char *report = child.summary_received
                             ? "summary"
                             : (child.ready ? "ready" : "none");
    const rl::Summary &summary = child.summary;

    std::fprintf(
        stderr,
        "T02 supervisor service=%s pid=%d ready_error=%d report=%s "
        "summary=%d completed=%lu skipped=%lu valid=%lu degraded=%lu "
        "rpc_ok=%lu misses=%lu requested_priority=%d policy=%d "
        "priority=%d sched_error=%d exit=%s\n",
        child.name, static_cast<int>(child.pid), child.ready_error, report,
        child.summary_received ? 1 : 0,
        static_cast<unsigned long>(summary.completed),
        static_cast<unsigned long>(summary.skipped),
        static_cast<unsigned long>(summary.valid),
        static_cast<unsigned long>(summary.degraded),
        static_cast<unsigned long>(summary.rpc_ok),
        static_cast<unsigned long>(summary.misses),
        summary.requested_priority, summary.policy, summary.priority,
        summary.sched_error, status);
  }
}

void read_report(Child &child) {
  if (child.rep[0] < 0 || child.report_eof || child.summary_received) {
    return;
  }

  if (!child.ready) {
    const std::size_t need = sizeof(rl::Ready) - child.buffer_len;
    const ssize_t result = ::read(child.rep[0], child.buffer + child.buffer_len,
                                  need);
    if (result > 0) {
      child.buffer_len += static_cast<std::size_t>(result);
      if (child.buffer_len == sizeof(rl::Ready)) {
        rl::Ready ready = {};
        std::memcpy(&ready, child.buffer, sizeof ready);
        child.ready = true;
        child.ready_error = ready.error;
        child.buffer_len = 0;
      }
    } else if (result == 0) {
      child.report_eof = true;
      close_fd(child.rep[0]);
    } else if (errno != EINTR && errno != EAGAIN) {
      child.report_eof = true;
      close_fd(child.rep[0]);
    }
    return;
  }

  const std::size_t need = sizeof(rl::Summary) - child.buffer_len;
  const ssize_t result =
      ::read(child.rep[0], child.buffer + child.buffer_len, need);
  if (result > 0) {
    child.buffer_len += static_cast<std::size_t>(result);
    if (child.buffer_len == sizeof(rl::Summary)) {
      std::memcpy(&child.summary, child.buffer, sizeof child.summary);
      child.summary_received = true;
      close_fd(child.rep[0]);
    }
  } else if (result == 0) {
    child.report_eof = true;
    close_fd(child.rep[0]);
  } else if (errno != EINTR && errno != EAGAIN) {
    child.report_eof = true;
    close_fd(child.rep[0]);
  }
}

/* Drain already-available report bytes without ever blocking. */
void drain_report(Child &child) {
  for (int guard = 0; guard < 8 && child.rep[0] >= 0; ++guard) {
    struct pollfd descriptor;
    descriptor.fd = child.rep[0];
    descriptor.events = POLLIN;
    descriptor.revents = 0;
    const int ready = ::poll(&descriptor, 1, 0);
    if (ready <= 0) {
      return;
    }
    if ((descriptor.revents & (POLLIN | POLLHUP | POLLERR | POLLNVAL)) == 0) {
      return;
    }
    read_report(child);
    if (child.report_eof || child.summary_received) {
      return;
    }
  }
}

int poll_reports(Child *children, int count, bool ready_phase,
                 int timeout_ms) {
  struct pollfd descriptors[kMaxChildren];
  int mapping[kMaxChildren];
  int used = 0;

  for (int index = 0; index < count; ++index) {
    Child &child = children[index];
    if (child.rep[0] < 0 || child.report_eof) {
      continue;
    }
    if (ready_phase ? child.ready : child.summary_received) {
      continue;
    }
    descriptors[used].fd = child.rep[0];
    descriptors[used].events = POLLIN;
    descriptors[used].revents = 0;
    mapping[used] = index;
    ++used;
  }

  if (used == 0) {
    return 0;
  }

  const int result = ::poll(descriptors, static_cast<nfds_t>(used),
                            timeout_ms);
  if (result <= 0) {
    return result;
  }

  for (int slot = 0; slot < used; ++slot) {
    if (descriptors[slot].revents &
        (POLLIN | POLLHUP | POLLERR | POLLNVAL)) {
      read_report(children[mapping[slot]]);
    }
  }
  return result;
}

int poll_slice_ms(int64_t now_ns, int64_t deadline_ns) {
  const int64_t remaining = deadline_ns - now_ns;
  if (remaining <= 0) {
    return 0;
  }
  int64_t milliseconds = (remaining + 999999) / 1000000;
  if (milliseconds > kWaitSliceNs / 1000000) {
    milliseconds = kWaitSliceNs / 1000000;
  }
  if (milliseconds < 1) {
    milliseconds = 1;
  }
  return static_cast<int>(milliseconds);
}

Failure failure_from_ready_error(int ready_error, const char *service) {
  int value = ready_error < 0 ? -ready_error : ready_error;
  if (value == EPERM || value == EACCES || ready_error == 3) {
    return failf(kExitPermission, "name-permission", "service=%s errno=%d",
                 service, value);
  }
  if (value == EEXIST) {
    return failf(kExitVerify, "name-exists", "service=%s errno=%d", service,
                 value);
  }
  return failf(kExitVerify, "ready-error", "service=%s errno=%d", service,
               value);
}

Failure wait_for_ready(Child *children, int count, int64_t t0_ns,
                       int64_t hard_deadline_ns) {
  for (;;) {
    if (g_stop) {
      return failf(kExitVerify, "interrupted", "signal received");
    }

    bool all_ready = true;
    for (int index = 0; index < count; ++index) {
      Child &child = children[index];

      if (!child.ready) {
        all_ready = false;
        (void)reap_nonblocking(child);
        if (child.exited) {
          drain_report(child);
          return failf(kExitVerify, "ready-child-exit", "service=%s",
                       child.name);
        }
        if (child.report_eof) {
          return failf(kExitVerify, "ready-report-closed", "service=%s",
                       child.name);
        }
      } else if (child.ready_error != 0) {
        return failure_from_ready_error(child.ready_error, child.name);
      }
    }

    if (all_ready) {
      return Failure{};
    }

    const int64_t now_ns = rl::monotonic_ns();
    if (now_ns < 0) {
      return failf(kExitVerify, "clock-failure", "monotonic_ns=%lld",
                   static_cast<long long>(now_ns));
    }
    if (now_ns >= hard_deadline_ns) {
      return failf(kExitVerify, "watchdog", "before-ready");
    }
    if (now_ns >= t0_ns) {
      /* Last nonblocking drain: Ready may have raced the deadline. */
      for (int index = 0; index < count; ++index) {
        if (!children[index].ready && children[index].rep[0] >= 0) {
          drain_report(children[index]);
        }
      }
      bool now_ready = true;
      for (int index = 0; index < count; ++index) {
        if (!children[index].ready) {
          now_ready = false;
        } else if (children[index].ready_error != 0) {
          return failure_from_ready_error(children[index].ready_error,
                                          children[index].name);
        }
      }
      if (now_ready) {
        return Failure{};
      }
      return failf(kExitVerify, "ready-timeout", "t0_ns=%lld",
                   static_cast<long long>(t0_ns));
    }

    const int64_t until = std::min(t0_ns, hard_deadline_ns);
    (void)poll_reports(children, count, true,
                       poll_slice_ms(now_ns, until));
  }
}

Failure wait_until(int64_t deadline_ns, int64_t hard_deadline_ns) {
  for (;;) {
    if (g_stop) {
      return failf(kExitVerify, "interrupted", "signal received");
    }

    const int64_t now_ns = rl::monotonic_ns();
    if (now_ns < 0) {
      return failf(kExitVerify, "clock-failure", "monotonic_ns=%lld",
                   static_cast<long long>(now_ns));
    }
    if (now_ns >= hard_deadline_ns) {
      return failf(kExitVerify, "watchdog", "before-t0");
    }
    if (now_ns >= deadline_ns) {
      return Failure{};
    }

    const int64_t slice =
        std::min(deadline_ns, now_ns + kWaitSliceNs);
    const int sleep_error = rl::sleep_until(slice);
    if (sleep_error != 0) {
      const int64_t after_ns = rl::monotonic_ns();
      if (after_ns >= deadline_ns) {
        return Failure{};
      }
      return failf(kExitVerify, "sleep-failed", "errno=%d",
                   sleep_error);
    }
  }
}

Failure wait_for_summaries(Child *children, int count, int64_t t0_ns,
                           int64_t hard_deadline_ns) {
  const int64_t summary_deadline_ns =
      t0_ns + rl::kDurationNs + kSummaryGraceNs;

  for (;;) {
    if (g_stop) {
      return failf(kExitVerify, "interrupted", "signal received");
    }

    bool all_summaries = true;
    for (int index = 0; index < count; ++index) {
      Child &child = children[index];
      if (!child.summary_received) {
        all_summaries = false;
      }

      (void)reap_nonblocking(child);
      if (child.exited) {
        drain_report(child);
        if (!child.summary_received) {
          if (child.status_known && WIFEXITED(child.status) &&
              WEXITSTATUS(child.status) == kExitPermission) {
            return failf(kExitPermission, "permission-exit",
                         "service=%s", child.name);
          }
          return failf(kExitVerify, "child-exit", "service=%s",
                       child.name);
        }
      } else if (child.report_eof && !child.summary_received) {
        return failf(kExitVerify, "summary-report-closed", "service=%s",
                     child.name);
      } else if (child.ready && child.ready_error != 0) {
        return failure_from_ready_error(child.ready_error, child.name);
      }
    }

    if (all_summaries) {
      break;
    }

    const int64_t now_ns = rl::monotonic_ns();
    if (now_ns < 0) {
      return failf(kExitVerify, "clock-failure", "monotonic_ns=%lld",
                   static_cast<long long>(now_ns));
    }
    if (now_ns >= hard_deadline_ns) {
      return failf(kExitVerify, "watchdog", "waiting-summary");
    }
    if (now_ns >= summary_deadline_ns) {
      /* Last nonblocking drain: a Summary may have raced the deadline. */
      for (int index = 0; index < count; ++index) {
        if (!children[index].summary_received &&
            children[index].rep[0] >= 0) {
          drain_report(children[index]);
        }
      }
      bool now_all = true;
      for (int index = 0; index < count; ++index) {
        if (!children[index].summary_received) {
          now_all = false;
        }
      }
      if (now_all) {
        break;
      }
      return failf(kExitVerify, "summary-timeout", "t0_ns=%lld",
                   static_cast<long long>(t0_ns));
    }

    (void)poll_reports(children, count, false,
                       poll_slice_ms(now_ns, summary_deadline_ns));
  }

  for (;;) {
    if (g_stop) {
      return failf(kExitVerify, "interrupted", "signal received");
    }

    bool all_exited = true;
    for (int index = 0; index < count; ++index) {
      (void)reap_nonblocking(children[index]);
      if (!children[index].exited) {
        all_exited = false;
      }
    }
    if (all_exited) {
      break;
    }

    const int64_t now_ns = rl::monotonic_ns();
    if (now_ns < 0) {
      return failf(kExitVerify, "clock-failure", "monotonic_ns=%lld",
                   static_cast<long long>(now_ns));
    }
    if (now_ns >= hard_deadline_ns) {
      return failf(kExitVerify, "watchdog", "waiting-exit");
    }
    if (now_ns >= summary_deadline_ns) {
      return failf(kExitVerify, "child-exit-timeout", "t0_ns=%lld",
                   static_cast<long long>(t0_ns));
    }

    const int sleep_error =
        rl::sleep_until(std::min(summary_deadline_ns,
                                 now_ns + static_cast<int64_t>(5000000)));
    if (sleep_error != 0 &&
        rl::monotonic_ns() < summary_deadline_ns) {
      return failf(kExitVerify, "sleep-failed", "errno=%d", sleep_error);
    }
  }

  for (int index = 0; index < count; ++index) {
    const Child &child = children[index];
    if (!child.status_known) {
      return failf(kExitVerify, "child-status-unknown", "service=%s",
                   child.name);
    }
  }

  return Failure{};
}

int64_t clock_resolution_ns() {
  struct timespec resolution;
  std::memset(&resolution, 0, sizeof resolution);
  if (::clock_getres(CLOCK_MONOTONIC, &resolution) != 0) {
    return -1;
  }
  return static_cast<int64_t>(resolution.tv_sec) * 1000000000LL +
         static_cast<int64_t>(resolution.tv_nsec);
}

constexpr int kRequestedFifoPriority = 10;

int fifo_priority() {
  int priority = kRequestedFifoPriority;
  const int minimum = ::sched_get_priority_min(SCHED_FIFO);
  const int maximum = ::sched_get_priority_max(SCHED_FIFO);
  if (minimum >= 0 && priority < minimum) {
    priority = minimum;
  }
  if (maximum >= 0 && priority > maximum) {
    priority = maximum;
  }
  return priority;
}

Failure validate_summaries(const Child *children, int count,
                           int requested_priority, uint32_t *normal_out) {
  for (int index = 0; index < count; ++index) {
    const Child &child = children[index];
    if (!child.summary_received) {
      return failf(kExitVerify, "missing-summary", "service=%s", child.name);
    }

    const rl::Summary &summary = child.summary;
    if (summary.sched_error != 0) {
      const int value =
          summary.sched_error < 0 ? -summary.sched_error : summary.sched_error;
      if (value == EPERM || value == EACCES) {
        return failf(kExitPermission, "sched-permission",
                     "service=%s errno=%d", child.name, value);
      }
      return failf(kExitVerify, "sched-error", "service=%s errno=%d",
                   child.name, value);
    }
    if (summary.policy != SCHED_FIFO) {
      return failf(kExitVerify, "sched-policy", "service=%s policy=%d",
                   child.name, summary.policy);
    }
    if (summary.requested_priority != kRequestedFifoPriority) {
      return failf(kExitVerify, "sched-request", "service=%s want=%d got=%d",
                   child.name, kRequestedFifoPriority,
                   summary.requested_priority);
    }
    if (summary.priority != requested_priority) {
      return failf(kExitVerify, "sched-effective",
                   "service=%s want=%d got=%d", child.name,
                   requested_priority, summary.priority);
    }
  }

  /* All three must report a clean status; permission failures were mapped
   * from Summary.sched_error above so they surface as exit 3. */
  for (int index = 0; index < count; ++index) {
    const Child &child = children[index];
    if (!child.status_known) {
      return failf(kExitVerify, "child-status-unknown", "service=%s",
                   child.name);
    }
    if (!WIFEXITED(child.status) || WEXITSTATUS(child.status) != 0) {
      char status[32];
      format_status(child, status, sizeof status);
      return failf(kExitVerify, "child-status", "service=%s %s", child.name,
                   status);
    }
  }

  for (int index = 0; index < count; ++index) {
    const rl::Summary &summary = children[index].summary;
    const uint64_t total = static_cast<uint64_t>(summary.completed) +
                           static_cast<uint64_t>(summary.skipped);
    if (total != kExpectedCycles[index]) {
      return failf(kExitVerify, "cycle-count",
                   "service=%s completed=%lu skipped=%lu expected=%lu",
                   children[index].name,
                   static_cast<unsigned long>(summary.completed),
                   static_cast<unsigned long>(summary.skipped),
                   static_cast<unsigned long>(kExpectedCycles[index]));
    }
  }

  const rl::Summary &sensor = children[0].summary;
  const rl::Summary &fusion = children[1].summary;
  const rl::Summary &control = children[2].summary;

  if (sensor.valid == 0) {
    return failf(kExitVerify, "no-valid-sensor",
                 "valid=0 completed=%lu",
                 static_cast<unsigned long>(sensor.completed));
  }
  if (sensor.valid > sensor.completed) {
    return failf(kExitVerify, "sensor-valid-mismatch", "valid=%lu completed=%lu",
                 static_cast<unsigned long>(sensor.valid),
                 static_cast<unsigned long>(sensor.completed));
  }
  if (fusion.valid == 0) {
    return failf(kExitVerify, "no-valid-fusion", "valid=0 completed=%lu",
                 static_cast<unsigned long>(fusion.completed));
  }
  if (fusion.valid > fusion.completed) {
    return failf(kExitVerify, "fusion-valid-mismatch", "valid=%lu completed=%lu",
                 static_cast<unsigned long>(fusion.valid),
                 static_cast<unsigned long>(fusion.completed));
  }
  if (fusion.rpc_ok == 0) {
    return failf(kExitVerify, "no-rpc-fusion", "rpc_ok=0");
  }
  if (control.rpc_ok == 0) {
    return failf(kExitVerify, "no-rpc-control", "rpc_ok=0");
  }
  if (control.valid != control.completed) {
    return failf(kExitVerify, "control-valid-mismatch",
                 "valid=%lu completed=%lu",
                 static_cast<unsigned long>(control.valid),
                 static_cast<unsigned long>(control.completed));
  }
  if (control.degraded > control.valid) {
    return failf(kExitVerify, "control-degraded-mismatch",
                 "degraded=%lu valid=%lu",
                 static_cast<unsigned long>(control.degraded),
                 static_cast<unsigned long>(control.valid));
  }

  const uint32_t normal = control.valid - control.degraded;
  if (normal == 0) {
    return failf(kExitVerify, "no-normal-output", "degraded=%lu valid=%lu",
                 static_cast<unsigned long>(control.degraded),
                 static_cast<unsigned long>(control.valid));
  }
  *normal_out = normal;
  return Failure{};
}

void print_failure(const Failure &failure) {
  if (failure.detail[0] != '\0') {
    std::fprintf(stderr, "rl-supervisor: %s (%s)\n", failure.reason,
                 failure.detail);
  } else {
    std::fprintf(stderr, "rl-supervisor: %s\n", failure.reason);
  }
}

int run_name_check(const std::string &run_id) {
  int result = rl::name_service_check(run_id.c_str());
  if (result != kExitOk && result != kExitVerify &&
      result != kExitPermission && result != kExitUsage) {
    result = kExitVerify;
  }

  make_terminal_output_nonblocking();
  char line[128];
  std::snprintf(line, sizeof line, "T02 name-check result=%s run_id=%s\n",
                result == kExitOk ? "PASS" : "FAIL", run_id.c_str());
  write_stdout_line(line);
  return result;
}

/*
 * The baseline preset keeps its fixed default timing.  watchdog-check reuses
 * the same spawn, registration, wait and cleanup path, but delays the spawn
 * and places T0 beyond the unchanged 60 s hard deadline.  The diagnostic
 * emits one explicit marker and otherwise preserves the baseline failure.
 */
struct BaselinePlan {
  bool watchdog_check = false;
  int64_t spawn_delay_ns = 0;
  int64_t t0_offset_ns = 0;
};

int run_baseline(const std::string &run_id, const BaselinePlan &plan) {
  const int64_t start_ns = rl::monotonic_ns();
  const int64_t hard_deadline_ns =
      start_ns >= 0 ? start_ns + kWatchdogNs : kWatchdogNs;
  const int requested_priority = fifo_priority();

  Child children[kChildCount];
  for (int index = 0; index < kChildCount; ++index) {
    children[index].name = kServiceNames[index];
    children[index].executable = kServiceExecutables[index];
  }

  auto fail_run = [&](const Failure &failure) -> int {
    int64_t watchdog_elapsed_ns = -1;
    if (plan.watchdog_check &&
        std::strcmp(failure.reason, "watchdog") == 0) {
      const int64_t fired_ns = rl::monotonic_ns();
      if (fired_ns >= 0 && start_ns >= 0) {
        watchdog_elapsed_ns = fired_ns - start_ns;
      }
    }

    (void)cleanup_children(children, kChildCount);
    make_terminal_output_nonblocking();
    print_failure(failure);
    print_evidence(children, kChildCount);
    if (watchdog_elapsed_ns >= 0) {
      char marker[320];
      std::snprintf(marker, sizeof marker,
                    "RL_WATCHDOG_TIMEOUT elapsed_ns=%lld reason=%s detail=%s\n",
                    static_cast<long long>(watchdog_elapsed_ns),
                    failure.reason, failure.detail);
      write_stdout_line(marker);
    }
    const int exit_code =
        failure.code == kExitPermission ? kExitPermission : kExitVerify;
    char line[256];
    std::snprintf(line, sizeof line,
                  "T02 baseline result=FAIL run_id=%s reason=%s\n",
                  run_id.c_str(), failure.reason);
    write_stdout_line(line);
    return exit_code;
  };

  if (start_ns < 0) {
    return fail_run(failf(kExitVerify, "clock-failure",
                          "monotonic_ns=%lld",
                          static_cast<long long>(start_ns)));
  }
  if (!ensure_standard_fds()) {
    return fail_run(failf(kExitVerify, "fd-setup", "errno=%d", errno));
  }
  if (!create_pipes(children, kChildCount)) {
    return fail_run(failf(kExitVerify, "pipe-failed", "errno=%d", errno));
  }

  if (plan.watchdog_check) {
    const Failure delayed =
        wait_until(start_ns + plan.spawn_delay_ns, hard_deadline_ns);
    if (!delayed.ok) {
      return fail_run(delayed);
    }
  }

  for (int index = 0; index < kChildCount; ++index) {
    const int spawn_error =
        spawn_child(children[index], run_id, children, kChildCount, -1, -1,
                    -1);
    if (spawn_error != 0) {
      const int code = (spawn_error == EPERM || spawn_error == EACCES)
                           ? kExitPermission
                           : kExitVerify;
      return fail_run(failf(code, "spawn-failed", "service=%s errno=%d",
                            children[index].name, spawn_error));
    }
  }

  /* The child-side pipe ends are no longer needed in the supervisor. */
  for (int index = 0; index < kChildCount; ++index) {
    close_fd(children[index].reg[0]);
    close_fd(children[index].rep[1]);
  }

  const int64_t now_ns = rl::monotonic_ns();
  if (now_ns < 0) {
    return fail_run(failf(kExitVerify, "clock-failure",
                          "monotonic_ns=%lld",
                          static_cast<long long>(now_ns)));
  }
  const int64_t t0_ns = plan.watchdog_check
                            ? start_ns + plan.t0_offset_ns
                            : now_ns + kStartupMarginNs;
  const int64_t deadline_ns = t0_ns + rl::kDurationNs;

  char diagnostic[64] = {};
  if (plan.watchdog_check) {
    std::snprintf(diagnostic, sizeof diagnostic,
                  " watchdog_check=1 spawn_delay_ns=%lld",
                  static_cast<long long>(plan.spawn_delay_ns));
  }
  const int64_t shown_startup_margin_ns =
      plan.watchdog_check ? t0_ns - start_ns : kStartupMarginNs;

  std::fprintf(
      stderr,
      "T02 launch run_id=%s generation=1 clock_resolution_ns=%lld t0_ns=%lld "
      "deadline_ns=%lld summary_deadline_ns=%lld watchdog_deadline_ns=%lld "
      "startup_margin_ns=%lld summary_grace_ns=%lld requested_priority=%d%s\n",
      run_id.c_str(), static_cast<long long>(clock_resolution_ns()),
      static_cast<long long>(t0_ns), static_cast<long long>(deadline_ns),
      static_cast<long long>(deadline_ns + kSummaryGraceNs),
      static_cast<long long>(hard_deadline_ns),
      static_cast<long long>(shown_startup_margin_ns),
      static_cast<long long>(kSummaryGraceNs), requested_priority,
      diagnostic);

  const Failure registration = send_registrations(children, kChildCount, t0_ns);
  if (!registration.ok) {
    return fail_run(registration);
  }

  const Failure ready =
      wait_for_ready(children, kChildCount, t0_ns, hard_deadline_ns);
  if (!ready.ok) {
    return fail_run(ready);
  }

  const Failure start = wait_until(t0_ns, hard_deadline_ns);
  if (!start.ok) {
    return fail_run(start);
  }

  const Failure summaries = wait_for_summaries(
      children, kChildCount, t0_ns, hard_deadline_ns);
  if (!summaries.ok) {
    return fail_run(summaries);
  }

  uint32_t normal = 0;
  const Failure validation = validate_summaries(
      children, kChildCount, requested_priority, &normal);
  if (!validation.ok) {
    return fail_run(validation);
  }

  const int reaped = cleanup_children(children, kChildCount);
  make_terminal_output_nonblocking();
  print_evidence(children, kChildCount);

  if (reaped != kChildCount) {
    char line[192];
    std::snprintf(
        line, sizeof line,
        "T02 baseline result=FAIL run_id=%s reason=reap-incomplete "
        "reaped=%d\n",
        run_id.c_str(), reaped);
    write_stdout_line(line);
    return kExitVerify;
  }

  const rl::Summary &control = children[2].summary;
  /* Summary.misses already counts late finishes plus explicit skips (§5.1). */
  char line[256];
  std::snprintf(
      line, sizeof line,
      "T02 baseline result=PASS run_id=%s completed=%lu skipped=%lu "
      "rpc_ok=%lu normal=%lu degraded=%lu misses=%lu reaped=3\n",
      run_id.c_str(), static_cast<unsigned long>(control.completed),
      static_cast<unsigned long>(control.skipped),
      static_cast<unsigned long>(control.rpc_ok),
      static_cast<unsigned long>(normal),
      static_cast<unsigned long>(control.degraded),
      static_cast<unsigned long>(control.misses));
  write_stdout_line(line);
  return kExitOk;
}

/* ---------------------------------------------------------------------- */
/* fusion-crash preset                                                      */
/* ---------------------------------------------------------------------- */

struct HealthContext {
  int chid = -1;
  std::atomic<bool> stop{false};
  std::atomic<bool> active{false};
  std::atomic<uint32_t> generation{0};
  std::atomic<int64_t> last_pulse_us{0};
  std::atomic<int64_t> failure_generation{0};
  pthread_t thread{};
};

void *health_thread(void *argument) {
  auto *context = static_cast<HealthContext *>(argument);
  while (!context->stop.load(std::memory_order_acquire)) {
    uint64_t timeout = static_cast<uint64_t>(kHeartbeatPeriodNs);
    if (TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_RECEIVE, nullptr, &timeout,
                     nullptr) == -1) {
      struct timespec pause;
      pause.tv_sec = 0;
      pause.tv_nsec = 10000000L;
      (void)::nanosleep(&pause, nullptr);
      continue;
    }
    struct _pulse pulse;
    std::memset(&pulse, 0, sizeof pulse);
    struct _msg_info info;
    std::memset(&info, 0, sizeof info);
    errno = 0;
    const rcvid_t rcvid =
        MsgReceive(context->chid, &pulse, sizeof pulse, &info);
    const int receive_error = errno;
    const int64_t now_us = rl::monotonic_ns() / 1000;
    if (rcvid == 0) {
      if (pulse.code == rl::kFusionHeartbeatPulse &&
          context->active.load(std::memory_order_acquire) &&
          static_cast<uint32_t>(pulse.value.sival_int) ==
              context->generation.load(std::memory_order_acquire)) {
        context->last_pulse_us.store(now_us, std::memory_order_release);
      }
    } else if (rcvid > 0) {
      (void)MsgError(rcvid, ENOSYS);
    } else if (receive_error != ETIMEDOUT && receive_error != EINTR) {
      struct timespec pause;
      pause.tv_sec = 0;
      pause.tv_nsec = 10000000L;
      (void)::nanosleep(&pause, nullptr);
    }
    if (context->active.load(std::memory_order_acquire)) {
      const uint32_t generation =
          context->generation.load(std::memory_order_acquire);
      const int64_t last =
          context->last_pulse_us.load(std::memory_order_acquire);
      if (last > 0 && now_us - last > kHeartbeatMissNs / 1000) {
        int64_t expected = 0;
        (void)context->failure_generation.compare_exchange_strong(
            expected, static_cast<int64_t>(generation),
            std::memory_order_acq_rel);
      }
    }
  }
  return nullptr;
}

struct FaultContext {
  std::atomic<bool> stop{false};
  std::atomic<bool> applied{false};
  std::atomic<int64_t> actual_us{0};
  std::atomic<int32_t> pid{0};
  std::atomic<uint32_t> generation{0};
  std::atomic<int32_t> target_pid{0};
  std::atomic<uint32_t> target_generation{0};
  int64_t fault_at_ns = 0;
  pthread_t thread{};
};

void *fault_thread(void *argument) {
  auto *context = static_cast<FaultContext *>(argument);
  for (;;) {
    if (context->stop.load(std::memory_order_acquire)) {
      return nullptr;
    }
    const int64_t now = rl::monotonic_ns();
    if (now < 0) {
      return nullptr;
    }
    if (now >= context->fault_at_ns) {
      break;
    }
    int64_t next = now + 10000000LL;
    if (next > context->fault_at_ns) {
      next = context->fault_at_ns;
    }
    (void)rl::sleep_until(next);
  }
  const char *experiment = std::getenv("RL_EXPERIMENT_MODE");
  if (experiment == nullptr || std::strcmp(experiment, "1") != 0) {
    return nullptr;
  }
  const pid_t pid = static_cast<pid_t>(context->target_pid.load());
  const uint32_t generation = context->target_generation.load();
  if (pid <= 0 || generation != 1) {
    return nullptr;
  }
  const int64_t actual_us = rl::monotonic_ns() / 1000;
  if (::kill(pid, SIGKILL) == 0) {
    context->actual_us.store(actual_us, std::memory_order_release);
    context->pid.store(static_cast<int32_t>(pid), std::memory_order_release);
    context->generation.store(generation, std::memory_order_release);
    context->applied.store(true, std::memory_order_release);
  }
  return nullptr;
}

void make_boot_uuid(char out[37]) {
  struct timespec realtime;
  std::memset(&realtime, 0, sizeof realtime);
  (void)::clock_gettime(CLOCK_REALTIME, &realtime);
  const int64_t real_ns =
      static_cast<int64_t>(realtime.tv_sec) * 1000000000LL +
      static_cast<int64_t>(realtime.tv_nsec);
  const int64_t mono_ns = rl::monotonic_ns();
  const uint64_t boot_ns =
      real_ns > mono_ns ? static_cast<uint64_t>(real_ns - mono_ns) : 0u;
  const uint64_t mix = boot_ns ^ (static_cast<uint64_t>(mono_ns) * 2654435761u);
  const uint32_t first = static_cast<uint32_t>(mix >> 32);
  const uint32_t second = static_cast<uint32_t>(mix & 0xffffu);
  const uint32_t third = 0x4000u | static_cast<uint32_t>((mix >> 16) & 0x0fffu);
  const uint32_t fourth = 0x8000u | static_cast<uint32_t>((mix >> 4) & 0x3fffu);
  const uint64_t fifth =
      (boot_ns ^ (static_cast<uint64_t>(mono_ns) << 7) ^
       0x9e3779b97f4a7c15ULL) &
      0xffffffffffffULL;
  std::snprintf(out, 37, "%08x-%04x-%04x-%04x-%012llx", first, second, third,
                fourth, static_cast<unsigned long long>(fifth));
}

int make_events_file(const std::string &run_id, std::string *path,
                     int *error_out) {
  if (::mkdir("runs", 0755) != 0 && errno != EEXIST) {
    *error_out = errno != 0 ? errno : EIO;
    return -1;
  }
  char directory[64];
  const int directory_length =
      std::snprintf(directory, sizeof directory, "runs/%s", run_id.c_str());
  if (directory_length <= 0 ||
      static_cast<std::size_t>(directory_length) >= sizeof directory) {
    *error_out = ENAMETOOLONG;
    return -1;
  }
  if (::mkdir(directory, 0755) != 0) {
    *error_out = errno != 0 ? errno : EEXIST;
    return -1;
  }
  char file[96];
  const int file_length =
      std::snprintf(file, sizeof file, "%s/events.ndjson", directory);
  if (file_length <= 0 ||
      static_cast<std::size_t>(file_length) >= sizeof file) {
    *error_out = ENAMETOOLONG;
    return -1;
  }
  const int fd = ::open(file, O_WRONLY | O_CREAT | O_EXCL, 0644);
  if (fd < 0) {
    *error_out = errno != 0 ? errno : EIO;
    return -1;
  }
  path->assign(file);
  return fd;
}

bool sha256_file(const char *path, char hex[65]) {
  std::memset(hex, '0', 64);
  hex[64] = '\0';
  const int fd = ::open(path, O_RDONLY);
  if (fd < 0) {
    return false;
  }
  EVP_MD_CTX *context = EVP_MD_CTX_new();
  if (context == nullptr) {
    (void)::close(fd);
    return false;
  }
  bool ok = EVP_DigestInit_ex(context, EVP_sha256(), nullptr) == 1;
  unsigned char buffer[65536];
  while (ok) {
    const ssize_t got = ::read(fd, buffer, sizeof buffer);
    if (got > 0) {
      ok = EVP_DigestUpdate(context, buffer,
                            static_cast<std::size_t>(got)) == 1;
      continue;
    }
    if (got < 0 && errno == EINTR) {
      continue;
    }
    if (got != 0) {
      ok = false;
    }
    break;
  }
  unsigned char digest[EVP_MAX_MD_SIZE];
  unsigned int length = 0;
  if (ok) {
    ok = EVP_DigestFinal_ex(context, digest, &length) == 1 && length == 32;
  }
  EVP_MD_CTX_free(context);
  (void)::close(fd);
  if (!ok) {
    return false;
  }
  static const char *kHex = "0123456789abcdef";
  for (unsigned int index = 0; index < length; ++index) {
    hex[index * 2] = kHex[digest[index] >> 4];
    hex[index * 2 + 1] = kHex[digest[index] & 0x0f];
  }
  return true;
}

void print_run_line(const char *result, const std::string &run_id,
                    const char *mode, uint64_t events, uint64_t bytes,
                    const char *sha) {
  char line[320];
  std::snprintf(
      line, sizeof line,
      "T04 run result=%s run_id=%s mode=%s events=%llu bytes=%llu "
      "events_sha256=%s\n",
      result, run_id.c_str(), mode,
      static_cast<unsigned long long>(events),
      static_cast<unsigned long long>(bytes), sha);
  write_stdout_line(line);
}

int run_fusion_experiment(const std::string &run_id,
                          const std::string &mode_name,
                          const ExperimentProfile &profile,
                          const ExtendedPlan *plan = nullptr) {
  using namespace rl::telemetry;
  const bool protected_mode = mode_name == "protected";
  const int32_t mode =
      protected_mode ? rl::kModeProtected : rl::kModeUnprotected;
  const char *config_hash =
      protected_mode ? profile.hash_protected : profile.hash_unprotected;

  const char *experiment = std::getenv("RL_EXPERIMENT_MODE");
  if (experiment == nullptr || std::strcmp(experiment, "1") != 0) {
    std::fprintf(
        stderr,
        "rl-supervisor: %s requires RL_EXPERIMENT_MODE=1; refusing\n",
        profile.label);
    return kExitUsage;
  }
  if (config_hash == nullptr) {
    std::fprintf(stderr, "rl-supervisor: %s has no %s hash; refusing\n",
                 profile.label, mode_name.c_str());
    return kExitUsage;
  }

  const int64_t start_ns = rl::monotonic_ns();
  if (start_ns < 0) {
    std::fprintf(stderr, "rl-supervisor: clock-failure\n");
    return kExitVerify;
  }
  const int64_t t0_ns = start_ns + kStartupMarginNs;
  const int64_t t0_us = t0_ns / 1000;
  const int64_t deadline_ns = t0_ns + rl::kDurationNs;
  const int64_t summary_deadline_ns = deadline_ns + kSummaryGraceNs;
  const int64_t hard_deadline_ns = start_ns + kWatchdogNs;
  /* Every event timestamp must be at or after RUN_START.start_us.  Events
   * that necessarily happen before the shared T0 (readiness, process
   * starts, the scheduled fault request) carry the T0 floor. */
  auto event_mono_us = [t0_us]() {
    const int64_t now_us = rl::monotonic_ns() / 1000;
    return now_us > t0_us ? now_us : t0_us;
  };

  char boot_id[37];
  make_boot_uuid(boot_id);

  int file_error = 0;
  std::string events_path;
  int events_fd = make_events_file(run_id, &events_path, &file_error);
  if (events_fd < 0) {
    char zeros[65];
    std::memset(zeros, '0', 64);
    zeros[64] = '\0';
    print_run_line(file_error == EACCES || file_error == EPERM ? "ERROR"
                                                               : "ABORTED",
                   run_id, protected_mode ? "protected" : "unprotected", 0, 0,
                   zeros);
    return (file_error == EACCES || file_error == EPERM) ? kExitPermission
                                                         : kExitVerify;
  }

  /* The collector owns an 8192-record SPSC ring plus per-stream framing
   * buffers; as an automatic local that overflows the QNX initial-thread
   * stack at entry (SIGSEGV before the first event).  It is a one-shot
   * process-wide object, so keep it in BSS. */
  static Collector collector;
  if (!collector.start(events_fd, run_id.c_str(), boot_id)) {
    (void)::close(events_fd);
    std::memset(boot_id, 0, sizeof boot_id);
    char zeros[65];
    std::memset(zeros, '0', 64);
    zeros[64] = '\0';
    print_run_line("ERROR", run_id,
                   protected_mode ? "protected" : "unprotected", 0, 0, zeros);
    return kExitVerify;
  }

  Child children[kMaxChildren];
  int child_count = 0;
  bool health_started = false;
  bool fault_started = false;
  HealthContext health;
  FaultContext fault;
  bool setup_ok = true;
  std::string failure_reason = "none";

  auto push = [&](const Record &record) {
    if (!collector.push_supervisor(record)) {
      setup_ok = false;
    }
  };
  auto push_process = [&](const Child &child, bool exited, int32_t exit_status) {
    Record record = make_record(
        exited ? EventCode::ProcessExited : EventCode::ProcessStarted,
        SourceCode::Supervisor, 1,
        exited ? SeverityCode::Warn : SeverityCode::Info,
        event_mono_us());
    record.payload.process.service =
        service_code_for_source(child.service);
    record.payload.process.generation = child.generation;
    record.payload.process.pid = static_cast<int32_t>(child.pid);
    record.payload.process.exit_status = exit_status;
    push(record);
  };
  auto push_health = [&](uint32_t generation, ServiceStateCode state,
                         ReasonCode reason) {
    Record record = make_record(EventCode::HealthChanged,
                                SourceCode::Supervisor, 1,
                                SeverityCode::Warn, event_mono_us());
    record.payload.health.service =
        static_cast<uint8_t>(ServiceCode::Fusion);
    record.payload.health.generation = generation;
    record.payload.health.state = static_cast<uint8_t>(state);
    record.payload.health.reason = static_cast<uint16_t>(reason);
    push(record);
  };

  auto finalize = [&](bool ok, int exit_code, const char *reason) -> int {
    if (fault_started) {
      fault.stop.store(true, std::memory_order_release);
      (void)pthread_join(fault.thread, nullptr);
      fault_started = false;
    }
    if (health_started) {
      health.stop.store(true, std::memory_order_release);
      (void)pthread_join(health.thread, nullptr);
      health_started = false;
    }

    const int reaped = cleanup_children(children, kMaxChildren);
    if (health.chid >= 0) {
      (void)ChannelDestroy(health.chid);
      health.chid = -1;
    }
    int remaining = 0;
    for (int index = 0; index < child_count; ++index) {
      if (children[index].active && children[index].pid > 0 &&
          !children[index].reaped) {
        ++remaining;
      }
    }
    const int64_t wait_deadline = rl::monotonic_ns() + 2000000000LL;
    while (collector.closed_streams() < collector.added_streams() &&
           rl::monotonic_ns() < wait_deadline) {
      struct timespec pause;
      pause.tv_sec = 0;
      pause.tv_nsec = 5000000L;
      (void)::nanosleep(&pause, nullptr);
    }

    Record cleanup = make_record(EventCode::CleanupResult,
                                 SourceCode::Supervisor, 1,
                                 SeverityCode::Info, rl::monotonic_ns() / 1000);
    cleanup.payload.cleanup.remaining = static_cast<uint32_t>(remaining);
    cleanup.payload.cleanup.active = 0;
    cleanup.payload.cleanup.status =
        (remaining == 0 && reaped == child_count) ? 1 : 2;
    push(cleanup);

    Record supervisor_summary =
        make_record(EventCode::SourceSummary, SourceCode::Supervisor, 1,
                    SeverityCode::Info, 0);
    push(supervisor_summary);
    (void)collector.wait_idle(2000);
    const uint32_t supervisor_last_seq = collector.supervisor_seq();

    SourceSummaryValue values[kMaxCollectorStreams];
    const int value_count =
        collector.snapshot(values, static_cast<int>(kMaxCollectorStreams));

    Record run_end = make_record(EventCode::RunEnd, SourceCode::Supervisor, 1,
                                 SeverityCode::Info, rl::monotonic_ns() / 1000);
    RunEndFields &fields = run_end.payload.run_end;
    fields.status = static_cast<uint8_t>(ok ? RunStatusCode::Completed
                                            : RunStatusCode::Aborted);
    fields.end_us = rl::monotonic_ns() / 1000;
    fields.cleanup_ok =
        (remaining == 0 && reaped == child_count &&
         !collector.failed())
            ? 1
            : 0;
    fields.expected_cycles = kCrashExpectedCycles;
    fields.count = 0;
    fields.items[fields.count].source =
        static_cast<uint8_t>(SourceCode::Supervisor);
    fields.items[fields.count].generation = 1;
    fields.items[fields.count].first_seq = 1;
    fields.items[fields.count].last_seq = supervisor_last_seq;
    fields.items[fields.count].produced =
        static_cast<int64_t>(supervisor_last_seq) - 1;
    fields.items[fields.count].dropped = 0;
    ++fields.count;
    for (int index = 0; index < value_count &&
                        fields.count < 5;
         ++index) {
      if (values[index].source ==
          static_cast<uint8_t>(SourceCode::Supervisor)) {
        continue;
      }
      SummaryItem &item = fields.items[fields.count];
      item.source = values[index].source;
      item.generation = values[index].generation;
      item.first_seq = values[index].first_seq;
      item.last_seq = values[index].last_seq;
      item.produced = values[index].produced;
      item.dropped = values[index].dropped;
      ++fields.count;
    }
    push(run_end);
    (void)collector.wait_idle(2000);
    const bool collector_ok = collector.stop_and_join();

    char sha[65];
    (void)sha256_file(events_path.c_str(), sha);
    make_terminal_output_nonblocking();
    print_evidence(children, child_count);
    if (!collector_ok) {
      std::fprintf(stderr, "rl-supervisor: collector failed\n");
    }
    if (reason != nullptr && reason[0] != '\0' && !ok) {
      std::fprintf(stderr, "rl-supervisor: run-failure reason=%s\n", reason);
    }
    const bool success = ok && collector_ok;
    print_run_line(success ? "COMPLETED" : "ABORTED", run_id,
                   protected_mode ? "protected" : "unprotected",
                   collector.lines(), collector.bytes(), sha);
    if (success) {
      return kExitOk;
    }
    return exit_code == kExitOk ? kExitVerify : exit_code;
  };

  /* RUN_START first. */
  Record run_start = make_record(EventCode::RunStart, SourceCode::Supervisor,
                                 1, SeverityCode::Info, t0_us);
  run_start.payload.run_start.start_us = t0_ns / 1000;
  run_start.payload.run_start.duration_us = rl::kDurationNs / 1000;
  run_start.payload.run_start.mode = static_cast<uint8_t>(mode);
  if (plan != nullptr && plan->kind == ExtendedPlanKind::CpuLoad) {
    run_start.payload.run_start.reserved[0] =
        static_cast<uint8_t>(kRunStartCpuLoad);
  }
  std::memcpy(run_start.payload.run_start.config_hash, config_hash, 64);
  push(run_start);
  (void)collector.wait_idle(2000);

  health.chid = ChannelCreate(0);
  if (health.chid < 0) {
    return finalize(false, kExitVerify, "health-channel");
  }
  if (pthread_create(&health.thread, nullptr, &health_thread, &health) != 0) {
    return finalize(false, kExitVerify, "health-thread");
  }
  health_started = true;

  const char *names[3] = {"sensor", "fusion", "control"};
  const char *executables[3] = {"./rl-sensor", "./rl-fusion", "./rl-control"};
  const uint8_t services[3] = {
      static_cast<uint8_t>(SourceCode::Sensor),
      static_cast<uint8_t>(SourceCode::Fusion),
      static_cast<uint8_t>(SourceCode::Control)};
  for (int index = 0; index < 3; ++index) {
    Child &child = children[index];
    child.name = names[index];
    child.executable = executables[index];
    child.service = services[index];
    child.generation = 1;
    child.is_fusion = index == 1;
    if (!make_pipe(child.reg) || !make_pipe(child.rep) ||
        !make_pipe(child.tel)) {
      return finalize(false, kExitVerify, "pipe-failed");
    }
    if ((index == 0 || index == 2) && !make_pipe(child.notice)) {
      return finalize(false, kExitVerify, "pipe-failed");
    }
    const int notice_read =
        (index == 0 || index == 2) ? child.notice[0] : -1;
    const int spawn_error =
        spawn_child(child, run_id, children, 3, child.tel[1], notice_read,
                    events_fd);
    if (spawn_error != 0) {
      const int code = (spawn_error == EPERM || spawn_error == EACCES)
                           ? kExitPermission
                           : kExitVerify;
      failure_reason = "spawn-failed";
      return finalize(false, code, "spawn-failed");
    }
    close_fd(child.reg[0]);
    close_fd(child.rep[1]);
    close_fd(child.tel[1]);
    close_fd(child.notice[0]);
    collector.add_child(child.tel[0], child.service, child.generation);
    /* Ownership of the read end moved into the collector; drop our copy so a
     * later spawn's close list can never name an fd the collector already
     * closed (QNX posix_spawn fails the whole spawn with EBADF on that). */
    child.tel[0] = -1;
    ++child_count;
  }

  /* P1-01: the registered CPU-load worker is one additional owned child.
   * It has no IPC endpoint or peer; the supervisor passes its frozen duty
   * program after the Registration record. */
  int cpu_load_index = -1;
  rl::CpuLoadParams cpu_load_params = {};
  if (plan != nullptr && plan->kind == ExtendedPlanKind::CpuLoad &&
      child_count < kMaxChildren) {
    Child &child = children[child_count];
    child.name = "cpuload";
    child.executable = "./rl-cpuload";
    child.service = static_cast<uint8_t>(SourceCode::Cpuload);
    child.generation = 1;
    child.is_fusion = false;
    if (!make_pipe(child.reg) || !make_pipe(child.rep) ||
        !make_pipe(child.tel)) {
      return finalize(false, kExitVerify, "pipe-failed");
    }
    const int spawn_error =
        spawn_child(child, run_id, children, child_count + 1, child.tel[1],
                    -1, events_fd);
    if (spawn_error != 0) {
      const int code = (spawn_error == EPERM || spawn_error == EACCES)
                           ? kExitPermission
                           : kExitVerify;
      return finalize(false, code, "spawn-failed");
    }
    close_fd(child.reg[0]);
    close_fd(child.rep[1]);
    close_fd(child.tel[1]);
    collector.add_child(child.tel[0], child.service, child.generation);
    child.tel[0] = -1;
    cpu_load_index = child_count;
    ++child_count;
    cpu_load_params.intensity_percent = plan->intensity_percent;
    cpu_load_params.duration_ns = plan->duration_ns;
  }

  rl::Registration registrations[kMaxChildren] = {};
  registrations[0].t0_ns = t0_ns;
  registrations[0].upstream_pid = 0;
  registrations[0].downstream_pid = static_cast<int32_t>(children[1].pid);
  registrations[0].supervisor_chid = health.chid;
  registrations[0].mode = mode;
  registrations[0].generation = 1;
  registrations[0].reserved = rl::kRegistrationHeartbeat;
  std::memcpy(registrations[0].target_boot_id, boot_id, 36);
  registrations[1].t0_ns = t0_ns;
  registrations[1].upstream_pid = static_cast<int32_t>(children[0].pid);
  registrations[1].downstream_pid = static_cast<int32_t>(children[2].pid);
  registrations[1].supervisor_chid = health.chid;
  registrations[1].mode = mode;
  registrations[1].generation = 1;
  registrations[1].reserved = rl::kRegistrationHeartbeat;
  std::memcpy(registrations[1].target_boot_id, boot_id, 36);
  registrations[2].t0_ns = t0_ns;
  registrations[2].upstream_pid = static_cast<int32_t>(children[1].pid);
  registrations[2].downstream_pid = 0;
  registrations[2].supervisor_chid = health.chid;
  registrations[2].mode = mode;
  registrations[2].generation = 1;
  registrations[2].reserved = rl::kRegistrationHeartbeat;
  std::memcpy(registrations[2].target_boot_id, boot_id, 36);

  rl::SensorFaultParams sensor_fault_params = {};
  bool sensor_fault_run = false;
  if (plan != nullptr && plan->kind == ExtendedPlanKind::SensorFault) {
    registrations[0].reserved |= rl::kRegistrationSensorFault;
    sensor_fault_params.mode_mask = plan->sensor_mode_mask;
    sensor_fault_params.start_ns = t0_ns + plan->at_ns;
    sensor_fault_params.duration_ns = plan->duration_ns;
    sensor_fault_run = true;
  }
  for (int index = 0; index < 3; ++index) {
    const void *extra = nullptr;
    std::size_t extra_size = 0;
    if (index == 0 && sensor_fault_run) {
      extra = &sensor_fault_params;
      extra_size = sizeof(sensor_fault_params);
    }
    const Failure sent = send_registration(children[index],
                                           registrations[index], extra,
                                           extra_size);
    if (!sent.ok) {
      return finalize(false, sent.code, sent.reason);
    }
    push_process(children[index], false, 0);
  }

  if (cpu_load_index >= 0) {
    rl::Registration load_registration = {};
    load_registration.t0_ns = t0_ns + plan->at_ns;
    load_registration.upstream_pid = 0;
    load_registration.downstream_pid = 0;
    load_registration.supervisor_chid = 0;
    load_registration.mode = mode;
    load_registration.generation = 1;
    load_registration.reserved = rl::kRegistrationCpuLoad;
    std::memcpy(load_registration.target_boot_id, boot_id, 36);
    const Failure sent =
        send_registration(children[cpu_load_index], load_registration,
                          &cpu_load_params, sizeof(cpu_load_params));
    if (!sent.ok) {
      return finalize(false, sent.code, sent.reason);
    }
    push_process(children[cpu_load_index], false, 0);
  }

  if (profile.has_fault) {
    Record fault_requested =
        make_record(EventCode::FaultRequested, SourceCode::Supervisor, 1,
                    SeverityCode::Info, event_mono_us());
    fault_requested.payload.fault.type =
        static_cast<uint8_t>(FaultTypeCode::ProcessCrash);
    fault_requested.payload.fault.target =
        static_cast<uint8_t>(SourceCode::Fusion);
    fault_requested.payload.fault.reason =
        static_cast<uint16_t>(ReasonCode::FaultScheduled);
    std::memcpy(fault_requested.payload.fault.fault_id, profile.fault_id,
                std::strlen(profile.fault_id) + 1);
    push(fault_requested);
  }

  if (plan != nullptr && plan->kind != ExtendedPlanKind::None) {
    Record requested =
        make_record(EventCode::FaultRequested, SourceCode::Supervisor, 1,
                    SeverityCode::Info, event_mono_us());
    requested.payload.fault.type = static_cast<uint8_t>(
        plan->kind == ExtendedPlanKind::CpuLoad
            ? FaultTypeCode::CpuLoad
            : FaultTypeCode::SensorFault);
    requested.payload.fault.target = static_cast<uint8_t>(
        plan->kind == ExtendedPlanKind::CpuLoad ? SourceCode::Cpuload
                                                : SourceCode::Sensor);
    requested.payload.fault.reason =
        static_cast<uint16_t>(ReasonCode::FaultScheduled);
    std::memcpy(requested.payload.fault.fault_id, plan->fault_id,
                std::strlen(plan->fault_id) + 1);
    push(requested);
  }

  const Failure ready =
      wait_for_ready(children, child_count, t0_ns, hard_deadline_ns);
  if (!ready.ok) {
    return finalize(false, ready.code, ready.reason);
  }

  if (profile.has_fault) {
    /* Arm the one-shot fault and the heartbeat watch for Fusion generation 1. */
    fault.fault_at_ns = t0_ns + rl::kCrashFaultAtNs;
    fault.target_pid.store(static_cast<int32_t>(children[1].pid),
                           std::memory_order_release);
    fault.target_generation.store(1, std::memory_order_release);
    if (pthread_create(&fault.thread, nullptr, &fault_thread, &fault) != 0) {
      return finalize(false, kExitVerify, "fault-thread");
    }
    fault_started = true;
  }

  health.generation.store(1, std::memory_order_release);
  health.last_pulse_us.store(rl::monotonic_ns() / 1000,
                             std::memory_order_release);
  health.active.store(true, std::memory_order_release);
  push_health(1, ServiceStateCode::Running, ReasonCode::Started);

  const Failure started = wait_until(t0_ns, hard_deadline_ns);
  if (!started.ok) {
    return finalize(false, started.code, started.reason);
  }

  int64_t next_heartbeat_ns = rl::monotonic_ns() + kHeartbeatPeriodNs;
  bool fault_applied_emitted = false;
  bool health_failure_emitted = false;
  bool fusion_done = false;
  bool restart_pending = false;
  int64_t restart_due_ns = 0;
  uint32_t restart_generation = 0;
  int restarts = 0;
  uint32_t fusion_generation = 1;
  pid_t fusion_pid = children[1].pid;
  const pid_t sensor_pid = children[0].pid;
  const pid_t control_pid = children[2].pid;
  /* fusion-restart-exhaust: kill each restarted generation once it has been
   * Running for kExhaustKillDelayNs, so every attempt is a real failure. */
  int64_t exhaust_kill_due_ns = 0;
  bool exhaust_kill_done = true;
  uint32_t exhaust_killed_generation = 0;
  /* P1-01 supervisor-enforced backstop: kill only the registered cpuload
   * child if it is still alive after its declared self-termination +
   * kCpuLoadKillGraceNs.  A successful run requires the worker to stop on
   * its own, so this flag makes a forced kill a run failure. */
  const int64_t cpu_load_kill_deadline_ns =
      cpu_load_index >= 0
          ? t0_ns + plan->at_ns + plan->duration_ns +
                rl::kCpuLoadKillGraceNs
          : 0;
  bool cpu_load_forced = false;

  for (;;) {
    if (g_stop) {
      return finalize(false, kExitVerify, "interrupted");
    }
    const int64_t now_ns = rl::monotonic_ns();
    if (now_ns < 0) {
      return finalize(false, kExitVerify, "clock-failure");
    }
    if (now_ns >= hard_deadline_ns) {
      return finalize(false, kExitVerify, "watchdog");
    }

    if (cpu_load_index >= 0 && !cpu_load_forced &&
        now_ns >= cpu_load_kill_deadline_ns) {
      Child &load_child = children[cpu_load_index];
      if (load_child.pid > 0 && !load_child.exited && !load_child.reaped) {
        (void)::kill(load_child.pid, SIGKILL);
        cpu_load_forced = true;
      }
    }

    if (fault.applied.load(std::memory_order_acquire) &&
        !fault_applied_emitted) {
      Record applied =
          make_record(EventCode::FaultApplied, SourceCode::Supervisor, 1,
                      SeverityCode::Warn,
                      fault.actual_us.load(std::memory_order_acquire));
      applied.payload.fault.type =
          static_cast<uint8_t>(FaultTypeCode::ProcessCrash);
      applied.payload.fault.target =
          static_cast<uint8_t>(SourceCode::Fusion);
      applied.payload.fault.has_actual = 1;
      applied.payload.fault.reason =
          static_cast<uint16_t>(ReasonCode::FaultApplied);
      applied.payload.fault.actual_time_us =
          fault.actual_us.load(std::memory_order_acquire);
      std::memcpy(applied.payload.fault.fault_id, profile.fault_id,
                  std::strlen(profile.fault_id) + 1);
      push(applied);
      fault_applied_emitted = true;
    }

    const int64_t failed_generation =
        health.failure_generation.load(std::memory_order_acquire);
    if (failed_generation > 0 && !health_failure_emitted) {
      push_health(static_cast<uint32_t>(failed_generation),
                  ServiceStateCode::LatchedFailed,
                  ReasonCode::HeartbeatMissed);
      health_failure_emitted = true;
      if (fusion_pid > 0) {
        Child *active_fusion = nullptr;
        for (int index = 0; index < child_count; ++index) {
          if (children[index].is_fusion &&
              children[index].generation == fusion_generation &&
              !children[index].exited) {
            active_fusion = &children[index];
          }
        }
        if (active_fusion != nullptr) {
          (void)::kill(active_fusion->pid, SIGKILL);
        }
      }
    }

    if (health.active.load(std::memory_order_acquire) && now_ns >= next_heartbeat_ns) {
      const uint32_t generation =
          health.generation.load(std::memory_order_acquire);
      Record heartbeat =
          make_record(EventCode::Heartbeat, SourceCode::Supervisor, 1,
                      SeverityCode::Info, now_ns / 1000);
      heartbeat.payload.health.service =
          static_cast<uint8_t>(ServiceCode::Fusion);
      heartbeat.payload.health.generation = generation;
      heartbeat.payload.health.state =
          static_cast<uint8_t>(ServiceStateCode::Running);
      heartbeat.payload.health.reason =
          static_cast<uint16_t>(ReasonCode::HeartbeatOk);
      push(heartbeat);
      next_heartbeat_ns = now_ns + kHeartbeatPeriodNs;
    }

    if (restart_pending && now_ns >= restart_due_ns) {
      restart_pending = false;
      bool spawned = false;
      Child *candidate = child_count < kMaxChildren ? &children[child_count]
                                                    : nullptr;
      if (candidate != nullptr) {
        Child &child = *candidate;
        child = Child{};
        child.name = "fusion";
        child.executable = "./rl-fusion";
        child.service = static_cast<uint8_t>(SourceCode::Fusion);
        child.generation = restart_generation;
        child.is_fusion = true;
        if (make_pipe(child.reg) && make_pipe(child.rep) &&
            make_pipe(child.tel)) {
          const int spawn_error =
              spawn_child(child, run_id, children, child_count + 1,
                          child.tel[1], -1, events_fd);
          if (spawn_error != 0) {
            std::fprintf(stderr,
                         "rl-supervisor: restart spawn error=%d errno=%d\n",
                         spawn_error, errno);
          }
          if (spawn_error == 0) {
            close_fd(child.reg[0]);
            close_fd(child.rep[1]);
            close_fd(child.tel[1]);
            collector.add_child(child.tel[0], child.service,
                                child.generation);
            child.tel[0] = -1;
            rl::Registration registration = {};
            registration.t0_ns = t0_ns;
            registration.upstream_pid = static_cast<int32_t>(sensor_pid);
            registration.downstream_pid =
                static_cast<int32_t>(control_pid);
            registration.supervisor_chid = health.chid;
            registration.mode = mode;
            registration.generation = static_cast<int32_t>(restart_generation);
            registration.reserved = rl::kRegistrationHeartbeat;
            std::memcpy(registration.target_boot_id, boot_id, 36);
            const Failure sent = send_registration(child, registration);
            if (!sent.ok) {
              std::fprintf(stderr,
                           "rl-supervisor: restart registration reason=%s "
                           "detail=%s\n",
                           sent.reason, sent.detail);
            }
            if (sent.ok) {
              ++child_count;
              fusion_pid = child.pid;
              fusion_generation = restart_generation;
              ++restarts;
              push_process(child, false, 0);
              Record recovery = make_record(
                  EventCode::RecoveryStarted, SourceCode::Supervisor, 1,
                  SeverityCode::Info, rl::monotonic_ns() / 1000);
              recovery.payload.recovery.service =
                  static_cast<uint8_t>(ServiceCode::Fusion);
              recovery.payload.recovery.generation =
                  restart_generation;
              recovery.payload.recovery.reason =
                  static_cast<uint16_t>(ReasonCode::RestartBackoff);
              recovery.payload.recovery.has_fault = 1;
              std::memcpy(recovery.payload.recovery.fault_id, profile.fault_id,
                          std::strlen(profile.fault_id) + 1);
              push(recovery);
              rl::SupervisionNotice notice = {};
              notice.type = static_cast<uint32_t>(rl::NoticeType::Endpoint);
              notice.service =
                  static_cast<uint32_t>(ServiceCode::Fusion);
              notice.generation = restart_generation;
              notice.pid = static_cast<int32_t>(child.pid);
              int notice_error = 0;
              const int notice_targets[2] = {0, 2};
              for (int target = 0; target < 2; ++target) {
                const int notice_fd =
                    children[notice_targets[target]].notice[1];
                if (notice_fd >= 0 &&
                    !write_all(notice_fd, &notice, sizeof notice,
                               &notice_error)) {
                  setup_ok = false;
                }
              }
              health.generation.store(restart_generation,
                                      std::memory_order_release);
              health.last_pulse_us.store(0, std::memory_order_release);
              health.active.store(false, std::memory_order_release);
              health.failure_generation.store(0, std::memory_order_release);
              health_failure_emitted = false;
              spawned = true;
            }
          }
        }
        if (!spawned) {
          std::fprintf(stderr,
                       "rl-supervisor: restart failed at generation=%u "
                       "child_count=%d errno=%d\n",
                       restart_generation, child_count, errno);
          close_fd(child.reg[0]);
          close_fd(child.reg[1]);
          close_fd(child.rep[0]);
          close_fd(child.rep[1]);
          close_fd(child.tel[0]);
          close_fd(child.tel[1]);
        }
      }
      if (!spawned) {
        fusion_done = true;
        Record failed = make_record(EventCode::RecoveryFailed,
                                    SourceCode::Supervisor, 1,
                                    SeverityCode::Error,
                                    rl::monotonic_ns() / 1000);
        failed.payload.recovery.service =
            static_cast<uint8_t>(ServiceCode::Fusion);
        failed.payload.recovery.generation = restart_generation;
        failed.payload.recovery.reason =
            static_cast<uint16_t>(ReasonCode::SpawnFailed);
        failed.payload.recovery.has_fault = 1;
        std::memcpy(failed.payload.recovery.fault_id, profile.fault_id,
                    std::strlen(profile.fault_id) + 1);
        push(failed);
        setup_ok = false;
      }
    }

    for (int index = 0; index < child_count; ++index) {
      Child &child = children[index];
      if (!child.active) {
        continue;
      }
      (void)reap_nonblocking(child);
      if (child.exited && !child.exit_handled) {
        child.exit_handled = true;
        drain_report(child);
        int exit_status = 0;
        if (child.status_known) {
          if (WIFEXITED(child.status)) {
            exit_status = WEXITSTATUS(child.status);
          } else if (WIFSIGNALED(child.status)) {
            /* The signal number is the exit evidence for a signalled
             * process (the killed Fusion generation reports 9). */
            exit_status = WTERMSIG(child.status);
          } else {
            exit_status = child.status;
          }
        }
        push_process(child, true, exit_status);
        if (child.is_fusion) {
          health.active.store(false, std::memory_order_release);
          push_health(child.generation, ServiceStateCode::Exited,
                      ReasonCode::ProcessExit);
          if (child.summary_received) {
            fusion_done = true;
          } else if (protected_mode && restarts < profile.max_restarts &&
                     rl::monotonic_ns() < deadline_ns &&
                     !restart_pending) {
            restart_pending = true;
            restart_generation = child.generation + 1;
            restart_due_ns = rl::monotonic_ns() + kCrashBackoffNs;
            push_health(child.generation, ServiceStateCode::Restarting,
                        ReasonCode::RestartBackoff);
          } else {
            fusion_done = true;
            if (protected_mode && profile.max_restarts > 0) {
              Record failed = make_record(
                  EventCode::RecoveryFailed, SourceCode::Supervisor, 1,
                  SeverityCode::Error, rl::monotonic_ns() / 1000);
              failed.payload.recovery.service =
                  static_cast<uint8_t>(ServiceCode::Fusion);
              failed.payload.recovery.generation = child.generation;
              failed.payload.recovery.reason = static_cast<uint16_t>(
                  restarts >= profile.max_restarts
                      ? ReasonCode::BudgetExhausted
                      : ReasonCode::Canceled);
              failed.payload.recovery.has_fault = 1;
              std::memcpy(failed.payload.recovery.fault_id, profile.fault_id,
                          std::strlen(profile.fault_id) + 1);
              push(failed);
              if (profile.exhaust) {
                push_health(child.generation,
                            ServiceStateCode::LatchedFailed,
                            ReasonCode::HeartbeatMissed);
              }
            }
          }
        } else if (!child.summary_received) {
          setup_ok = false;
          failure_reason = "child-exit";
        }
      }
    }

    (void)poll_reports(children, child_count, false, 10);

    for (int index = 0; index < child_count; ++index) {
      Child &child = children[index];
      if (!child.is_fusion || !child.ready || child.health_running_emitted ||
          child.exit_handled) {
        continue;
      }
      if (child.ready_error != 0) {
        continue;
      }
      child.health_running_emitted = true;
      health.generation.store(child.generation, std::memory_order_release);
      health.last_pulse_us.store(rl::monotonic_ns() / 1000,
                                 std::memory_order_release);
      health.active.store(true, std::memory_order_release);
      health.failure_generation.store(0, std::memory_order_release);
      health_failure_emitted = false;
      next_heartbeat_ns = rl::monotonic_ns() + kHeartbeatPeriodNs;
      push_health(child.generation, ServiceStateCode::Running,
                  ReasonCode::Started);
      if (profile.exhaust && child.generation >= 2) {
        exhaust_kill_due_ns = rl::monotonic_ns() + kExhaustKillDelayNs;
        exhaust_kill_done = false;
        exhaust_killed_generation = child.generation;
      }
    }

    if (profile.exhaust && !exhaust_kill_done && now_ns >= exhaust_kill_due_ns) {
      Child *victim = nullptr;
      for (int index = 0; index < child_count; ++index) {
        Child &child = children[index];
        if (child.is_fusion && child.generation == exhaust_killed_generation &&
            !child.exited && !child.reaped && child.pid > 0) {
          victim = &child;
          break;
        }
      }
      if (victim != nullptr) {
        (void)::kill(victim->pid, SIGKILL);
        exhaust_kill_done = true;
      }
    }

    bool all_exited = true;
    for (int index = 0; index < child_count; ++index) {
      if (children[index].active && children[index].pid > 0 &&
          !children[index].reaped) {
        all_exited = false;
      }
    }
    if (children[0].summary_received && children[2].summary_received &&
        fusion_done && all_exited) {
      break;
    }
    if (now_ns >= summary_deadline_ns) {
      setup_ok = false;
      failure_reason = "summary-timeout";
      break;
    }
  }

  bool structural_ok = setup_ok && !g_stop;
  if (profile.has_fault &&
      !fault.applied.load(std::memory_order_acquire)) {
    structural_ok = false;
  }
  if (profile.exhaust) {
    if (protected_mode) {
      if (restarts != static_cast<int>(kExhaustAttempts) ||
          fusion_generation != 1u + kExhaustAttempts) {
        structural_ok = false;
      }
    } else {
      structural_ok = false;
    }
  } else if (profile.max_restarts > 0 && protected_mode) {
    if (fusion_generation < 2) {
      structural_ok = false;
    }
    bool latest_summary = false;
    for (int index = 0; index < child_count; ++index) {
      if (children[index].is_fusion &&
          children[index].generation == fusion_generation &&
          children[index].summary_received) {
        latest_summary = true;
      }
    }
    if (!latest_summary) {
      structural_ok = false;
    }
  } else {
    if (fusion_generation != 1 || restarts != 0) {
      structural_ok = false;
    }
  }
  if (!children[0].summary_received || !children[2].summary_received) {
    structural_ok = false;
  }
  if (cpu_load_index >= 0) {
    const Child &load = children[cpu_load_index];
    if (!load.summary_received || !load.exited || !load.status_known ||
        !WIFEXITED(load.status) || WEXITSTATUS(load.status) != 0 ||
        load.summary.completed == 0 || cpu_load_forced) {
      structural_ok = false;
    }
  }
  if (sensor_fault_run && protected_mode) {
    /* The documented protected policy must actually be exercised: at least
     * one Control cycle must have produced the local fallback. */
    if (children[2].summary.degraded == 0) {
      structural_ok = false;
    }
  }
  if (structural_ok) {
    return finalize(true, kExitOk, nullptr);
  }
  return finalize(false, kExitVerify, "run-incomplete");
}

/* ---------------------------------------------------------------------- */
/* fusion-delay preset                                                      */
/* ---------------------------------------------------------------------- */

/*
 * Supervisor-side view of the Fusion delay acknowledgements.  Fusion sends
 * one pulse when it applies the window and one when it clears; only the
 * registered generation is accepted.  The actual event timestamps remain
 * Fusion's; these flags only give the supervisor causal ordering and a hard
 * precondition for a successful run.
 */
struct DelayAckContext {
  int chid = -1;
  std::atomic<bool> stop{false};
  std::atomic<int64_t> applied_us{0};
  std::atomic<int64_t> cleared_us{0};
  std::atomic<uint32_t> applied_generation{0};
  std::atomic<uint32_t> cleared_generation{0};
  pthread_t thread{};
};

void *delay_ack_thread(void *argument) {
  auto *context = static_cast<DelayAckContext *>(argument);
  while (!context->stop.load(std::memory_order_acquire)) {
    uint64_t timeout = 50000000ULL;
    if (TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_RECEIVE, nullptr, &timeout,
                     nullptr) == -1) {
      struct timespec pause;
      pause.tv_sec = 0;
      pause.tv_nsec = 10000000L;
      (void)::nanosleep(&pause, nullptr);
      continue;
    }
    struct _pulse pulse;
    std::memset(&pulse, 0, sizeof pulse);
    struct _msg_info info;
    std::memset(&info, 0, sizeof info);
    errno = 0;
    const rcvid_t rcvid =
        MsgReceive(context->chid, &pulse, sizeof pulse, &info);
    const int receive_error = errno;
    if (rcvid == 0) {
      const int64_t now_us = rl::monotonic_ns() / 1000;
      if (pulse.code == rl::kDelayAppliedPulse) {
        context->applied_generation.store(
            static_cast<uint32_t>(pulse.value.sival_int),
            std::memory_order_release);
        context->applied_us.store(now_us, std::memory_order_release);
      } else if (pulse.code == rl::kDelayClearedPulse) {
        context->cleared_generation.store(
            static_cast<uint32_t>(pulse.value.sival_int),
            std::memory_order_release);
        context->cleared_us.store(now_us, std::memory_order_release);
      }
    } else if (rcvid > 0) {
      (void)MsgError(rcvid, ENOSYS);
    } else if (receive_error != ETIMEDOUT && receive_error != EINTR) {
      struct timespec pause;
      pause.tv_sec = 0;
      pause.tv_nsec = 10000000L;
      (void)::nanosleep(&pause, nullptr);
    }
  }
  return nullptr;
}

int run_fusion_delay(const std::string &run_id,
                     const std::string &mode_name) {
  using namespace rl::telemetry;
  const bool protected_mode = mode_name == "protected";
  const int32_t mode =
      protected_mode ? rl::kModeProtected : rl::kModeUnprotected;
  const char *config_hash = protected_mode ? kDelayConfigHashProtected
                                           : kDelayConfigHashUnprotected;

  const char *experiment = std::getenv("RL_EXPERIMENT_MODE");
  if (experiment == nullptr || std::strcmp(experiment, "1") != 0) {
    std::fprintf(
        stderr,
        "rl-supervisor: fusion-delay requires RL_EXPERIMENT_MODE=1; "
        "refusing\n");
    return kExitUsage;
  }

  const int64_t start_ns = rl::monotonic_ns();
  if (start_ns < 0) {
    std::fprintf(stderr, "rl-supervisor: clock-failure\n");
    return kExitVerify;
  }
  const int64_t t0_ns = start_ns + kStartupMarginNs;
  const int64_t t0_us = t0_ns / 1000;
  const int64_t deadline_ns = t0_ns + rl::kDurationNs;
  const int64_t summary_deadline_ns = deadline_ns + kSummaryGraceNs;
  const int64_t hard_deadline_ns = start_ns + kWatchdogNs;
  const int64_t fault_at_ns = t0_ns + kDelayFaultAtNs;
  const int64_t apply_deadline_ns = fault_at_ns + 500000000LL;
  auto event_mono_us = [t0_us]() {
    const int64_t now_us = rl::monotonic_ns() / 1000;
    return now_us > t0_us ? now_us : t0_us;
  };

  char boot_id[37];
  make_boot_uuid(boot_id);
  const uint64_t run_token = rl::run_token_for(run_id.c_str());

  int file_error = 0;
  std::string events_path;
  int events_fd = make_events_file(run_id, &events_path, &file_error);
  if (events_fd < 0) {
    char zeros[65];
    std::memset(zeros, '0', 64);
    zeros[64] = '\0';
    print_run_line(file_error == EACCES || file_error == EPERM ? "ERROR"
                                                               : "ABORTED",
                   run_id, protected_mode ? "protected" : "unprotected", 0, 0,
                   zeros);
    return (file_error == EACCES || file_error == EPERM) ? kExitPermission
                                                         : kExitVerify;
  }

  static Collector collector;
  if (!collector.start(events_fd, run_id.c_str(), boot_id)) {
    (void)::close(events_fd);
    std::memset(boot_id, 0, sizeof boot_id);
    char zeros[65];
    std::memset(zeros, '0', 64);
    zeros[64] = '\0';
    print_run_line("ERROR", run_id,
                   protected_mode ? "protected" : "unprotected", 0, 0, zeros);
    return kExitVerify;
  }

  Child children[kMaxChildren];
  int child_count = 0;
  DelayAckContext ack;
  bool ack_started = false;
  bool setup_ok = true;
  std::string failure_reason = "none";

  auto push = [&](const Record &record) {
    if (!collector.push_supervisor(record)) {
      setup_ok = false;
    }
  };
  auto push_process = [&](const Child &child, bool exited,
                          int32_t exit_status) {
    Record record = make_record(
        exited ? EventCode::ProcessExited : EventCode::ProcessStarted,
        SourceCode::Supervisor, 1,
        exited ? SeverityCode::Warn : SeverityCode::Info, event_mono_us());
    record.payload.process.service =
        service_code_for_source(child.service);
    record.payload.process.generation = child.generation;
    record.payload.process.pid = static_cast<int32_t>(child.pid);
    record.payload.process.exit_status = exit_status;
    push(record);
  };

  auto finalize = [&](bool ok, int exit_code, const char *reason) -> int {
    if (ack_started) {
      ack.stop.store(true, std::memory_order_release);
      (void)pthread_join(ack.thread, nullptr);
      ack_started = false;
    }
    const int reaped = cleanup_children(children, kMaxChildren);
    if (ack.chid >= 0) {
      (void)ChannelDestroy(ack.chid);
      ack.chid = -1;
    }
    int remaining = 0;
    for (int index = 0; index < child_count; ++index) {
      if (children[index].active && children[index].pid > 0 &&
          !children[index].reaped) {
        ++remaining;
      }
    }
    const int64_t wait_deadline = rl::monotonic_ns() + 2000000000LL;
    while (collector.closed_streams() < collector.added_streams() &&
           rl::monotonic_ns() < wait_deadline) {
      struct timespec pause;
      pause.tv_sec = 0;
      pause.tv_nsec = 5000000L;
      (void)::nanosleep(&pause, nullptr);
    }

    Record cleanup = make_record(EventCode::CleanupResult,
                                 SourceCode::Supervisor, 1,
                                 SeverityCode::Info, rl::monotonic_ns() / 1000);
    cleanup.payload.cleanup.remaining = static_cast<uint32_t>(remaining);
    cleanup.payload.cleanup.active = 0;
    cleanup.payload.cleanup.status =
        (remaining == 0 && reaped == child_count) ? 1 : 2;
    push(cleanup);

    Record supervisor_summary =
        make_record(EventCode::SourceSummary, SourceCode::Supervisor, 1,
                    SeverityCode::Info, 0);
    push(supervisor_summary);
    (void)collector.wait_idle(2000);
    const uint32_t supervisor_last_seq = collector.supervisor_seq();

    SourceSummaryValue values[kMaxCollectorStreams];
    const int value_count =
        collector.snapshot(values, static_cast<int>(kMaxCollectorStreams));

    Record run_end = make_record(EventCode::RunEnd, SourceCode::Supervisor, 1,
                                 SeverityCode::Info, rl::monotonic_ns() / 1000);
    RunEndFields &fields = run_end.payload.run_end;
    fields.status = static_cast<uint8_t>(ok ? RunStatusCode::Completed
                                            : RunStatusCode::Aborted);
    fields.end_us = rl::monotonic_ns() / 1000;
    fields.cleanup_ok =
        (remaining == 0 && reaped == child_count && !collector.failed()) ? 1
                                                                         : 0;
    fields.expected_cycles = kDelayExpectedCycles;
    fields.count = 0;
    fields.items[fields.count].source =
        static_cast<uint8_t>(SourceCode::Supervisor);
    fields.items[fields.count].generation = 1;
    fields.items[fields.count].first_seq = 1;
    fields.items[fields.count].last_seq = supervisor_last_seq;
    fields.items[fields.count].produced =
        static_cast<int64_t>(supervisor_last_seq) - 1;
    fields.items[fields.count].dropped = 0;
    ++fields.count;
    for (int index = 0; index < value_count && fields.count < 5; ++index) {
      if (values[index].source ==
          static_cast<uint8_t>(SourceCode::Supervisor)) {
        continue;
      }
      SummaryItem &item = fields.items[fields.count];
      item.source = values[index].source;
      item.generation = values[index].generation;
      item.first_seq = values[index].first_seq;
      item.last_seq = values[index].last_seq;
      item.produced = values[index].produced;
      item.dropped = values[index].dropped;
      ++fields.count;
    }
    push(run_end);
    (void)collector.wait_idle(2000);
    const bool collector_ok = collector.stop_and_join();

    char sha[65];
    (void)sha256_file(events_path.c_str(), sha);
    make_terminal_output_nonblocking();
    print_evidence(children, child_count);
    if (!collector_ok) {
      std::fprintf(stderr, "rl-supervisor: collector failed\n");
    }
    if (reason != nullptr && reason[0] != '\0' && !ok) {
      std::fprintf(stderr, "rl-supervisor: run-failure reason=%s\n", reason);
    }
    const bool success = ok && collector_ok;
    print_run_line(success ? "COMPLETED" : "ABORTED", run_id,
                   protected_mode ? "protected" : "unprotected",
                   collector.lines(), collector.bytes(), sha);
    if (success) {
      return kExitOk;
    }
    return exit_code == kExitOk ? kExitVerify : exit_code;
  };

  Record run_start = make_record(EventCode::RunStart, SourceCode::Supervisor,
                                 1, SeverityCode::Info, t0_us);
  run_start.payload.run_start.start_us = t0_us;
  run_start.payload.run_start.duration_us = rl::kDurationNs / 1000;
  run_start.payload.run_start.mode = static_cast<uint8_t>(mode);
  std::memcpy(run_start.payload.run_start.config_hash, config_hash, 64);
  push(run_start);
  (void)collector.wait_idle(2000);

  ack.chid = ChannelCreate(0);
  if (ack.chid < 0) {
    return finalize(false, kExitVerify, "ack-channel");
  }
  if (pthread_create(&ack.thread, nullptr, &delay_ack_thread, &ack) != 0) {
    return finalize(false, kExitVerify, "ack-thread");
  }
  ack_started = true;

  const char *names[3] = {"sensor", "fusion", "control"};
  const char *executables[3] = {"./rl-sensor", "./rl-fusion", "./rl-control"};
  const uint8_t services[3] = {
      static_cast<uint8_t>(SourceCode::Sensor),
      static_cast<uint8_t>(SourceCode::Fusion),
      static_cast<uint8_t>(SourceCode::Control)};
  for (int index = 0; index < 3; ++index) {
    Child &child = children[index];
    child.name = names[index];
    child.executable = executables[index];
    child.service = services[index];
    child.generation = 1;
    child.is_fusion = index == 1;
    if (!make_pipe(child.reg) || !make_pipe(child.rep) ||
        !make_pipe(child.tel) || !make_pipe(child.notice)) {
      return finalize(false, kExitVerify, "pipe-failed");
    }
    const int spawn_error =
        spawn_child(child, run_id, children, 3, child.tel[1], child.notice[0],
                    events_fd);
    if (spawn_error != 0) {
      const int code = (spawn_error == EPERM || spawn_error == EACCES)
                           ? kExitPermission
                           : kExitVerify;
      return finalize(false, code, "spawn-failed");
    }
    close_fd(child.reg[0]);
    close_fd(child.rep[1]);
    close_fd(child.tel[1]);
    close_fd(child.notice[0]);
    collector.add_child(child.tel[0], child.service, child.generation);
    child.tel[0] = -1;
    ++child_count;
  }

  rl::Registration registrations[3] = {};
  for (int index = 0; index < 3; ++index) {
    registrations[index].t0_ns = t0_ns;
    registrations[index].supervisor_chid = ack.chid;
    registrations[index].mode = mode;
    registrations[index].generation = 1;
    std::memcpy(registrations[index].target_boot_id, boot_id, 36);
  }
  registrations[0].downstream_pid = static_cast<int32_t>(children[1].pid);
  registrations[1].upstream_pid = static_cast<int32_t>(children[0].pid);
  registrations[1].downstream_pid = static_cast<int32_t>(children[2].pid);
  registrations[1].reserved = rl::kRegistrationDelayControl;
  registrations[2].upstream_pid = static_cast<int32_t>(children[1].pid);
  for (int index = 0; index < 3; ++index) {
    const Failure sent =
        send_registration(children[index], registrations[index]);
    if (!sent.ok) {
      return finalize(false, sent.code, sent.reason);
    }
    push_process(children[index], false, 0);
  }

  Record fault_requested =
      make_record(EventCode::FaultRequested, SourceCode::Supervisor, 1,
                  SeverityCode::Info, event_mono_us());
  fault_requested.payload.fault.type =
      static_cast<uint8_t>(FaultTypeCode::IpcDelay);
  fault_requested.payload.fault.target =
      static_cast<uint8_t>(SourceCode::Fusion);
  fault_requested.payload.fault.reason =
      static_cast<uint16_t>(ReasonCode::ScheduledAt4000ms);
  std::memcpy(fault_requested.payload.fault.fault_id, kDelayFaultId,
              std::strlen(kDelayFaultId) + 1);
  push(fault_requested);

  const Failure ready =
      wait_for_ready(children, 3, t0_ns, hard_deadline_ns);
  if (!ready.ok) {
    return finalize(false, ready.code, ready.reason);
  }
  const Failure started = wait_until(t0_ns, hard_deadline_ns);
  if (!started.ok) {
    return finalize(false, started.code, started.reason);
  }

  bool fault_sent = false;
  bool applied = false;
  bool cleared = false;
  bool cleared_forwarded = false;

  for (;;) {
    if (g_stop) {
      return finalize(false, kExitVerify, "interrupted");
    }
    const int64_t now_ns = rl::monotonic_ns();
    if (now_ns < 0) {
      return finalize(false, kExitVerify, "clock-failure");
    }
    if (now_ns >= hard_deadline_ns) {
      return finalize(false, kExitVerify, "watchdog");
    }

    if (!applied) {
      const int64_t applied_us = ack.applied_us.load(std::memory_order_acquire);
      if (applied_us > 0 &&
          ack.applied_generation.load(std::memory_order_acquire) == 1) {
        applied = true;
      }
    }
    if (!cleared) {
      const int64_t cleared_us = ack.cleared_us.load(std::memory_order_acquire);
      if (cleared_us > 0 &&
          ack.cleared_generation.load(std::memory_order_acquire) == 1) {
        cleared = true;
      }
    }

    if (!fault_sent && now_ns >= fault_at_ns) {
      rl::SupervisionNotice notice;
      std::memset(&notice, 0, sizeof notice);
      notice.type = static_cast<uint32_t>(rl::NoticeType::DelayWindow);
      notice.service =
          static_cast<uint32_t>(rl::telemetry::ServiceCode::Fusion);
      notice.generation = 1;
      notice.run_token = run_token;
      notice.delay_ms = kDelayMs;
      notice.hold_ms = kDelayHoldMs;
      int write_error = 0;
      if (!write_all(children[1].notice[1], &notice, sizeof notice,
                     &write_error)) {
        setup_ok = false;
        failure_reason = "fault-not-delivered";
      }
      if (!write_all(children[2].notice[1], &notice, sizeof notice,
                     &write_error)) {
        setup_ok = false;
        failure_reason = "fault-not-delivered";
      }
      fault_sent = true;
    }

    if (fault_sent && !applied && now_ns >= apply_deadline_ns) {
      setup_ok = false;
      failure_reason = "fault-not-applied";
    }

    if (applied && !cleared_forwarded && cleared) {
      rl::SupervisionNotice notice;
      std::memset(&notice, 0, sizeof notice);
      notice.type = static_cast<uint32_t>(rl::NoticeType::DelayCleared);
      notice.service =
          static_cast<uint32_t>(rl::telemetry::ServiceCode::Fusion);
      notice.generation = 1;
      notice.run_token = run_token;
      int write_error = 0;
      if (!write_all(children[2].notice[1], &notice, sizeof notice,
                     &write_error)) {
        setup_ok = false;
        failure_reason = "clear-not-delivered";
      }
      cleared_forwarded = true;
    }

    for (int index = 0; index < child_count; ++index) {
      Child &child = children[index];
      if (!child.active) {
        continue;
      }
      (void)reap_nonblocking(child);
      if (child.exited && !child.exit_handled) {
        child.exit_handled = true;
        drain_report(child);
        int exit_status = 0;
        if (child.status_known) {
          if (WIFEXITED(child.status)) {
            exit_status = WEXITSTATUS(child.status);
          } else if (WIFSIGNALED(child.status)) {
            exit_status = WTERMSIG(child.status);
          } else {
            exit_status = child.status;
          }
        }
        push_process(child, true, exit_status);
        if (!child.summary_received) {
          setup_ok = false;
          failure_reason = "child-exit";
        }
      }
    }

    bool all_done = true;
    for (int index = 0; index < child_count; ++index) {
      if (!children[index].summary_received || !children[index].exited) {
        all_done = false;
      }
    }
    if (all_done) {
      break;
    }
    if (now_ns >= summary_deadline_ns) {
      setup_ok = false;
      failure_reason = "summary-timeout";
      break;
    }

    int64_t until_ns = now_ns + kWaitSliceNs;
    if (!fault_sent && fault_at_ns < until_ns) {
      until_ns = fault_at_ns;
    }
    if (fault_sent && !applied && apply_deadline_ns < until_ns) {
      until_ns = apply_deadline_ns;
    }
    if (summary_deadline_ns < until_ns) {
      until_ns = summary_deadline_ns;
    }
    (void)poll_reports(children, child_count, false,
                       poll_slice_ms(now_ns, until_ns));
  }

  bool structural_ok = setup_ok && !g_stop && fault_sent && applied &&
                       cleared && cleared_forwarded;
  for (int index = 0; index < 3; ++index) {
    const Child &child = children[index];
    if (!child.summary_received || !child.exited || !child.status_known) {
      structural_ok = false;
      continue;
    }
    if (!WIFEXITED(child.status) || WEXITSTATUS(child.status) != 0) {
      structural_ok = false;
    }
  }
  if (!children[0].summary_received || !children[1].summary_received ||
      !children[2].summary_received) {
    return finalize(false, kExitVerify, "missing-summary");
  }
  const rl::Summary &sensor = children[0].summary;
  const rl::Summary &fusion = children[1].summary;
  const rl::Summary &control = children[2].summary;
  if (static_cast<uint64_t>(sensor.completed) + sensor.skipped !=
      kDelayExpectedCycles) {
    structural_ok = false;
  }
  if (static_cast<uint64_t>(fusion.completed) + fusion.skipped !=
      kDelayExpectedFusionCycles) {
    structural_ok = false;
  }
  if (static_cast<uint64_t>(control.completed) + control.skipped !=
      kDelayExpectedCycles) {
    structural_ok = false;
  }
  if (sensor.valid == 0 || fusion.valid == 0 || fusion.rpc_ok == 0 ||
      control.rpc_ok == 0) {
    structural_ok = false;
  }
  if (protected_mode) {
    if (control.valid != control.completed) {
      structural_ok = false;
    }
    if (control.degraded == 0 || control.degraded >= control.valid) {
      structural_ok = false;
    }
  }
  if (structural_ok) {
    return finalize(true, kExitOk, nullptr);
  }
  return finalize(false, kExitVerify,
                  failure_reason == "none" ? "run-incomplete"
                                           : failure_reason.c_str());
}

} // namespace

int main(int argc, char **argv) {
  std::setvbuf(stdout, nullptr, _IONBF, 0);
  std::setvbuf(stderr, nullptr, _IONBF, 0);

  Options options;
  if (!parse_options(argc, argv, &options)) {
    print_usage();
    return kExitUsage;
  }

  install_signal_handlers();

  if (options.preset == "name-check") {
    return run_name_check(options.run_id);
  }
  if (options.preset == "watchdog-check") {
    BaselinePlan plan;
    plan.watchdog_check = true;
    plan.spawn_delay_ns = kWatchdogCheckSpawnDelayNs;
    plan.t0_offset_ns = kWatchdogCheckT0Ns;
    return run_baseline(options.run_id, plan);
  }
  if (options.preset == "fusion-crash") {
    return run_fusion_experiment(options.run_id, options.mode, kCrashProfile);
  }
  if (options.preset == "baseline-events") {
    return run_fusion_experiment(options.run_id, options.mode,
                                 kBaselineEventsProfile);
  }
  if (options.preset == "fusion-restart-exhaust") {
    return run_fusion_experiment(options.run_id, options.mode,
                                 kExhaustProfile);
  }
  if (options.preset == "fusion-delay") {
    return run_fusion_delay(options.run_id, options.mode);
  }
  if (options.preset == "cpu-load") {
    ExtendedPlan plan;
    plan.kind = ExtendedPlanKind::CpuLoad;
    plan.at_ns = kCpuLoadAtNs;
    plan.duration_ns = kCpuLoadDurationNs;
    plan.intensity_percent = kCpuLoadIntensity;
    plan.fault_id = rl::kCpuLoadFaultId;
    return run_fusion_experiment(options.run_id, options.mode,
                                 kCpuLoadProfile, &plan);
  }
  if (options.preset == "sensor-fault") {
    ExtendedPlan plan;
    plan.kind = ExtendedPlanKind::SensorFault;
    plan.at_ns = kSensorFaultAtNs;
    plan.duration_ns = kSensorFaultDurationNs;
    plan.sensor_mode_mask = kSensorFaultModes;
    plan.fault_id = rl::kSensorFaultId;
    return run_fusion_experiment(options.run_id, options.mode,
                                 kSensorFaultProfile, &plan);
  }
  return run_baseline(options.run_id, BaselinePlan{});
}
