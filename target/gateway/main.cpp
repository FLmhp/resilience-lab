/*
 * ResilienceLab local Gateway (T06).
 *
 * Transport: fixed UTF-8 single-line JSON frames (one trailing LF, 65536
 * bytes including LF) over either a loopback-only TCP listener or stdio.
 * The session token is read from the first stdin line before any listener is
 * started and is never accepted from argv, the environment, or a log.
 *
 * Commands (frozen v1): HELLO, PING, START_RUN, GET_STATUS, STOP_RUN,
 * GET_EVENTS.  Replies: HELLO_ACK, ACK, PONG, EVENT, EVENTS_END, ERROR.
 * Every command shape and every event is validated with the shared frozen
 * validator (target/common/contracts.cpp); this process never invents a
 * frame shape.
 *
 * START_RUN maps a validated config by name AND canonical config_hash to one
 * fixed compiled-in supervisor preset (baseline, fusion-crash, fusion-delay)
 * and spawns ./rl-supervisor from the release directory.  The supervisor is
 * put in its own session, so a Gateway death or client disconnect cannot stop
 * the run.  The Gateway only waits for the exact child it spawned; it never
 * sits in the recovery path.
 *
 * STOP_RUN sends SIGTERM to the registered supervisor PID only; the
 * supervisor owns abort-with-cleanup (CLEANUP_RESULT then RUN_END ABORTED).
 *
 * Exit codes: 0 clean end, 2 runtime failure, 64 bad parameters/token.
 */

#include <arpa/inet.h>
#include <cerrno>
#include <cctype>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <dirent.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <string>
#include <string_view>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <unistd.h>
#include <vector>

#include "../common/contracts.hpp"
#include "../common/timing.hpp"

#if !defined(environ)
extern "C" {
extern char **environ;
}
#endif

namespace {

/* ---------------------------------------------------------------------- */
/* constants                                                              */
/* ---------------------------------------------------------------------- */

constexpr int kExitOk = 0;
constexpr int kExitFailure = 2;
constexpr int kExitUsage = 64;

constexpr std::size_t kMaxFrameBytes = 65536;   /* includes LF */
constexpr std::size_t kMaxResponseBytes = 61440; /* one GET_EVENTS batch */
constexpr std::size_t kMaxBatchEvents = 200;
constexpr std::size_t kMaxTokenBytes = 128;
constexpr std::size_t kMaxCacheEntries = 32;
constexpr std::size_t kMaxCachedResponse = 8192;
constexpr std::size_t kMaxRuns = 16;
constexpr std::size_t kMaxMarkerBytes = 512;
constexpr std::size_t kMaxEventFileBytes = 50u * 1024u * 1024u;
constexpr std::size_t kMaxDirectoryEntries = 512;
constexpr int kGatewayPort = 8765;
constexpr int kPollSliceMs = 100;
constexpr int kRunDirWaitMs = 2000;

/* Compiled-in preset identities.  A START_RUN is accepted only when both the
 * config name and the independently recomputed canonical SHA-256 match one
 * of these; no arbitrary supervisor arguments are ever accepted. */
constexpr const char *kBaselineHash =
    "355121f63820a1b91006bc05b02daceb24498fb7208c3ac015d46cbb0620099b";
constexpr const char *kBaselineEventsHashUnprotected =
    "a43ae2b7178355e3cbfc84b777d48d77155282483d00d460bc1e8f5b53aa2809";
constexpr const char *kExhaustHashProtected =
    "087d27874257618f2860a151facbd7c40edf92058e821acc3091736c8eff1678";
constexpr const char *kCrashHashProtected =
    "7c3fe4cb4bbd52131e1a30e805001ac702773ec345ab400be383fa2b57ef275f";
constexpr const char *kCrashHashUnprotected =
    "fe043bfb061310bf2ef708c966df7efe92e847d0f8e2d8252d0eb3323a1dc1d8";
constexpr const char *kDelayHashProtected =
    "23fb1fc9771562ab6b7ae89f26922f6b397f9dfb072e13790b2b830225de525c";
constexpr const char *kDelayHashUnprotected =
    "d59e31ae5fc1278695d445c530a7e6f93cf8ecbbea71f03f03257d561f406518";
/* P1 presets; hashes are exercised by the host contract tests. */
constexpr const char *kCpuLoadHashProtected =
    "4017693101e6f3e5f2da239f674f29a8df4a9b02272c79d9200d3d4859a14a4c";
constexpr const char *kCpuLoadHashUnprotected =
    "fb488bbbd962f44c7a9c504fed1d0bb55734a9e3c4cf48d269b20223f16e7d80";
constexpr const char *kSensorFaultHashProtected =
    "1fed6fb7b9074d6f779e84f728fbf2b6bd570668c6bff31baccb1570d6ec0acd";
constexpr const char *kSensorFaultHashUnprotected =
    "3b93a2fe3488f5c12be400b6c8b3693c2ba659e59a91b287506f8c76123924e5";
constexpr const char *kZeroUuid =
    "00000000-0000-0000-0000-000000000000";
constexpr const char *kCapabilities[] = {"events", "single_run", "token_auth"};

constexpr int64_t kNanosecondsPerSecond = 1000000000LL;

/* ---------------------------------------------------------------------- */
/* process-wide state                                                     */
/* ---------------------------------------------------------------------- */

volatile sig_atomic_t g_terminate = 0;
bool g_listen_mode = false;
pid_t g_launcher_pid = 0;
uint64_t g_uuid_counter = 0;
std::string g_release_dir;
std::string g_boot_id;
int g_listener_fd = -1;

std::string &token_storage() {
  static std::string token;
  return token;
}

const std::string &session_token() { return token_storage(); }

std::string qnx_version_string();

void handle_terminate(int) { g_terminate = 1; }

void install_signal_handlers() {
  struct sigaction action;
  std::memset(&action, 0, sizeof action);
  action.sa_handler = handle_terminate;
  sigemptyset(&action.sa_mask);
  action.sa_flags = 0;
  (void)sigaction(SIGINT, &action, nullptr);
  (void)sigaction(SIGTERM, &action, nullptr);
  (void)::signal(SIGPIPE, SIG_IGN);
}

/* stdio sessions end on stdin EOF; keep a terminal hangup from racing that
 * clean exit.  The TCP listener instead follows the launcher's lifecycle. */
void set_stdio_hangup_policy() { (void)::signal(SIGHUP, SIG_IGN); }

void secure_zero(std::string *value) {
  if (value == nullptr) {
    return;
  }
  volatile char *data = value->empty() ? nullptr : &(*value)[0];
  for (std::size_t index = 0; index < value->size(); ++index) {
    data[index] = 0;
  }
  value->clear();
}

std::string format(const char *pattern, ...) {
  char buffer[512];
  va_list arguments;
  va_start(arguments, pattern);
  const int length = std::vsnprintf(buffer, sizeof buffer, pattern, arguments);
  va_end(arguments);
  if (length <= 0) {
    return std::string();
  }
  if (static_cast<std::size_t>(length) >= sizeof buffer) {
    return std::string(buffer, sizeof buffer - 1);
  }
  return std::string(buffer, static_cast<std::size_t>(length));
}

bool valid_uuid(const std::string &value) {
  if (value.size() != 36) {
    return false;
  }
  for (std::size_t index = 0; index < value.size(); ++index) {
    const char character = value[index];
    if (index == 8 || index == 13 || index == 18 || index == 23) {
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

bool valid_sha256_hex(const std::string &value) {
  if (value.size() != 64) {
    return false;
  }
  for (char character : value) {
    if (!((character >= '0' && character <= '9') ||
          (character >= 'a' && character <= 'f'))) {
      return false;
    }
  }
  return true;
}

std::string make_uuid() {
  struct timespec realtime;
  struct timespec monotonic;
  std::memset(&realtime, 0, sizeof realtime);
  std::memset(&monotonic, 0, sizeof monotonic);
  const bool have_real = ::clock_gettime(CLOCK_REALTIME, &realtime) == 0;
  const bool have_mono = ::clock_gettime(CLOCK_MONOTONIC, &monotonic) == 0;
  const uint64_t real_ns =
      have_real ? static_cast<uint64_t>(realtime.tv_sec) * 1000000000u +
                      static_cast<uint64_t>(realtime.tv_nsec)
                : 0u;
  const uint64_t mono_ns =
      have_mono ? static_cast<uint64_t>(monotonic.tv_sec) * 1000000000u +
                      static_cast<uint64_t>(monotonic.tv_nsec)
                : 0u;
  ++g_uuid_counter;
  uint64_t mix = real_ns ^ (mono_ns * 0x9e3779b97f4a7c15ULL) ^
                 (static_cast<uint64_t>(::getpid()) << 32) ^
                 (g_uuid_counter * 0xbf58476d1ce4e5b9ULL);
  /* splitmix64 finalizer for a well-spread 128-bit-ish value */
  mix ^= mix >> 30;
  mix *= 0xbf58476d1ce4e5b9ULL;
  mix ^= mix >> 27;
  mix *= 0x94d049bb133111ebULL;
  mix ^= mix >> 31;
  uint64_t mix2 = mix ^ (g_uuid_counter << 17) ^ real_ns;
  mix2 ^= mix2 >> 31;
  mix2 *= 0x94d049bb133111ebULL;
  mix2 ^= mix2 >> 29;

  const uint32_t first = static_cast<uint32_t>(mix >> 32);
  const uint32_t second = static_cast<uint32_t>(mix & 0xffffu);
  const uint32_t third = 0x4000u | static_cast<uint32_t>((mix2 >> 16) & 0x0fffu);
  const uint32_t fourth = 0x8000u | static_cast<uint32_t>((mix2 >> 4) & 0x3fffu);
  const uint64_t fifth = (mix2 ^ (mix << 7)) & 0xffffffffffffULL;
  return format("%08x-%04x-%04x-%04x-%012llx", first, second, third, fourth,
                static_cast<unsigned long long>(fifth));
}

/* Strict UTF-8: no overlong forms, no surrogates, <= U+10FFFF. */
bool valid_utf8(std::string_view text) {
  std::size_t index = 0;
  while (index < text.size()) {
    const unsigned char first = static_cast<unsigned char>(text[index]);
    if (first < 0x80) {
      ++index;
      continue;
    }
    std::size_t extra = 0;
    uint32_t code = 0;
    uint32_t minimum = 0;
    if ((first & 0xe0) == 0xc0) {
      extra = 1;
      code = first & 0x1fu;
      minimum = 0x80u;
    } else if ((first & 0xf0) == 0xe0) {
      extra = 2;
      code = first & 0x0fu;
      minimum = 0x800u;
    } else if ((first & 0xf8) == 0xf0) {
      extra = 3;
      code = first & 0x07u;
      minimum = 0x10000u;
    } else {
      return false;
    }
    if (index + extra >= text.size()) {
      return false;
    }
    for (std::size_t offset = 1; offset <= extra; ++offset) {
      const unsigned char continuation =
          static_cast<unsigned char>(text[index + offset]);
      if ((continuation & 0xc0) != 0x80) {
        return false;
      }
      code = (code << 6) | (continuation & 0x3fu);
    }
    if (code < minimum) {
      return false;
    }
    if (code >= 0xd800u && code <= 0xdfffu) {
      return false;
    }
    if (code > 0x10ffffu) {
      return false;
    }
    index += extra + 1;
  }
  return true;
}

bool constant_time_equal(const std::string &left, const std::string &right) {
  if (left.size() != right.size() || left.empty()) {
    return false;
  }
  unsigned char difference = 0;
  for (std::size_t index = 0; index < left.size(); ++index) {
    difference |= static_cast<unsigned char>(left[index]) ^
                  static_cast<unsigned char>(right[index]);
  }
  return difference == 0;
}

std::string sanitize_message(const std::string &text) {
  std::string out;
  out.reserve(text.size() < 200 ? text.size() : 200);
  for (char character : text) {
    const unsigned char value = static_cast<unsigned char>(character);
    if (out.size() >= 200) {
      break;
    }
    if (value >= 0x20 && value <= 0x7e) {
      out.push_back(character);
    } else {
      out.push_back('?');
    }
  }
  if (out.empty()) {
    out = "request failed";
  }
  return out;
}

bool write_all_fd(int fd, const void *data, std::size_t size) {
  const unsigned char *cursor = static_cast<const unsigned char *>(data);
  while (size > 0) {
    const ssize_t written = ::write(fd, cursor, size);
    if (written < 0) {
      if (errno == EINTR) {
        continue;
      }
      return false;
    }
    if (written == 0) {
      return false;
    }
    cursor += written;
    size -= static_cast<std::size_t>(written);
  }
  return true;
}

bool process_alive(pid_t pid) {
  if (pid <= 0) {
    return false;
  }
  if (::kill(pid, 0) == 0) {
    return true;
  }
  return errno == EPERM;
}

/* ---------------------------------------------------------------------- */
/* JSON replies                                                           */
/* ---------------------------------------------------------------------- */

using rl::contract::Json;

std::string error_frame(const std::string &request_id, const char *code,
                        const std::string &message, bool retryable,
                        const std::string *run_id) {
  Json body;
  body["v"] = 1;
  body["type"] = "ERROR";
  body["request_id"] = valid_uuid(request_id) ? request_id : kZeroUuid;
  body["ok"] = false;
  body["error"] = Json{{"code", code},
                       {"message", sanitize_message(message)},
                       {"retryable", retryable}};
  if (run_id != nullptr && valid_uuid(*run_id)) {
    body["run_id"] = *run_id;
  }
  return body.dump() + "\n";
}

std::string ack_frame(const std::string &request_id, const std::string &run_id,
                      const char *status) {
  Json body;
  body["v"] = 1;
  body["type"] = "ACK";
  body["request_id"] = request_id;
  body["run_id"] = run_id;
  body["ok"] = true;
  body["status"] = status;
  return body.dump() + "\n";
}

std::string pong_frame(const std::string &request_id) {
  Json body;
  body["v"] = 1;
  body["type"] = "PONG";
  body["request_id"] = request_id;
  return body.dump() + "\n";
}

std::string hello_ack_frame(const std::string &request_id,
                            const std::string &session_id,
                            const std::string &qnx_version) {
  Json capabilities = Json::array();
  for (const char *capability : kCapabilities) {
    capabilities.push_back(capability);
  }
  Json body;
  body["v"] = 1;
  body["type"] = "HELLO_ACK";
  body["request_id"] = request_id;
  body["boot_id"] = g_boot_id;
  body["session_id"] = session_id;
  body["qnx_version"] = qnx_version;
  body["capabilities"] = capabilities;
  return body.dump() + "\n";
}

std::string events_end_frame(const std::string &request_id,
                             const std::string &run_id, int64_t next_cursor,
                             bool has_more) {
  Json body;
  body["v"] = 1;
  body["type"] = "EVENTS_END";
  body["request_id"] = request_id;
  body["run_id"] = run_id;
  body["next_cursor"] = next_cursor;
  body["has_more"] = has_more;
  return body.dump() + "\n";
}

/* ---------------------------------------------------------------------- */
/* files                                                                  */
/* ---------------------------------------------------------------------- */

std::string run_directory(const std::string &run_id) {
  return "runs/" + run_id;
}

std::string events_path(const std::string &run_id) {
  return run_directory(run_id) + "/events.ndjson";
}

std::string marker_path(const std::string &run_id) {
  return run_directory(run_id) + "/gateway-run";
}

std::string exit_marker_path(const std::string &run_id) {
  return run_directory(run_id) + "/gateway-exit";
}

std::string supervisor_log_path(const std::string &run_id) {
  return "runs/" + run_id + ".supervisor.log";
}

bool write_small_file_exclusive(const std::string &path, const std::string &text,
                                int *error_out) {
  const int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0644);
  if (fd < 0) {
    if (error_out != nullptr) {
      *error_out = errno;
    }
    return false;
  }
  const bool ok = write_all_fd(fd, text.data(), text.size());
  const int close_error = ::close(fd) == 0 ? 0 : errno;
  if (!ok) {
    if (error_out != nullptr) {
      *error_out = close_error != 0 ? close_error : EIO;
    }
    return false;
  }
  return true;
}

bool read_small_file(const std::string &path, std::string *out, int *error_out) {
  const int fd = ::open(path.c_str(), O_RDONLY);
  if (fd < 0) {
    if (error_out != nullptr) {
      *error_out = errno;
    }
    return false;
  }
  char buffer[kMaxMarkerBytes + 1];
  const ssize_t got = ::read(fd, buffer, sizeof buffer);
  (void)::close(fd);
  if (got < 0 || static_cast<std::size_t>(got) >= sizeof buffer) {
    if (error_out != nullptr) {
      *error_out = got < 0 ? errno : EFBIG;
    }
    return false;
  }
  out->assign(buffer, static_cast<std::size_t>(got));
  return true;
}

struct Marker {
  std::string run_id;
  std::string preset;
  std::string mode;
  std::string config_hash;
  pid_t pid = -1;
  int64_t started_us = 0;
};

std::vector<std::string> split_lines(const std::string &text) {
  std::vector<std::string> lines;
  std::size_t start = 0;
  for (std::size_t index = 0; index < text.size(); ++index) {
    if (text[index] == '\n') {
      lines.push_back(text.substr(start, index - start));
      start = index + 1;
    }
  }
  if (start != text.size()) {
    lines.push_back(text.substr(start));
  }
  return lines;
}

bool parse_decimal(const std::string &text, int64_t minimum, int64_t maximum,
                   int64_t *out) {
  if (text.empty() || text.size() > 19) {
    return false;
  }
  uint64_t value = 0;
  for (char character : text) {
    if (character < '0' || character > '9') {
      return false;
    }
    value = value * 10u + static_cast<uint64_t>(character - '0');
    if (value > static_cast<uint64_t>(maximum)) {
      return false;
    }
  }
  if (value < static_cast<uint64_t>(minimum)) {
    return false;
  }
  *out = static_cast<int64_t>(value);
  return true;
}

bool read_marker(const std::string &run_id, Marker *out) {
  std::string text;
  int error = 0;
  if (!read_small_file(marker_path(run_id), &text, &error)) {
    return false;
  }
  const std::vector<std::string> lines = split_lines(text);
  /* v1, run_id, preset, mode, config_hash, pid, started_us */
  if (lines.size() != 7 || lines[0] != "v1" || lines[1] != run_id) {
    return false;
  }
  const std::string &preset = lines[2];
  const std::string &mode = lines[3];
  if (!(preset == "baseline" && mode == "protected") &&
      !(preset == "baseline-events" &&
        (mode == "protected" || mode == "unprotected")) &&
      !(preset == "fusion-crash" &&
        (mode == "protected" || mode == "unprotected")) &&
      !(preset == "fusion-restart-exhaust" && mode == "protected") &&
      !(preset == "fusion-delay" &&
        (mode == "protected" || mode == "unprotected")) &&
      !(preset == "cpu-load" &&
        (mode == "protected" || mode == "unprotected")) &&
      !(preset == "sensor-fault" &&
        (mode == "protected" || mode == "unprotected"))) {
    return false;
  }
  if (!valid_sha256_hex(lines[4])) {
    return false;
  }
  const std::string expected_hash =
      preset == "baseline"
          ? kBaselineHash
          : preset == "baseline-events"
                ? (mode == "protected" ? kBaselineHash
                                       : kBaselineEventsHashUnprotected)
                : preset == "fusion-crash"
                      ? (mode == "protected" ? kCrashHashProtected
                                             : kCrashHashUnprotected)
                      : preset == "fusion-restart-exhaust"
                            ? kExhaustHashProtected
                      : preset == "cpu-load"
                            ? (mode == "protected" ? kCpuLoadHashProtected
                                                   : kCpuLoadHashUnprotected)
                      : preset == "sensor-fault"
                            ? (mode == "protected"
                                   ? kSensorFaultHashProtected
                                   : kSensorFaultHashUnprotected)
                            : (mode == "protected" ? kDelayHashProtected
                                                   : kDelayHashUnprotected);
  if (lines[4] != expected_hash) {
    return false;
  }
  int64_t pid = 0;
  int64_t started_us = 0;
  if (!parse_decimal(lines[5], 1, 0x7fffffff, &pid) ||
      !parse_decimal(lines[6], 0, 0x7fffffffffffffffLL, &started_us)) {
    return false;
  }
  out->run_id = run_id;
  out->preset = preset;
  out->mode = mode;
  out->config_hash = lines[4];
  out->pid = static_cast<pid_t>(pid);
  out->started_us = started_us;
  return true;
}

bool read_exit_marker(const std::string &run_id, int *exit_code) {
  std::string text;
  if (!read_small_file(exit_marker_path(run_id), &text, nullptr)) {
    return false;
  }
  const std::vector<std::string> lines = split_lines(text);
  if (lines.size() != 3 || lines[0] != "v1" || lines[1] != run_id) {
    return false;
  }
  int64_t code = 0;
  if (!parse_decimal(lines[2], 0, 255, &code)) {
    return false;
  }
  *exit_code = static_cast<int>(code);
  return true;
}

bool ensure_runs_directory() {
  if (::mkdir("runs", 0755) == 0 || errno == EEXIST) {
    return true;
  }
  return false;
}

int64_t file_size_of(int fd) {
  struct stat info;
  if (::fstat(fd, &info) != 0) {
    return -1;
  }
  if (!S_ISREG(info.st_mode)) {
    return -1;
  }
  if (info.st_size < 0 ||
      static_cast<uint64_t>(info.st_size) > kMaxEventFileBytes) {
    return -1;
  }
  return static_cast<int64_t>(info.st_size);
}

/* Offset just after the last complete (LF-terminated) line. */
int64_t complete_end_of(int fd, int64_t size) {
  if (size <= 0) {
    return 0;
  }
  char buffer[4096];
  int64_t cursor = size;
  while (cursor > 0) {
    const int64_t chunk = cursor >= static_cast<int64_t>(sizeof buffer)
                              ? static_cast<int64_t>(sizeof buffer)
                              : cursor;
    const int64_t start = cursor - chunk;
    const ssize_t got = ::pread(fd, buffer, static_cast<std::size_t>(chunk), start);
    if (got <= 0) {
      return 0;
    }
    for (int64_t index = got - 1; index >= 0; --index) {
      if (buffer[index] == '\n') {
        return start + index + 1;
      }
    }
    cursor = start;
  }
  return 0;
}

/* Reads one LF-terminated line starting at offset.  Returns 1 complete,
 * 0 no complete line, -1 read error, -2 oversized line. */
int read_line_at(int fd, int64_t offset, int64_t size, std::string *line) {
  line->clear();
  line->reserve(512);
  char buffer[4096];
  int64_t cursor = offset;
  while (cursor < size) {
    const int64_t remaining = size - cursor;
    const std::size_t chunk =
        remaining >= static_cast<int64_t>(sizeof buffer)
            ? sizeof buffer
            : static_cast<std::size_t>(remaining);
    const ssize_t got = ::pread(fd, buffer, chunk, cursor);
    if (got < 0) {
      if (errno == EINTR) {
        continue;
      }
      return -1;
    }
    if (got == 0) {
      return 0;
    }
    for (ssize_t index = 0; index < got; ++index) {
      line->push_back(buffer[index]);
      if (buffer[index] == '\n') {
        return 1;
      }
      if (line->size() > kMaxFrameBytes) {
        return -2;
      }
    }
    cursor += got;
  }
  return 0;
}

/* Last complete line of a file; used to prove the terminal RUN_END marker. */
bool last_complete_line(int fd, int64_t size, std::string *line) {
  const int64_t end = complete_end_of(fd, size);
  if (end == 0) {
    return false;
  }
  /* Find the start of the line that ends at end. */
  char buffer[4096];
  int64_t cursor = end - 1; /* points at the final LF */
  int64_t start = 0;
  bool found = false;
  while (cursor > 0) {
    const int64_t chunk = cursor >= static_cast<int64_t>(sizeof buffer)
                              ? static_cast<int64_t>(sizeof buffer)
                              : cursor;
    const int64_t chunk_start = cursor - chunk;
    const ssize_t got =
        ::pread(fd, buffer, static_cast<std::size_t>(chunk), chunk_start);
    if (got <= 0) {
      return false;
    }
    for (int64_t index = got - 1; index >= 0; --index) {
      if (buffer[index] == '\n') {
        start = chunk_start + index + 1;
        found = true;
        break;
      }
    }
    if (found) {
      break;
    }
    cursor = chunk_start;
  }
  return read_line_at(fd, start, end, line) == 1;
}

/* ---------------------------------------------------------------------- */
/* run registry                                                           */
/* ---------------------------------------------------------------------- */

struct RunRecord {
  std::string run_id;
  std::string preset;
  std::string mode;
  std::string config_hash;
  std::string original_request_id;
  std::string original_ack;
  pid_t pid = -1;
  bool owned = false;
  bool terminal = false;
  bool stop_requested = false;
  int exit_code = 0;
  int64_t started_us = 0;
};

std::vector<RunRecord> g_runs;

RunRecord *find_run(const std::string &run_id) {
  for (RunRecord &record : g_runs) {
    if (record.run_id == run_id) {
      return &record;
    }
  }
  return nullptr;
}

void remember_run(const RunRecord &record) {
  if (g_runs.size() >= kMaxRuns) {
    g_runs.erase(g_runs.begin());
  }
  g_runs.push_back(record);
}

int normalized_exit_code(int wait_status) {
  if (WIFEXITED(wait_status)) {
    return WEXITSTATUS(wait_status);
  }
  if (WIFSIGNALED(wait_status)) {
    return 128 + WTERMSIG(wait_status);
  }
  return 255;
}

const char *status_from_exit_code(int exit_code) {
  if (exit_code == 0) {
    return "COMPLETED";
  }
  if (exit_code == 2) {
    return "ABORTED";
  }
  return "ERROR";
}

/* Reads the terminal RUN_END status when the events file is complete. */
const char *status_from_events(const std::string &run_id) {
  const int fd = ::open(events_path(run_id).c_str(), O_RDONLY);
  if (fd < 0) {
    return nullptr;
  }
  const int64_t size = file_size_of(fd);
  std::string line;
  const bool have = size >= 0 && last_complete_line(fd, size, &line);
  (void)::close(fd);
  if (!have) {
    return nullptr;
  }
  rl::contract::ParsedJson parsed;
  std::string error;
  if (!rl::contract::parse_frame(line, parsed, error)) {
    return nullptr;
  }
  const Json &event = parsed.value;
  const auto kind = event.find("kind");
  if (kind == event.end() || !kind->is_string() ||
      kind->get<std::string>() != "RUN_END") {
    return nullptr;
  }
  const auto data = event.find("data");
  if (data == event.end() || !data->is_object()) {
    return nullptr;
  }
  const auto status = data->find("status");
  if (status == data->end() || !status->is_string()) {
    return nullptr;
  }
  const std::string value = status->get<std::string>();
  if (value == "COMPLETED") {
    return "COMPLETED";
  }
  if (value == "ABORTED") {
    return "ABORTED";
  }
  return "ERROR";
}

/* Reaps the exact child this gateway spawned and writes the exit marker. */
void service_run(RunRecord &record) {
  if (!record.owned || record.terminal) {
    return;
  }
  int wait_status = 0;
  const pid_t reaped = ::waitpid(record.pid, &wait_status, WNOHANG);
  if (reaped == 0) {
    return;
  }
  record.terminal = true;
  if (reaped < 0) {
    record.exit_code = 255;
  } else {
    record.exit_code = normalized_exit_code(wait_status);
  }
  const std::string text = format("v1\n%s\n%d\n", record.run_id.c_str(),
                                  record.exit_code);
  int error = 0;
  (void)write_small_file_exclusive(exit_marker_path(record.run_id), text,
                                   &error);
}

void service_all_runs() {
  for (RunRecord &record : g_runs) {
    service_run(record);
  }
}

bool record_terminal(RunRecord &record) {
  service_run(record);
  if (record.terminal) {
    return true;
  }
  if (!record.owned) {
    int exit_code = 0;
    if (read_exit_marker(record.run_id, &exit_code)) {
      record.exit_code = exit_code;
      record.terminal = true;
      return true;
    }
    /* A completed events file is authoritative even if the supervisor PID was
     * reused by an unrelated process after the owning Gateway died. */
    const char *from_events = status_from_events(record.run_id);
    if (from_events != nullptr) {
      record.exit_code = std::strcmp(from_events, "COMPLETED") == 0 ? 0 : 2;
      record.terminal = true;
      return true;
    }
    if (!process_alive(record.pid)) {
      record.exit_code = 255;
      record.terminal = true;
      return true;
    }
  }
  return false;
}

const char *record_status(RunRecord &record) {
  if (!record_terminal(record)) {
    return "RUNNING";
  }
  if (record.owned) {
    const char *from_events = status_from_events(record.run_id);
    if (from_events != nullptr) {
      return from_events;
    }
    return status_from_exit_code(record.exit_code);
  }
  const char *from_events = status_from_events(record.run_id);
  if (from_events != nullptr) {
    return from_events;
  }
  return status_from_exit_code(record.exit_code);
}

/* Loads an adopted record (a run registered by an earlier Gateway session). */
bool adopt_run(const std::string &run_id, RunRecord *out) {
  Marker marker;
  if (!read_marker(run_id, &marker)) {
    return false;
  }
  RunRecord record;
  record.run_id = run_id;
  record.preset = marker.preset;
  record.mode = marker.mode;
  record.config_hash = marker.config_hash;
  record.pid = marker.pid;
  record.started_us = marker.started_us;
  record.owned = false;
  remember_run(record);
  *out = record;
  return true;
}

RunRecord *lookup_run(const std::string &run_id) {
  RunRecord *record = find_run(run_id);
  if (record != nullptr) {
    return record;
  }
  if (!valid_uuid(run_id)) {
    return nullptr;
  }
  RunRecord adopted;
  if (adopt_run(run_id, &adopted)) {
    return find_run(run_id);
  }
  return nullptr;
}

/* Discovers a live run registered by an earlier Gateway session.  Bounded by
 * kMaxDirectoryEntries; only canonical UUID directories are considered. */
bool discover_live_run(RunRecord *out) {
  DIR *directory = ::opendir("runs");
  if (directory == nullptr) {
    return false;
  }
  std::size_t seen = 0;
  bool found = false;
  while (struct dirent *entry = ::readdir(directory)) {
    if (++seen > kMaxDirectoryEntries) {
      break;
    }
    const std::string name = entry->d_name;
    if (!valid_uuid(name) || find_run(name) != nullptr) {
      continue;
    }
    int exit_code = 0;
    if (read_exit_marker(name, &exit_code) || status_from_events(name) != nullptr) {
      continue;
    }
    Marker marker;
    if (!read_marker(name, &marker) || !process_alive(marker.pid)) {
      continue;
    }
    RunRecord record;
    record.run_id = name;
    record.preset = marker.preset;
    record.mode = marker.mode;
    record.config_hash = marker.config_hash;
    record.pid = marker.pid;
    record.started_us = marker.started_us;
    record.owned = false;
    remember_run(record);
    *out = record;
    found = true;
    break;
  }
  (void)::closedir(directory);
  return found;
}

bool any_active_run(RunRecord *out) {
  for (RunRecord &record : g_runs) {
    if (!record_terminal(record)) {
      *out = record;
      return true;
    }
  }
  return discover_live_run(out);
}

/* ---------------------------------------------------------------------- */
/* supervisor spawn                                                       */
/* ---------------------------------------------------------------------- */

struct SpawnResult {
  bool ok = false;
  pid_t pid = -1;
  std::string error_code;
  std::string detail;
};

SpawnResult spawn_supervisor(const std::string &run_id,
                             const std::string &preset,
                             const std::string &mode, int session_fd) {
  SpawnResult result;
  if (!ensure_runs_directory()) {
    result.error_code = "INTERNAL";
    result.detail = "runs directory is not writable";
    return result;
  }
  const std::string log_path = supervisor_log_path(run_id);
  const int log_fd = ::open(log_path.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0644);
  if (log_fd < 0) {
    result.error_code = errno == EEXIST ? "RUN_EXISTS" : "SPAWN_FAILED";
    result.detail = format("supervisor log open failed errno=%d", errno);
    return result;
  }

  posix_spawn_file_actions_t actions;
  posix_spawnattr_t attributes;
  bool actions_ready = false;
  bool attributes_ready = false;
  int error = ::posix_spawn_file_actions_init(&actions);
  if (error == 0) {
    actions_ready = true;
    error = ::posix_spawnattr_init(&attributes);
    if (error == 0) {
      attributes_ready = true;
    }
  }
  if (!actions_ready || !attributes_ready) {
    if (actions_ready) {
      (void)::posix_spawn_file_actions_destroy(&actions);
    }
    if (attributes_ready) {
      (void)::posix_spawnattr_destroy(&attributes);
    }
    (void)::close(log_fd);
    result.error_code = "INTERNAL";
    result.detail = "posix_spawn setup failed";
    return result;
  }

  bool actions_ok =
      ::posix_spawn_file_actions_addopen(&actions, 0, "/dev/null", O_RDONLY,
                                         0) == 0 &&
      ::posix_spawn_file_actions_adddup2(&actions, log_fd, 1) == 0 &&
      ::posix_spawn_file_actions_adddup2(&actions, log_fd, 2) == 0;
  if (log_fd > 2) {
    actions_ok = actions_ok &&
                 ::posix_spawn_file_actions_addclose(&actions, log_fd) == 0;
  }
  if (session_fd >= 3) {
    actions_ok = actions_ok &&
                 ::posix_spawn_file_actions_addclose(&actions, session_fd) == 0;
  }
  if (g_listener_fd >= 3 && g_listener_fd != session_fd) {
    actions_ok = actions_ok &&
                 ::posix_spawn_file_actions_addclose(&actions, g_listener_fd) == 0;
  }
  if (!actions_ok) {
    (void)::posix_spawn_file_actions_destroy(&actions);
    (void)::posix_spawnattr_destroy(&attributes);
    (void)::close(log_fd);
    result.error_code = "INTERNAL";
    result.detail = "posix_spawn file actions failed";
    return result;
  }

  short flags = POSIX_SPAWN_SETPGROUP;
  int attr_error = ::posix_spawnattr_setflags(&attributes, flags);
#if defined(POSIX_SPAWN_SETSID)
  if (attr_error == 0) {
    /* Prefer a fresh session; QNX build/runtime pairs differ on whether the
       session flag is accepted, so fall back to a new process group. */
    if (::posix_spawnattr_setflags(&attributes, POSIX_SPAWN_SETSID) == 0) {
      flags = POSIX_SPAWN_SETSID;
    } else {
      (void)::posix_spawnattr_destroy(&attributes);
      if (::posix_spawnattr_init(&attributes) == 0) {
        attr_error = ::posix_spawnattr_setflags(&attributes, flags);
      } else {
        attr_error = EINVAL;
      }
    }
  }
#endif
  if (attr_error != 0) {
    (void)::posix_spawn_file_actions_destroy(&actions);
    (void)::posix_spawnattr_destroy(&attributes);
    (void)::close(log_fd);
    std::fprintf(stderr, "rl-gateway: spawn attributes errno=%d\n", attr_error);
    result.error_code = "INTERNAL";
    result.detail = format("posix_spawn attributes failed errno=%d", attr_error);
    return result;
  }

  const std::string run_id_copy = run_id;
  const std::string preset_copy = preset;
  const std::string mode_copy = mode;
  std::vector<std::string> argument_storage;
  argument_storage.push_back("./rl-supervisor");
  argument_storage.push_back("--preset");
  argument_storage.push_back(preset_copy);
  if (preset_copy == "fusion-crash" || preset_copy == "fusion-delay" ||
      preset_copy == "baseline-events" ||
      preset_copy == "fusion-restart-exhaust" ||
      preset_copy == "cpu-load" || preset_copy == "sensor-fault") {
    argument_storage.push_back("--mode");
    argument_storage.push_back(mode_copy);
  }
  argument_storage.push_back("--run-id");
  argument_storage.push_back(run_id_copy);
  std::vector<char *> arguments;
  for (std::string &argument : argument_storage) {
    arguments.push_back(&argument[0]);
  }
  arguments.push_back(nullptr);

  std::vector<std::string> environment_storage;
  for (char **entry = environ; entry != nullptr && *entry != nullptr; ++entry) {
    if (std::strncmp(*entry, "RL_EXPERIMENT_MODE=", 19) == 0) {
      continue;
    }
    environment_storage.emplace_back(*entry);
  }
  if (preset_copy == "fusion-crash" || preset_copy == "fusion-delay" ||
      preset_copy == "baseline-events" ||
      preset_copy == "fusion-restart-exhaust" ||
      preset_copy == "cpu-load" || preset_copy == "sensor-fault") {
    environment_storage.emplace_back("RL_EXPERIMENT_MODE=1");
  }
  std::vector<char *> environment;
  for (std::string &entry : environment_storage) {
    environment.push_back(&entry[0]);
  }
  environment.push_back(nullptr);

  pid_t pid = -1;
  error = ::posix_spawn(&pid, "./rl-supervisor", &actions, &attributes,
                        arguments.data(), environment.data());
  (void)::posix_spawn_file_actions_destroy(&actions);
  (void)::posix_spawnattr_destroy(&attributes);
  (void)::close(log_fd);
  if (error != 0) {
    result.error_code = "SPAWN_FAILED";
    result.detail = format("posix_spawn failed errno=%d", error);
    return result;
  }

  if (preset_copy == "baseline") {
    const std::string directory = run_directory(run_id);
    if (::mkdir(directory.c_str(), 0755) != 0 && errno != EEXIST) {
      (void)::kill(pid, SIGTERM);
      int ignored = 0;
      (void)::waitpid(pid, &ignored, 0);
      result.error_code = "INTERNAL";
      result.detail = format("baseline run directory failed errno=%d", errno);
      return result;
    }
  } else {
    const std::string directory = run_directory(run_id);
    bool created = false;
    for (int waited = 0; waited < kRunDirWaitMs; waited += 10) {
      struct stat info;
      if (::stat(directory.c_str(), &info) == 0 && S_ISDIR(info.st_mode)) {
        created = true;
        break;
      }
      struct timespec pause;
      pause.tv_sec = 0;
      pause.tv_nsec = 10000000L;
      while (::nanosleep(&pause, &pause) != 0 && errno == EINTR) {
      }
    }
    if (!created) {
      (void)::kill(pid, SIGTERM);
      int ignored = 0;
      (void)::waitpid(pid, &ignored, 0);
      result.error_code = "SPAWN_FAILED";
      result.detail = "supervisor did not create the run directory";
      return result;
    }
  }

  const std::string marker =
      format("v1\n%s\n%s\n%s\n%s\n%d\n%lld\n", run_id.c_str(), preset.c_str(),
             mode.c_str(),
             preset == "baseline" ? kBaselineHash
             : preset == "baseline-events"
                   ? (mode == "protected" ? kBaselineHash
                                          : kBaselineEventsHashUnprotected)
             : preset == "fusion-crash"
                   ? (mode == "protected" ? kCrashHashProtected
                                          : kCrashHashUnprotected)
             : preset == "fusion-restart-exhaust"
                   ? kExhaustHashProtected
             : preset == "cpu-load"
                   ? (mode == "protected" ? kCpuLoadHashProtected
                                          : kCpuLoadHashUnprotected)
             : preset == "sensor-fault"
                   ? (mode == "protected" ? kSensorFaultHashProtected
                                          : kSensorFaultHashUnprotected)
                   : (mode == "protected" ? kDelayHashProtected
                                          : kDelayHashUnprotected),
             static_cast<int>(pid),
             static_cast<long long>(rl::monotonic_ns() / 1000));
  int marker_error = 0;
  if (!write_small_file_exclusive(marker_path(run_id), marker, &marker_error)) {
    (void)::kill(pid, SIGTERM);
    for (int waited = 0; waited < 2000; waited += 20) {
      int status = 0;
      if (::waitpid(pid, &status, WNOHANG) == pid) {
        break;
      }
      struct timespec pause;
      pause.tv_sec = 0;
      pause.tv_nsec = 20000000L;
      (void)::nanosleep(&pause, nullptr);
    }
    (void)::kill(pid, SIGKILL);
    (void)::waitpid(pid, nullptr, 0);
    result.error_code = marker_error == EEXIST ? "RUN_EXISTS" : "INTERNAL";
    result.detail = format("gateway marker failed errno=%d", marker_error);
    return result;
  }

  result.ok = true;
  result.pid = pid;
  return result;
}

/* ---------------------------------------------------------------------- */
/* session                                                                */
/* ---------------------------------------------------------------------- */

struct CacheEntry {
  bool used = false;
  std::string request_id;
  std::string digest;
  std::string response;
  bool repeatable = false; /* GET_EVENTS: re-execute instead of replay */
};

struct Session {
  int fd = -1;        /* client input */
  int output_fd = -1; /* client output (fd 1 for stdio, else the socket) */
  bool is_stdio = false;
  bool authenticated = false;
  std::string id;
  std::string input;
  CacheEntry cache[kMaxCacheEntries];
  std::size_t cache_cursor = 0;
  bool failed = false;
};

bool send_frame(Session *session, const std::string &frame) {
  if (session->failed) {
    return false;
  }
  if (!write_all_fd(session->output_fd, frame.data(), frame.size())) {
    session->failed = true;
    return false;
  }
  return true;
}

bool send_error_and_maybe_close(Session *session, bool close_after,
                                const std::string &request_id, const char *code,
                                const std::string &message, bool retryable,
                                const std::string *run_id) {
  (void)send_frame(session,
                   error_frame(request_id, code, message, retryable, run_id));
  if (close_after) {
    session->failed = true;
  }
  return !session->failed;
}

CacheEntry *cache_find(Session *session, const std::string &request_id) {
  for (CacheEntry &entry : session->cache) {
    if (entry.used && entry.request_id == request_id) {
      return &entry;
    }
  }
  return nullptr;
}

void cache_store(Session *session, const std::string &request_id,
                 const std::string &digest, const std::string &response,
                 bool repeatable) {
  CacheEntry *entry = cache_find(session, request_id);
  if (entry == nullptr) {
    entry = &session->cache[session->cache_cursor];
    session->cache_cursor = (session->cache_cursor + 1) % kMaxCacheEntries;
    entry->used = true;
    entry->request_id = request_id;
  }
  entry->digest = digest;
  entry->response =
      response.size() <= kMaxCachedResponse ? response : std::string();
  entry->repeatable = repeatable;
}

/* ---------------------------------------------------------------------- */
/* command handlers                                                       */
/* ---------------------------------------------------------------------- */

const char *preset_for_config(const Json &config, const std::string &hash,
                              std::string *mode_out) {
  const auto name = config.find("name");
  if (name == config.end() || !name->is_string()) {
    return nullptr;
  }
  const std::string &value = name->get<std::string>();
  if (value == "baseline") {
    if (hash == kBaselineHash) {
      *mode_out = "protected";
      return "baseline-events";
    }
    if (hash == kBaselineEventsHashUnprotected) {
      *mode_out = "unprotected";
      return "baseline-events";
    }
    return nullptr;
  }
  if (value == "fusion-restart-exhaust") {
    if (hash == kExhaustHashProtected) {
      *mode_out = "protected";
      return "fusion-restart-exhaust";
    }
    return nullptr;
  }
  if (value == "fusion-crash") {
    if (hash == kCrashHashProtected) {
      *mode_out = "protected";
      return "fusion-crash";
    }
    if (hash == kCrashHashUnprotected) {
      *mode_out = "unprotected";
      return "fusion-crash";
    }
    return nullptr;
  }
  if (value == "fusion-delay") {
    if (hash == kDelayHashProtected) {
      *mode_out = "protected";
      return "fusion-delay";
    }
    if (hash == kDelayHashUnprotected) {
      *mode_out = "unprotected";
      return "fusion-delay";
    }
    return nullptr;
  }
  if (value == "cpu-load") {
    if (hash == kCpuLoadHashProtected) {
      *mode_out = "protected";
      return "cpu-load";
    }
    if (hash == kCpuLoadHashUnprotected) {
      *mode_out = "unprotected";
      return "cpu-load";
    }
    return nullptr;
  }
  if (value == "sensor-fault") {
    if (hash == kSensorFaultHashProtected) {
      *mode_out = "protected";
      return "sensor-fault";
    }
    if (hash == kSensorFaultHashUnprotected) {
      *mode_out = "unprotected";
      return "sensor-fault";
    }
    return nullptr;
  }
  return nullptr;
}

bool handle_hello(Session *session, const Json &message) {
  const std::string request_id = message["request_id"].get<std::string>();
  const std::string token = message["token"].get<std::string>();
  if (!constant_time_equal(token, session_token())) {
    (void)send_error_and_maybe_close(session, true, request_id, "UNAUTHORIZED",
                                     "token rejected", false, nullptr);
    return false;
  }
  if (!session->authenticated) {
    session->authenticated = true;
    session->id = make_uuid();
  }
  return send_frame(session,
                    hello_ack_frame(request_id, session->id, qnx_version_string()));
}

bool handle_start_run(Session *session, const Json &message,
                      const std::string &request_id) {
  const std::string run_id = message["run_id"].get<std::string>();
  const Json &payload = message["payload"];
  const std::string config_hash = payload["config_hash"].get<std::string>();
  const Json &config = payload["config"];

  RunRecord *existing = lookup_run(run_id);
  if (existing != nullptr) {
    if (existing->config_hash == config_hash) {
      if (!existing->original_ack.empty()) {
        return send_frame(session, existing->original_ack);
      }
      return send_frame(session, ack_frame(request_id, run_id,
                                           record_status(*existing)));
    }
    return send_error_and_maybe_close(
        session, false, request_id, "CONFLICT",
        "run_id was already used with a different payload", false, &run_id);
  }

  if (::getenv("RL_EXPERIMENT_MODE") == nullptr ||
      std::strcmp(::getenv("RL_EXPERIMENT_MODE"), "1") != 0) {
    return send_error_and_maybe_close(
        session, false, request_id, "EXPERIMENT_MODE_REQUIRED",
        "RL_EXPERIMENT_MODE=1 is required to start a run", false, &run_id);
  }

  RunRecord active;
  if (any_active_run(&active)) {
    return send_error_and_maybe_close(session, false, request_id, "BUSY",
                                      "another run is active", true, &run_id);
  }

  std::string mode;
  const char *preset = preset_for_config(config, config_hash, &mode);
  if (preset == nullptr) {
    return send_error_and_maybe_close(
        session, false, request_id, "VALIDATION_ERROR",
        "config does not match a compiled supervisor preset", false, &run_id);
  }

  const SpawnResult spawn =
      spawn_supervisor(run_id, preset, mode, session->fd);
  if (!spawn.ok) {
    return send_error_and_maybe_close(session, false, request_id,
                                      spawn.error_code.c_str(), spawn.detail,
                                      false, &run_id);
  }

  RunRecord record;
  record.run_id = run_id;
  record.preset = preset;
  record.mode = mode;
  record.config_hash = config_hash;
  record.original_request_id = request_id;
  record.pid = spawn.pid;
  record.owned = true;
  record.started_us = rl::monotonic_ns() / 1000;
  record.original_ack = ack_frame(request_id, run_id, "RUNNING");
  remember_run(record);
  service_run(g_runs.back());
  const char *status = record_status(g_runs.back());
  const std::string ack = ack_frame(request_id, run_id, status);
  g_runs.back().original_ack = ack;
  return send_frame(session, ack);
}

bool handle_get_status(Session *session, const Json &message,
                       const std::string &request_id) {
  const std::string run_id = message["run_id"].get<std::string>();
  RunRecord *record = lookup_run(run_id);
  if (record == nullptr) {
    return send_error_and_maybe_close(session, false, request_id, "NOT_FOUND",
                                      "run is not registered", false, &run_id);
  }
  const char *status = record_status(*record);
  return send_frame(session, ack_frame(request_id, run_id, status));
}

bool handle_stop_run(Session *session, const Json &message,
                     const std::string &request_id) {
  const std::string run_id = message["run_id"].get<std::string>();
  RunRecord *record = lookup_run(run_id);
  if (record == nullptr) {
    return send_error_and_maybe_close(session, false, request_id, "NOT_FOUND",
                                      "run is not registered", false, &run_id);
  }
  if (record_terminal(*record)) {
    return send_frame(session, ack_frame(request_id, run_id,
                                         record_status(*record)));
  }
  if (!record->owned) {
    return send_error_and_maybe_close(
        session, false, request_id, "NOT_OWNER",
        "run was started by a different gateway session", false, &run_id);
  }
  if (!record->stop_requested) {
    if (::kill(record->pid, SIGTERM) != 0 && errno != ESRCH) {
      return send_error_and_maybe_close(
          session, false, request_id, "SIGNAL_FAILED",
          format("supervisor signal failed errno=%d", errno), false, &run_id);
    }
    record->stop_requested = true;
  }
  return send_frame(session, ack_frame(request_id, run_id, "RUNNING"));
}

bool handle_get_events(Session *session, const Json &message,
                       const std::string &request_id) {
  const std::string run_id = message["run_id"].get<std::string>();
  const Json &payload = message["payload"];
  const int64_t cursor = payload["cursor"].get<int64_t>();
  int64_t limit = payload["limit"].get<int64_t>();
  if (limit > static_cast<int64_t>(kMaxBatchEvents)) {
    limit = static_cast<int64_t>(kMaxBatchEvents);
  }

  RunRecord *record = lookup_run(run_id);
  if (record == nullptr) {
    return send_error_and_maybe_close(session, false, request_id, "NOT_FOUND",
                                      "run is not registered", false, &run_id);
  }
  const bool terminal = record_terminal(*record);
  const std::string path = events_path(run_id);
  const int fd = ::open(path.c_str(), O_RDONLY);
  if (fd < 0) {
    if (record->preset == "baseline") {
      return send_error_and_maybe_close(
          session, false, request_id, "EVENTS_UNAVAILABLE",
          "baseline runs do not produce an event stream", false, &run_id);
    }
    if (terminal) {
      return send_error_and_maybe_close(
          session, false, request_id, "EVIDENCE_INCOMPLETE",
          "run ended without a readable events file", false, &run_id);
    }
    if (cursor != 0) {
      return send_error_and_maybe_close(session, false, request_id,
                                        "INVALID_CURSOR",
                                        "cursor is not a known event offset",
                                        false, &run_id);
    }
    return send_frame(session,
                      events_end_frame(request_id, run_id, 0, true));
  }

  const int64_t size = file_size_of(fd);
  if (size < 0) {
    (void)::close(fd);
    return send_error_and_maybe_close(session, false, request_id,
                                      "INVALID_EVIDENCE",
                                      "events file is not a bounded regular file",
                                      false, &run_id);
  }
  const int64_t complete_end = complete_end_of(fd, size);
  bool cursor_ok = cursor >= 0 && cursor <= complete_end;
  if (cursor_ok && cursor > 0) {
    char previous = 0;
    if (::pread(fd, &previous, 1, cursor - 1) != 1 || previous != '\n') {
      cursor_ok = false;
    }
  }
  if (!cursor_ok) {
    (void)::close(fd);
    return send_error_and_maybe_close(session, false, request_id,
                                      "INVALID_CURSOR",
                                      "cursor is not a whole-line event offset",
                                      false, &run_id);
  }

  std::string response;
  response.reserve(kMaxResponseBytes);
  std::size_t events = 0;
  int64_t offset = cursor;
  int64_t next_cursor = cursor;
  std::string line;
  while (offset < complete_end &&
         events < static_cast<std::size_t>(limit)) {
    const int line_result = read_line_at(fd, offset, complete_end, &line);
    if (line_result == -2) {
      (void)::close(fd);
      return send_error_and_maybe_close(
          session, false, request_id, "INVALID_EVIDENCE",
          "one event line exceeds the frame bound", false, &run_id);
    }
    if (line_result != 1) {
      break;
    }
    rl::contract::ParsedJson parsed;
    std::string error;
    if (!valid_utf8(line) || !rl::contract::parse_frame(line, parsed, error) ||
        !rl::contract::validate_event(parsed.value, error)) {
      (void)::close(fd);
      return send_error_and_maybe_close(
          session, false, request_id, "INVALID_EVIDENCE",
          "events file contains a frame that violates the frozen contract",
          false, &run_id);
    }
    const Json &event = parsed.value;
    const auto event_run = event.find("run_id");
    if (event_run == event.end() || !event_run->is_string() ||
        event_run->get<std::string>() != run_id) {
      (void)::close(fd);
      return send_error_and_maybe_close(session, false, request_id,
                                        "INVALID_EVIDENCE",
                                        "events file run_id mismatch", false,
                                        &run_id);
    }
    const int64_t after = offset + static_cast<int64_t>(line.size());
    std::string frame;
    frame.reserve(line.size() + 160);
    frame += "{\"v\":1,\"type\":\"EVENT\",\"request_id\":\"";
    frame += request_id;
    frame += "\",\"run_id\":\"";
    frame += run_id;
    frame += "\",\"cursor\":";
    frame += std::to_string(after);
    frame += ",\"event\":";
    frame.append(line.data(), line.size() - 1); /* drop only the LF */
    frame += "}\n";
    if (frame.size() > kMaxFrameBytes || frame.size() > kMaxResponseBytes) {
      if (events == 0) {
        (void)::close(fd);
        return send_error_and_maybe_close(
            session, false, request_id, "INVALID_EVIDENCE",
            "one event exceeds the frame bound", false, &run_id);
      }
      break;
    }
    if (!response.empty() &&
        response.size() + frame.size() > kMaxResponseBytes) {
      break;
    }
    response += frame;
    ++events;
    offset = after;
    next_cursor = after;
  }
  (void)::close(fd);

  bool more_available = next_cursor < complete_end;
  bool has_more = !terminal || more_available;
  if (terminal && !more_available) {
    const int check_fd = ::open(path.c_str(), O_RDONLY);
    bool complete = false;
    if (check_fd >= 0) {
      const int64_t check_size = file_size_of(check_fd);
      if (check_size >= 0 && check_size == complete_end) {
        std::string last;
        if (last_complete_line(check_fd, check_size, &last)) {
          rl::contract::ParsedJson parsed;
          std::string error;
          if (rl::contract::parse_frame(last, parsed, error)) {
            const auto kind = parsed.value.find("kind");
            complete = kind != parsed.value.end() && kind->is_string() &&
                       kind->get<std::string>() == "RUN_END";
          }
        }
      }
      (void)::close(check_fd);
    }
    if (!complete) {
      return send_error_and_maybe_close(
          session, false, request_id, "EVIDENCE_INCOMPLETE",
          "run ended without a complete terminal RUN_END record", false,
          &run_id);
    }
    has_more = false;
  }

  if (!send_frame(session, response)) {
    return false;
  }
  return send_frame(session, events_end_frame(request_id, run_id, next_cursor,
                                              has_more));
}

/* ---------------------------------------------------------------------- */
/* frame dispatch                                                         */
/* ---------------------------------------------------------------------- */

enum class Disposition { Continue, Close };

std::string string_field(const Json &message, const char *key) {
  const auto value = message.find(key);
  if (value == message.end() || !value->is_string()) {
    return std::string();
  }
  return value->get<std::string>();
}

Disposition handle_frame(Session *session, const std::string &wire) {
  if (!valid_utf8(wire)) {
    (void)send_error_and_maybe_close(session, false, kZeroUuid, "BAD_FRAME",
                                     "frame is not valid UTF-8", false,
                                     nullptr);
    return Disposition::Close;
  }
  rl::contract::ParsedJson parsed;
  std::string error;
  if (!rl::contract::parse_frame(wire, parsed, error)) {
    (void)send_error_and_maybe_close(session, false, kZeroUuid, "BAD_FRAME",
                                     "frame is not valid strict JSON", false,
                                     nullptr);
    return Disposition::Close;
  }
  const Json &message = parsed.value;
  const std::string type = string_field(message, "type");
  const std::string request_id = string_field(message, "request_id");
  if (type.empty()) {
    (void)send_error_and_maybe_close(session, false, request_id, "BAD_FRAME",
                                     "frame has no string type", false,
                                     nullptr);
    return Disposition::Close;
  }

  if (!rl::contract::validate_protocol_message(parsed, error)) {
    const bool unknown = error.find("unknown protocol type") != std::string::npos;
    (void)send_error_and_maybe_close(
        session, false, request_id, unknown ? "UNKNOWN_TYPE" : "VALIDATION_ERROR",
        error, false, nullptr);
    return unknown ? Disposition::Close : Disposition::Continue;
  }

  if (type == "HELLO") {
    if (!handle_hello(session, message)) {
      return Disposition::Close;
    }
    return Disposition::Continue;
  }

  if (type == "HELLO_ACK" || type == "ACK" || type == "PONG" ||
      type == "ERROR" || type == "EVENT" || type == "EVENTS_END") {
    (void)send_error_and_maybe_close(session, false, request_id,
                                     "INVALID_COMMAND",
                                     "server reply types are not commands", false,
                                     nullptr);
    return Disposition::Continue;
  }

  if (!session->authenticated) {
    (void)send_error_and_maybe_close(session, false, request_id,
                                     "HELLO_REQUIRED",
                                     "the first frame must be HELLO", false,
                                     nullptr);
    return Disposition::Close;
  }
  if (!valid_uuid(request_id)) {
    (void)send_error_and_maybe_close(session, false, request_id, "BAD_FRAME",
                                     "request_id is not a canonical UUID", false,
                                     nullptr);
    return Disposition::Close;
  }

  /* Same session + request_id must carry the same payload. */
  const std::string digest =
      rl::contract::sha256_hex(std::string_view(wire.data(), wire.size() - 1));
  if (CacheEntry *entry = cache_find(session, request_id)) {
    if (entry->digest != digest) {
      (void)send_error_and_maybe_close(
          session, false, request_id, "CONFLICT",
          "request_id was already used with a different payload", false,
          nullptr);
      return Disposition::Continue;
    }
    if (!entry->repeatable && !entry->response.empty()) {
      if (!send_frame(session, entry->response)) {
        return Disposition::Close;
      }
      return Disposition::Continue;
    }
  } else {
    /* Remember the payload before dispatch so the same request_id can never
     * be reused with a different body, even when the first body errors. */
    cache_store(session, request_id, digest, std::string(), true);
  }

  bool keep = true;
  if (type == "PING") {
    const std::string response = pong_frame(request_id);
    cache_store(session, request_id, digest, response, false);
    keep = send_frame(session, response);
  } else if (type == "START_RUN") {
    const std::string run_id = message["run_id"].get<std::string>();
    keep = handle_start_run(session, message, request_id);
    RunRecord *record = find_run(run_id);
    if (keep && record != nullptr && !record->original_ack.empty()) {
      /* START_RUN replay must be byte-identical, including request_id. */
      cache_store(session, request_id, digest, record->original_ack, false);
    }
  } else if (type == "GET_STATUS") {
    keep = handle_get_status(session, message, request_id);
    if (keep) {
      cache_store(session, request_id, digest, std::string(), true);
    }
  } else if (type == "STOP_RUN") {
    keep = handle_stop_run(session, message, request_id);
    if (keep) {
      cache_store(session, request_id, digest, std::string(), true);
    }
  } else if (type == "GET_EVENTS") {
    keep = handle_get_events(session, message, request_id);
    if (keep) {
      cache_store(session, request_id, digest, std::string(), true);
    }
  } else {
    keep = send_error_and_maybe_close(session, false, request_id,
                                      "INVALID_COMMAND",
                                      "command is not in the fixed whitelist",
                                      false, nullptr);
  }
  return keep ? Disposition::Continue : Disposition::Close;
}

Disposition process_input(Session *session) {
  for (;;) {
    const std::size_t newline = session->input.find('\n');
    if (newline == std::string::npos) {
      if (session->input.size() >= kMaxFrameBytes) {
        (void)send_error_and_maybe_close(
            session, false, kZeroUuid, "FRAME_TOO_LARGE",
            "frame exceeds 65536 bytes including LF", false, nullptr);
        return Disposition::Close;
      }
      return Disposition::Continue;
    }
    if (newline + 1 > kMaxFrameBytes) {
      (void)send_error_and_maybe_close(
          session, false, kZeroUuid, "FRAME_TOO_LARGE",
          "frame exceeds 65536 bytes including LF", false, nullptr);
      return Disposition::Close;
    }
    const std::string wire = session->input.substr(0, newline + 1);
    session->input.erase(0, newline + 1);
    if (handle_frame(session, wire) == Disposition::Close) {
      return Disposition::Close;
    }
  }
}

/* Reads available bytes once.  Returns false on EOF/error. */
bool read_client(Session *session) {
  char buffer[8192];
  for (;;) {
    const ssize_t got = ::read(session->fd, buffer, sizeof buffer);
    if (got > 0) {
      if (session->input.size() + static_cast<std::size_t>(got) >
          kMaxFrameBytes + sizeof buffer) {
        (void)send_error_and_maybe_close(
            session, false, kZeroUuid, "FRAME_TOO_LARGE",
            "frame exceeds 65536 bytes including LF", false, nullptr);
        return false;
      }
      session->input.append(buffer, static_cast<std::size_t>(got));
      if (process_input(session) == Disposition::Close) {
        return false;
      }
      continue;
    }
    if (got == 0) {
      return false;
    }
    if (errno == EINTR) {
      if (g_terminate) {
        return false;
      }
      continue;
    }
    if (errno == EAGAIN || errno == EWOULDBLOCK) {
      return true;
    }
    return false;
  }
}

/* ---------------------------------------------------------------------- */
/* startup                                                                */
/* ---------------------------------------------------------------------- */

bool is_hex_token(const std::string &token) {
  if (token.empty() || token.size() > kMaxTokenBytes) {
    return false;
  }
  for (char character : token) {
    if (!std::isxdigit(static_cast<unsigned char>(character))) {
      return false;
    }
  }
  return true;
}

bool read_token(std::string *token) {
  std::string value;
  for (;;) {
    char character = 0;
    const ssize_t got = ::read(STDIN_FILENO, &character, 1);
    if (got < 0 && errno == EINTR) {
      continue;
    }
    if (got <= 0) {
      secure_zero(&value);
      return false;
    }
    if (character == '\n') {
      break;
    }
    if (character == '\r') {
      secure_zero(&value);
      return false;
    }
    if (value.size() >= kMaxTokenBytes) {
      secure_zero(&value);
      return false;
    }
    value.push_back(character);
  }
  if (!is_hex_token(value)) {
    secure_zero(&value);
    return false;
  }
  *token = value;
  secure_zero(&value);
  return true;
}

bool resolve_release_directory(const char *argv0, std::string *directory) {
  char resolved[4096];
  const char *path = nullptr;
  if (argv0 != nullptr && std::strchr(argv0, '/') != nullptr &&
      ::realpath(argv0, resolved) != nullptr) {
    path = resolved;
  } else {
    const ssize_t length = ::readlink("/proc/self/exe", resolved, sizeof resolved - 1);
    if (length > 0) {
      resolved[length] = '\0';
      path = resolved;
    }
  }
  if (path == nullptr) {
    char cwd[4096];
    if (::getcwd(cwd, sizeof cwd) == nullptr) {
      return false;
    }
    *directory = cwd;
    return true;
  }
  std::string value(path);
  const std::size_t slash = value.find_last_of('/');
  if (slash == std::string::npos) {
    char cwd[4096];
    if (::getcwd(cwd, sizeof cwd) == nullptr) {
      return false;
    }
    *directory = cwd;
    return true;
  }
  *directory = slash == 0 ? "/" : value.substr(0, slash);
  return true;
}

std::string qnx_version_string() {
  struct utsname information;
  std::memset(&information, 0, sizeof information);
  if (::uname(&information) != 0) {
    return "QNX";
  }
  std::string value = format("%s %s %s", information.sysname,
                             information.release, information.version);
  if (value.size() > 240) {
    value.resize(240);
  }
  return sanitize_message(value);
}

bool parse_listen_argument(const std::string &value) {
  return value == "127.0.0.1:8765";
}

int listen_socket() {
  const int fd = ::socket(AF_INET, SOCK_STREAM, 0);
  if (fd < 0) {
    return -1;
  }
  int one = 1;
  (void)::setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
  struct sockaddr_in address;
  std::memset(&address, 0, sizeof address);
  address.sin_family = AF_INET;
  address.sin_port = htons(static_cast<uint16_t>(kGatewayPort));
  if (::inet_pton(AF_INET, "127.0.0.1", &address.sin_addr) != 1 ||
      ::bind(fd, reinterpret_cast<struct sockaddr *>(&address),
             sizeof address) != 0 ||
      ::listen(fd, 1) != 0) {
    (void)::close(fd);
    return -1;
  }
  return fd;
}

/* The TCP listener is tied to its launcher's stdio channel.  When the SSH
 * client disappears, the channel errors; exit without touching any run. */
bool launcher_channel_alive() {
  if (!g_listen_mode) {
    return true;
  }
  if (::getppid() != g_launcher_pid) {
    std::fprintf(stderr, "rl-gateway: launcher reparented %d->%d\n",
                 static_cast<int>(g_launcher_pid), static_cast<int>(::getppid()));
    return false;
  }
  struct pollfd descriptors[2];
  descriptors[0].fd = STDIN_FILENO;
  descriptors[0].events = POLLIN;
  descriptors[0].revents = 0;
  descriptors[1].fd = STDOUT_FILENO;
  descriptors[1].events = 0;
  descriptors[1].revents = 0;
  const int ready = ::poll(descriptors, 2, 0);
  if (ready < 0) {
    return errno == EINTR;
  }
  if (ready == 0) {
    return true;
  }
  if ((descriptors[1].revents & (POLLERR | POLLHUP | POLLNVAL)) ||
      (descriptors[0].revents & (POLLERR | POLLHUP | POLLNVAL))) {
    std::fprintf(stderr, "rl-gateway: launcher channel error in=%x out=%x\n",
                 static_cast<unsigned>(descriptors[0].revents),
                 static_cast<unsigned>(descriptors[1].revents));
    return false;
  }
  if (descriptors[0].revents & POLLIN) {
    char buffer[64];
    const ssize_t got = ::read(STDIN_FILENO, buffer, sizeof buffer);
    if (got == 0) {
      std::fprintf(stderr, "rl-gateway: launcher stdin EOF\n");
      return false; /* launcher closed its channel */
    }
    if (got < 0 && errno != EINTR && errno != EAGAIN) {
      return false;
    }
  }
  return true;
}

/* Runs one connected session.  Returns when the client disconnects. */
void run_session(int fd, bool is_stdio) {
  Session session;
  session.fd = fd;
  session.output_fd = is_stdio ? STDOUT_FILENO : fd;
  session.is_stdio = is_stdio;
  session.id = make_uuid();
  std::fprintf(stderr, "rl-gateway: session start pid=%d fd=%d\n",
               static_cast<int>(::getpid()), fd);

  for (;;) {
    if (g_terminate) {
      break;
    }
    if (!is_stdio && !launcher_channel_alive()) {
      break;
    }
    service_all_runs();
    struct pollfd descriptor;
    descriptor.fd = fd;
    descriptor.events = POLLIN;
    descriptor.revents = 0;
    const int ready = ::poll(&descriptor, 1, kPollSliceMs);
    if (ready < 0) {
      if (errno == EINTR) {
        continue;
      }
      break;
    }
    if (ready == 0) {
      continue;
    }
    if (descriptor.revents & (POLLIN | POLLHUP | POLLERR | POLLNVAL)) {
      if (!read_client(&session)) {
        break;
      }
    }
    if (session.failed) {
      break;
    }
  }
  std::fprintf(stderr, "rl-gateway: session end pid=%d\n",
               static_cast<int>(::getpid()));
}

} // namespace

int main(int argc, char **argv) {
  bool stdio_mode = false;
  bool listen_mode = false;
  if (argc == 2 && std::strcmp(argv[1], "--stdio") == 0) {
    stdio_mode = true;
  } else if (argc == 3 && std::strcmp(argv[1], "--listen") == 0 &&
             parse_listen_argument(argv[2])) {
    listen_mode = true;
  } else {
    std::fprintf(stderr,
                 "usage: rl-gateway --listen 127.0.0.1:8765 | --stdio\n");
    return kExitUsage;
  }

  std::string token;
  if (!read_token(&token)) {
    std::fprintf(stderr, "rl-gateway: invalid session token\n");
    return kExitUsage;
  }
  token_storage() = token;
  secure_zero(&token);
  std::fprintf(stderr, "rl-gateway: token accepted pid=%d\n", static_cast<int>(::getpid()));

  if (!resolve_release_directory(argc > 0 ? argv[0] : nullptr, &g_release_dir)) {
    std::fprintf(stderr, "rl-gateway: cannot resolve the release directory\n");
    return kExitFailure;
  }
  if (::chdir(g_release_dir.c_str()) != 0) {
    std::fprintf(stderr, "rl-gateway: cannot enter the release directory\n");
    return kExitFailure;
  }
  std::fprintf(stderr, "rl-gateway: release ready pid=%d mode=%s\n",
               static_cast<int>(::getpid()), stdio_mode ? "stdio" : "listen");
  g_boot_id = make_uuid();
  g_listen_mode = listen_mode;
  g_launcher_pid = ::getppid();
  install_signal_handlers();

  int result = kExitOk;
  if (stdio_mode) {
    set_stdio_hangup_policy();
    run_session(STDIN_FILENO, true);
  } else {
    (void)listen_mode;
    const int listener = listen_socket();
    g_listener_fd = listener;
    if (listener < 0) {
      std::fprintf(stderr, "rl-gateway: cannot bind 127.0.0.1:8765\n");
      result = kExitFailure;
    } else {
      while (!g_terminate) {
        service_all_runs();
        if (!launcher_channel_alive()) {
          break;
        }
        struct pollfd descriptor;
        descriptor.fd = listener;
        descriptor.events = POLLIN;
        descriptor.revents = 0;
        const int ready = ::poll(&descriptor, 1, kPollSliceMs);
        if (ready < 0) {
          if (errno == EINTR) {
            continue;
          }
          result = kExitFailure;
          break;
        }
        if (ready == 0) {
          continue;
        }
        const int client = ::accept(listener, nullptr, nullptr);
        if (client < 0) {
          if (errno == EINTR) {
            continue;
          }
          struct timespec pause;
          pause.tv_sec = 0;
          pause.tv_nsec = 10000000L;
          (void)::nanosleep(&pause, nullptr);
          continue;
        }
        run_session(client, false);
        (void)::close(client);
      }
      (void)::close(listener);
      g_listener_fd = -1;
    }
  }

  service_all_runs();
  secure_zero(&token_storage());
  return result;
}
