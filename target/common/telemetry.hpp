#pragma once

/*
 * T04/T05 fixed-size telemetry records and non-critical NDJSON transport.
 *
 * Critical cycle threads only fill a fixed-size TelemetryRecord and push it
 * into their own preallocated SPSC ring (8192 records).  A single non-critical
 * drain thread per producer encodes v1 event envelopes and writes framed
 * records to the collector pipe.  No malloc, JSON, file or network I/O ever
 * happens in a cycle thread.
 *
 * Framing: one 36-byte header + <=4096-byte envelope per frame.  A whole
 * frame is written with a single non-blocking write(); QNX PIPE_BUF is 5120,
 * so a frame is either delivered whole or rejected with EAGAIN.  The header
 * carries source/generation/seq and the producer's cumulative produced and
 * dropped counters so the supervisor collector never parses JSON.
 *
 * The supervisor collector is the only writer of runs/<run_id>/events.ndjson.
 * It multiplexes supervisor records and child pipes, closes a generation that
 * died without a SOURCE_SUMMARY (expected for the first Fusion generation)
 * via that generation's absence plus PROCESS_EXITED, and never invents data.
 */

#include "baseline.hpp"
#include "extended.hpp"
#include "timing.hpp"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <unistd.h>

#include <atomic>
#include <cstdarg>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace rl {
namespace telemetry {

inline constexpr uint32_t kRingCapacity = 8192;
inline constexpr uint32_t kRingMask = kRingCapacity - 1;
inline constexpr std::size_t kLineMax = 4096;
inline constexpr uint32_t kFrameMagic = 0x524c5447u; /* "RLTG" */
inline constexpr uint16_t kFrameVersion = 1;
inline constexpr std::size_t kFrameHeaderBytes = 36;
inline constexpr std::size_t kFrameMaxBytes = kFrameHeaderBytes + kLineMax;
inline constexpr std::size_t kMaxCollectorStreams = 8;
inline constexpr uint64_t kMaxRunFileBytes = 50ull * 1024ull * 1024ull;
inline constexpr const char* kEnvironmentId = "qnx-native-vm";
/*
 * Test-only bounded telemetry-loss injection.  RL_TEST_TELEMETRY_DROP=<n> on
 * the Control producer makes the drain thread fail the next n non-notice
 * writes exactly as a permanently full collector pipe would: the sequence
 * number is consumed, the existing dropped counter/notice/summary accounting
 * is used unchanged, and the raw log shows a real sequence gap.  The knob is
 * off unless set, accepts 1..kMaxTestDrop, affects only Control, and never
 * drops TELEMETRY_DROPPED/SOURCE_SUMMARY records.
 */
inline constexpr uint32_t kMaxTestDrop = 64;

enum class EventCode : uint16_t {
    RunStart = 1,
    RunEnd = 2,
    SourceSummary = 3,
    ProcessStarted = 4,
    ProcessExited = 5,
    Heartbeat = 6,
    HealthChanged = 7,
    FaultRequested = 8,
    FaultApplied = 9,
    FaultCleared = 10,
    IpcResult = 11,
    ControlCycle = 12,
    CycleSkipped = 13,
    FallbackEnter = 14,
    FallbackExit = 15,
    RecoveryStarted = 16,
    RecoveryStable = 17,
    RecoveryFailed = 18,
    TelemetryDropped = 19,
    CleanupResult = 20,
    CpuLoadSample = 21,
    SensorFaultState = 22,
};

enum class SourceCode : uint8_t {
    Sensor = 1,
    Fusion = 2,
    Control = 3,
    Supervisor = 4,
    Gateway = 5,
    Cpuload = 6,
};

enum class ServiceCode : uint8_t {
    Sensor = 1,
    Fusion = 2,
    Control = 3,
    Supervisor = 4,
    Cpuload = 5,
};

enum class SeverityCode : uint8_t { Info = 1, Warn = 2, Error = 3 };

enum class ServiceStateCode : uint8_t {
    Starting = 1,
    Running = 2,
    Exited = 3,
    Restarting = 4,
    LatchedFailed = 5,
};

enum class OutputModeCode : uint8_t { Normal = 1, Degraded = 2, Unavailable = 3 };

enum class RunStatusCode : uint8_t { Completed = 1, Aborted = 2, Error = 3 };

enum class FaultTypeCode : uint8_t {
    ProcessCrash = 1,
    IpcDelay = 2,
    CpuLoad = 3,
    SensorFault = 4,
};

enum class IpcResultCode : uint8_t {
    Ok = 1,
    Timeout = 2,
    Error = 3,
    PeerGone = 4,
    BadReply = 5,
    NoSample = 6,
    Stale = 7,
    WrongGeneration = 8,
    NoEndpoint = 9,
    LateReply = 10,
    DelayOverflow = 11,
    StaleTimestamp = 12,
    InvalidStatus = 13,
    ValueAnomaly = 14,
    DelayedUpdate = 15,
};

enum class ReasonCode : uint16_t {
    None = 0,
    Started = 1,
    HeartbeatOk = 2,
    HeartbeatMissed = 3,
    ProcessExit = 4,
    FaultScheduled = 5,
    FaultApplied = 6,
    RingFull = 7,
    TransportError = 8,
    EncodeError = 9,
    NoEndpoint = 10,
    PeerGone = 11,
    Timeout = 12,
    BadReply = 13,
    NoSample = 14,
    Stale = 15,
    WrongGeneration = 16,
    InvalidSample = 17,
    Recovered = 18,
    StableCycles3 = 19,
    RestartBackoff = 20,
    BudgetExhausted = 21,
    SpawnFailed = 22,
    ReadyFailed = 23,
    LateRelease = 24,
    ClockError = 25,
    SleepError = 26,
    Canceled = 27,
    Permission = 28,
    UnexpectedExit = 29,
    CleanupOk = 30,
    CleanupFailed = 31,
    ScheduledAt4000ms = 32,
    HoldExpired = 33,
    CpuLoadStarted = 34,
    CpuLoadStopped = 35,
    StaleTimestamp = 36,
    InvalidStatus = 37,
    ValueAnomaly = 38,
    DelayedUpdate = 39,
    RecoveredValid = 40,
};

inline const char* source_name(uint8_t source) {
    switch (static_cast<SourceCode>(source)) {
    case SourceCode::Sensor: return "sensor";
    case SourceCode::Fusion: return "fusion";
    case SourceCode::Control: return "control";
    case SourceCode::Supervisor: return "supervisor";
    case SourceCode::Gateway: return "gateway";
    case SourceCode::Cpuload: return "cpuload";
    default: return "unknown";
    }
}

inline const char* service_name(uint8_t service) {
    switch (static_cast<ServiceCode>(service)) {
    case ServiceCode::Sensor: return "sensor";
    case ServiceCode::Fusion: return "fusion";
    case ServiceCode::Control: return "control";
    case ServiceCode::Supervisor: return "supervisor";
    case ServiceCode::Cpuload: return "cpuload";
    default: return "unknown";
    }
}

/*
 * P1-01: SourceCode and ServiceCode are separate v1 domains.  They happen to
 * share values 1..4, but the registered rl-cpuload worker is source 6 and
 * service 5.  The supervisor keeps a Child's telemetry source (the collector
 * frame tag) and translates it for PROCESS_STARTED/PROCESS_EXITED payloads;
 * reinterpreting the source byte as a ServiceCode named it "unknown" and made
 * the host reject line 5 of the first live cpu-load run.
 */
inline constexpr uint8_t service_code_for_source(uint8_t source) {
    switch (static_cast<SourceCode>(source)) {
    case SourceCode::Sensor:
        return static_cast<uint8_t>(ServiceCode::Sensor);
    case SourceCode::Fusion:
        return static_cast<uint8_t>(ServiceCode::Fusion);
    case SourceCode::Control:
        return static_cast<uint8_t>(ServiceCode::Control);
    case SourceCode::Supervisor:
        return static_cast<uint8_t>(ServiceCode::Supervisor);
    case SourceCode::Cpuload:
        return static_cast<uint8_t>(ServiceCode::Cpuload);
    default:
        return 0;
    }
}

static_assert(
    service_code_for_source(static_cast<uint8_t>(SourceCode::Cpuload)) ==
        static_cast<uint8_t>(ServiceCode::Cpuload),
    "the registered cpuload worker must name the cpuload service");

inline const char* kind_name(uint16_t kind) {
    switch (static_cast<EventCode>(kind)) {
    case EventCode::RunStart: return "RUN_START";
    case EventCode::RunEnd: return "RUN_END";
    case EventCode::SourceSummary: return "SOURCE_SUMMARY";
    case EventCode::ProcessStarted: return "PROCESS_STARTED";
    case EventCode::ProcessExited: return "PROCESS_EXITED";
    case EventCode::Heartbeat: return "HEARTBEAT";
    case EventCode::HealthChanged: return "HEALTH_CHANGED";
    case EventCode::FaultRequested: return "FAULT_REQUESTED";
    case EventCode::FaultApplied: return "FAULT_APPLIED";
    case EventCode::FaultCleared: return "FAULT_CLEARED";
    case EventCode::IpcResult: return "IPC_RESULT";
    case EventCode::ControlCycle: return "CONTROL_CYCLE";
    case EventCode::CycleSkipped: return "CYCLE_SKIPPED";
    case EventCode::FallbackEnter: return "FALLBACK_ENTER";
    case EventCode::FallbackExit: return "FALLBACK_EXIT";
    case EventCode::RecoveryStarted: return "RECOVERY_STARTED";
    case EventCode::RecoveryStable: return "RECOVERY_STABLE";
    case EventCode::RecoveryFailed: return "RECOVERY_FAILED";
    case EventCode::TelemetryDropped: return "TELEMETRY_DROPPED";
    case EventCode::CleanupResult: return "CLEANUP_RESULT";
    case EventCode::CpuLoadSample: return "CPU_LOAD";
    case EventCode::SensorFaultState: return "SENSOR_FAULT";
    default: return "UNKNOWN";
    }
}

inline const char* severity_name(uint8_t severity) {
    switch (static_cast<SeverityCode>(severity)) {
    case SeverityCode::Info: return "INFO";
    case SeverityCode::Warn: return "WARN";
    case SeverityCode::Error: return "ERROR";
    default: return "INFO";
    }
}

inline const char* state_name(uint8_t state) {
    switch (static_cast<ServiceStateCode>(state)) {
    case ServiceStateCode::Starting: return "STARTING";
    case ServiceStateCode::Running: return "RUNNING";
    case ServiceStateCode::Exited: return "EXITED";
    case ServiceStateCode::Restarting: return "RESTARTING";
    case ServiceStateCode::LatchedFailed: return "LATCHED_FAILED";
    default: return "STARTING";
    }
}

inline const char* output_mode_name(uint8_t mode) {
    switch (static_cast<OutputModeCode>(mode)) {
    case OutputModeCode::Normal: return "NORMAL";
    case OutputModeCode::Degraded: return "DEGRADED";
    case OutputModeCode::Unavailable: return "UNAVAILABLE";
    default: return "UNAVAILABLE";
    }
}

inline const char* run_status_name(uint8_t status) {
    switch (static_cast<RunStatusCode>(status)) {
    case RunStatusCode::Completed: return "COMPLETED";
    case RunStatusCode::Aborted: return "ABORTED";
    case RunStatusCode::Error: return "ERROR";
    default: return "ERROR";
    }
}

inline const char* fault_type_name(uint8_t type) {
    switch (static_cast<FaultTypeCode>(type)) {
    case FaultTypeCode::ProcessCrash: return "process_crash";
    case FaultTypeCode::IpcDelay: return "ipc_delay";
    case FaultTypeCode::CpuLoad: return "cpu_load";
    case FaultTypeCode::SensorFault: return "sensor_fault";
    default: return "process_crash";
    }
}

inline const char* ipc_result_name(uint8_t result) {
    switch (static_cast<IpcResultCode>(result)) {
    case IpcResultCode::Ok: return "OK";
    case IpcResultCode::Timeout: return "TIMEOUT";
    case IpcResultCode::Error: return "ERROR";
    case IpcResultCode::PeerGone: return "PEER_GONE";
    case IpcResultCode::BadReply: return "BAD_REPLY";
    case IpcResultCode::NoSample: return "NO_SAMPLE";
    case IpcResultCode::Stale: return "STALE";
    case IpcResultCode::WrongGeneration: return "WRONG_GENERATION";
    case IpcResultCode::NoEndpoint: return "NO_ENDPOINT";
    case IpcResultCode::LateReply: return "LATE_REPLY";
    case IpcResultCode::DelayOverflow: return "DELAY_OVERFLOW";
    case IpcResultCode::StaleTimestamp: return "STALE_TIMESTAMP";
    case IpcResultCode::InvalidStatus: return "INVALID_STATUS";
    case IpcResultCode::ValueAnomaly: return "VALUE_ANOMALY";
    case IpcResultCode::DelayedUpdate: return "DELAYED_UPDATE";
    default: return "ERROR";
    }
}

inline const char* reason_name(uint16_t reason) {
    switch (static_cast<ReasonCode>(reason)) {
    case ReasonCode::None: return "none";
    case ReasonCode::Started: return "started";
    case ReasonCode::HeartbeatOk: return "heartbeat_ok";
    case ReasonCode::HeartbeatMissed: return "heartbeat_missed";
    case ReasonCode::ProcessExit: return "process_exit";
    case ReasonCode::FaultScheduled: return "fault_scheduled";
    case ReasonCode::FaultApplied: return "fault_applied";
    case ReasonCode::RingFull: return "ring_full";
    case ReasonCode::TransportError: return "transport_error";
    case ReasonCode::EncodeError: return "encode_error";
    case ReasonCode::NoEndpoint: return "no_endpoint";
    case ReasonCode::PeerGone: return "peer_gone";
    case ReasonCode::Timeout: return "timeout";
    case ReasonCode::BadReply: return "bad_reply";
    case ReasonCode::NoSample: return "no_sample";
    case ReasonCode::Stale: return "stale";
    case ReasonCode::WrongGeneration: return "wrong_generation";
    case ReasonCode::InvalidSample: return "invalid_sample";
    case ReasonCode::Recovered: return "recovered";
    case ReasonCode::StableCycles3: return "stable_cycles_3";
    case ReasonCode::RestartBackoff: return "restart_backoff";
    case ReasonCode::BudgetExhausted: return "budget_exhausted";
    case ReasonCode::SpawnFailed: return "spawn_failed";
    case ReasonCode::ReadyFailed: return "ready_failed";
    case ReasonCode::LateRelease: return "late_release";
    case ReasonCode::ClockError: return "clock_error";
    case ReasonCode::SleepError: return "sleep_error";
    case ReasonCode::Canceled: return "canceled";
    case ReasonCode::Permission: return "permission";
    case ReasonCode::UnexpectedExit: return "unexpected_exit";
    case ReasonCode::CleanupOk: return "cleanup_ok";
    case ReasonCode::CleanupFailed: return "cleanup_failed";
    case ReasonCode::ScheduledAt4000ms: return "scheduled_at_4000ms";
    case ReasonCode::HoldExpired: return "hold_expired";
    case ReasonCode::CpuLoadStarted: return "cpu_load_started";
    case ReasonCode::CpuLoadStopped: return "cpu_load_stopped";
    case ReasonCode::StaleTimestamp: return "stale_timestamp";
    case ReasonCode::InvalidStatus: return "invalid_status";
    case ReasonCode::ValueAnomaly: return "value_anomaly";
    case ReasonCode::DelayedUpdate: return "delayed_update";
    case ReasonCode::RecoveredValid: return "recovered_valid";
    default: return "unknown";
    }
}

/*
 * FaultFields.target carries a SourceCode value.  Older events always used
 * SourceCode::Fusion; keep that as the fallback so v1 logs re-encode to the
 * same text.
 */
inline const char* fault_target_name(uint8_t target) {
    switch (static_cast<SourceCode>(target)) {
    case SourceCode::Sensor: return "sensor";
    case SourceCode::Fusion: return "fusion";
    case SourceCode::Cpuload: return "cpuload";
    default: return "fusion";
    }
}

inline const char* sensor_fault_mode_name(uint32_t mode) {
    switch (static_cast<SensorFaultMode>(mode)) {
    case SensorFaultMode::StaleTimestamp: return "stale_timestamp";
    case SensorFaultMode::InvalidStatus: return "invalid_status";
    case SensorFaultMode::BoundedValueAnomaly: return "bounded_value_anomaly";
    case SensorFaultMode::DelayedUpdate: return "delayed_update";
    default: return "invalid_status";
    }
}

struct SummaryItem {
    uint8_t source;
    uint8_t reserved[3];
    uint32_t generation;
    int64_t first_seq;
    int64_t last_seq;
    int64_t produced;
    int64_t dropped;
};
static_assert(sizeof(SummaryItem) == 40, "SummaryItem must stay fixed width");

/* RunStartFields.reserved[0] additive flags.  Zero keeps the v1 text. */
inline constexpr uint8_t kRunStartCpuLoad = 1u;

struct RunStartFields {
    int64_t start_us;
    int64_t duration_us;
    uint8_t mode; /* rl::kModeProtected / kModeUnprotected */
    uint8_t reserved[7];
    char config_hash[65];
};

struct FaultFields {
    uint8_t type;
    uint8_t target;
    uint8_t has_actual;
    uint8_t reserved;
    uint16_t reason;
    uint16_t reserved2;
    int64_t actual_time_us;
    char fault_id[16];
};

struct ProcessFields {
    uint8_t service;
    uint8_t reserved[3];
    uint32_t generation;
    int32_t pid;
    int32_t exit_status;
};

struct HealthFields {
    uint8_t service;
    uint8_t state;
    uint16_t reason;
    uint32_t generation;
};

struct IpcFields {
    uint32_t request_id;
    uint8_t peer;
    uint8_t result;
    uint8_t reserved[2];
    int32_t error;
    int64_t elapsed_us;
};

struct CycleFields {
    uint32_t cycle_index;
    uint32_t request_id;
    int64_t release_us;
    int64_t start_us;
    int64_t finish_us;
    int64_t deadline_us;
    int64_t sample_age_us;
    int32_t speed_mm_s;
    uint8_t output_mode;
    uint8_t output_valid;
    uint16_t flags; /* bit0: has_request, bit1: has_sample_age */
};
inline constexpr uint16_t kCycleHasRequest = 1u;
inline constexpr uint16_t kCycleHasSampleAge = 2u;

struct SkippedFields {
    uint32_t first_cycle;
    uint32_t count;
    uint16_t reason;
};

struct FallbackFields {
    uint8_t service;
    uint8_t reserved[3];
    uint32_t cycle_index;
    uint16_t reason;
};

struct RecoveryFields {
    uint8_t service;
    uint8_t has_fault;
    uint16_t reason;
    uint32_t generation;
    char fault_id[16];
};

struct DroppedFields {
    uint32_t count;
    uint16_t reason;
};

struct CleanupFields {
    uint32_t remaining;
    uint32_t active;
    uint8_t status; /* 1 OK, 2 FAILED */
};

struct CpuLoadFields {
    int32_t intensity_percent;
    int32_t window_ms;
    int64_t busy_us;
    int64_t wall_us;
    int32_t measured_milli_percent; /* 0..100000 (percent * 1000) */
    int32_t reserved;
};

struct SensorFaultFields {
    uint8_t mode;
    uint8_t active;
    uint16_t reason;
    uint32_t cycle_index;
    int32_t reserved;
};

struct RunEndFields {
    uint8_t status;
    uint8_t cleanup_ok;
    uint8_t count;
    uint8_t reserved;
    int64_t end_us;
    uint32_t expected_cycles;
    SummaryItem items[5];
};

struct SummaryFields {
    int64_t first_seq;
    int64_t last_seq;
    int64_t produced;
    int64_t dropped;
    uint32_t generation;
};

union Payload {
    RunStartFields run_start;
    FaultFields fault;
    ProcessFields process;
    HealthFields health;
    IpcFields ipc;
    CycleFields cycle;
    SkippedFields skipped;
    FallbackFields fallback;
    RecoveryFields recovery;
    DroppedFields dropped;
    CleanupFields cleanup;
    RunEndFields run_end;
    SummaryFields summary;
    CpuLoadFields cpu_load;
    SensorFaultFields sensor_fault;
};

struct Record {
    uint16_t kind;
    uint8_t source;
    uint8_t severity;
    uint32_t generation;
    uint32_t seq; /* 0 = assign in the drain thread */
    int64_t mono_us;
    Payload payload;
};

struct FrameHeader {
    uint32_t magic;
    uint16_t version;
    uint16_t kind;
    uint8_t source;
    uint8_t severity;
    uint16_t reserved;
    uint32_t generation;
    uint32_t seq;
    uint32_t length;
    uint32_t checksum;
    uint32_t produced_total;
    uint32_t dropped_total;
};
static_assert(sizeof(FrameHeader) == kFrameHeaderBytes,
              "FrameHeader must stay 36 bytes");

inline Record make_record(EventCode kind, SourceCode source, uint32_t generation,
                          SeverityCode severity, int64_t mono_us) {
    Record record;
    std::memset(&record, 0, sizeof(record));
    record.kind = static_cast<uint16_t>(kind);
    record.source = static_cast<uint8_t>(source);
    record.severity = static_cast<uint8_t>(severity);
    record.generation = generation;
    record.mono_us = mono_us;
    return record;
}

inline uint32_t fnv1a32(const void* data, std::size_t size) {
    const auto* bytes = static_cast<const unsigned char*>(data);
    uint32_t hash = 2166136261u;
    for (std::size_t index = 0; index < size; ++index) {
        hash ^= bytes[index];
        hash *= 16777619u;
    }
    return hash;
}

inline bool canonical_uuid_text(const char* text) {
    if (text == nullptr || std::strlen(text) != 36) {
        return false;
    }
    for (int index = 0; index < 36; ++index) {
        const char value = text[index];
        if (index == 8 || index == 13 || index == 18 || index == 23) {
            if (value != '-') {
                return false;
            }
        } else if (!((value >= '0' && value <= '9') ||
                     (value >= 'a' && value <= 'f'))) {
            return false;
        }
    }
    return true;
}

/*
 * Derive a unique lowercase UUID for one control request.  The last 12 hex
 * digits carry the request counter, so ids are unique within a run; the rest
 * are copied from the run id and carry a version/variant nibble.
 */
inline void request_uuid_for(const char* run_id, uint32_t counter,
                             char out[37]) {
    std::memcpy(out, run_id, 36);
    out[8] = '-';
    out[13] = '-';
    out[14] = '4';
    out[18] = '-';
    out[19] = '8';
    out[24] = '-';
    std::snprintf(out + 24, 12 + 1, "%012x",
                  static_cast<unsigned>(counter & 0xffffffffu));
    out[36] = '\0';
}

class Writer {
  public:
    Writer(char* data, std::size_t capacity)
        : data_(data), capacity_(capacity), length_(0) {
        if (capacity_ > 0) {
            data_[0] = '\0';
        }
    }

    bool ok() const { return ok_; }
    std::size_t length() const { return length_; }

    void raw(const char* text) { append(text, std::strlen(text)); }

    void character(char value) {
        if (!ok_) {
            return;
        }
        if (length_ + 1 >= capacity_) {
            ok_ = false;
            return;
        }
        data_[length_++] = value;
        data_[length_] = '\0';
    }

    void number(long long value) {
        char buffer[32];
        const int written =
            std::snprintf(buffer, sizeof(buffer), "%lld", value);
        append(buffer, written > 0 ? static_cast<std::size_t>(written) : 0u);
    }

    void unumber(unsigned long long value) {
        char buffer[32];
        const int written =
            std::snprintf(buffer, sizeof(buffer), "%llu", value);
        append(buffer, written > 0 ? static_cast<std::size_t>(written) : 0u);
    }

    void boolean(bool value) { raw(value ? "true" : "false"); }

    void format(const char* format, ...) {
        char buffer[256];
        va_list arguments;
        va_start(arguments, format);
        const int written = std::vsnprintf(buffer, sizeof(buffer), format,
                                           arguments);
        va_end(arguments);
        append(buffer, written > 0 ? static_cast<std::size_t>(written) : 0u);
    }

  private:
    void append(const char* text, std::size_t length) {
        if (!ok_) {
            return;
        }
        if (length_ + length >= capacity_) {
            ok_ = false;
            return;
        }
        std::memcpy(data_ + length_, text, length);
        length_ += length;
        data_[length_] = '\0';
    }

    char* data_;
    std::size_t capacity_;
    std::size_t length_;
    bool ok_ = true;
};

inline void write_summary_items(Writer& writer, const RunEndFields& fields) {
    writer.raw("[");
    for (uint8_t index = 0; index < fields.count && index < 5; ++index) {
        const SummaryItem& item = fields.items[index];
        if (index != 0) {
            writer.character(',');
        }
        writer.raw("{\"source_id\":\"");
        writer.raw(source_name(item.source));
        writer.raw("\",\"first_seq\":");
        writer.number(item.first_seq);
        writer.raw(",\"last_seq\":");
        writer.number(item.last_seq);
        writer.raw(",\"produced\":");
        writer.number(item.produced);
        writer.raw(",\"dropped\":");
        writer.number(item.dropped);
        writer.raw(",\"generation\":");
        writer.number(static_cast<long long>(item.generation));
        writer.character('}');
    }
    writer.raw("]");
}

inline std::size_t encode_event(const char* run_id, const char* boot_id,
                                const Record& record, uint32_t seq,
                                int64_t mono_us, char* out,
                                std::size_t capacity) {
    if (run_id == nullptr || boot_id == nullptr ||
        !canonical_uuid_text(run_id) || !canonical_uuid_text(boot_id) ||
        seq == 0 || mono_us < 0) {
        return 0;
    }

    Writer writer(out, capacity);
    /*
     * New P1 kinds travel in an additive schema_version 2 envelope. Every
     * historical kind keeps version 1, so a v1-only reader parses existing
     * logs unchanged.
     */
    const EventCode code = static_cast<EventCode>(record.kind);
    const bool version_two =
        code == EventCode::CpuLoadSample ||
        code == EventCode::SensorFaultState;
    writer.raw(version_two ? "{\"schema_version\":2,\"event_id\":\""
                           : "{\"schema_version\":1,\"event_id\":\"");
    writer.raw(run_id);
    writer.character('/');
    writer.raw(source_name(record.source));
    writer.character('/');
    writer.number(static_cast<long long>(record.generation));
    writer.character('/');
    writer.number(static_cast<long long>(seq));
    writer.raw("\",\"run_id\":\"");
    writer.raw(run_id);
    writer.raw("\",\"target_boot_id\":\"");
    writer.raw(boot_id);
    writer.raw("\",\"source_id\":\"");
    writer.raw(source_name(record.source));
    writer.raw("\",\"generation\":");
    writer.number(static_cast<long long>(record.generation));
    writer.raw(",\"seq\":");
    writer.number(static_cast<long long>(seq));
    writer.raw(",\"mono_us\":");
    writer.number(mono_us);
    writer.raw(",\"kind\":\"");
    writer.raw(kind_name(record.kind));
    writer.raw("\",\"severity\":\"");
    writer.raw(severity_name(record.severity));
    writer.raw("\",\"data\":{");

    switch (static_cast<EventCode>(record.kind)) {
    case EventCode::RunStart: {
        const RunStartFields& fields = record.payload.run_start;
        writer.raw("\"config_hash\":\"");
        std::size_t hash_length = 0;
        while (hash_length < sizeof(fields.config_hash) &&
               fields.config_hash[hash_length] != '\0') {
            ++hash_length;
        }
        if (hash_length == 0) {
            writer.raw(
                "0000000000000000000000000000000000000000000000000000000000"
                "00000000");
        } else {
            for (std::size_t index = 0; index < hash_length; ++index) {
                writer.character(fields.config_hash[index]);
            }
        }
        writer.raw("\",\"mode\":\"");
        writer.raw(fields.mode == static_cast<uint8_t>(kModeUnprotected)
                       ? "unprotected"
                       : "protected");
        writer.raw("\",\"start_us\":");
        writer.number(fields.start_us);
        writer.raw(",\"duration_us\":");
        writer.number(fields.duration_us);
        writer.raw(",\"expected_sources\":[\"sensor\",\"fusion\","
                   "\"control\",\"supervisor\"");
        if ((fields.reserved[0] & kRunStartCpuLoad) != 0) {
            writer.raw(",\"cpuload\"");
        }
        writer.raw("],\"environment_id\":\"");
        writer.raw(kEnvironmentId);
        writer.raw("\"");
        break;
    }
    case EventCode::RunEnd: {
        const RunEndFields& fields = record.payload.run_end;
        writer.raw("\"status\":\"");
        writer.raw(run_status_name(fields.status));
        writer.raw("\",\"end_us\":");
        writer.number(fields.end_us);
        writer.raw(",\"cleanup_ok\":");
        writer.boolean(fields.cleanup_ok != 0);
        writer.raw(",\"expected_cycles\":");
        writer.unumber(fields.expected_cycles);
        writer.raw(",\"source_summaries\":");
        write_summary_items(writer, fields);
        break;
    }
    case EventCode::SourceSummary: {
        const SummaryFields& fields = record.payload.summary;
        writer.raw("\"first_seq\":");
        writer.number(fields.first_seq);
        writer.raw(",\"last_seq\":");
        writer.number(fields.last_seq);
        writer.raw(",\"produced\":");
        writer.number(fields.produced);
        writer.raw(",\"dropped\":");
        writer.number(fields.dropped);
        writer.raw(",\"generation\":");
        writer.number(static_cast<long long>(fields.generation));
        break;
    }
    case EventCode::ProcessStarted:
    case EventCode::ProcessExited: {
        const ProcessFields& fields = record.payload.process;
        writer.raw("\"service\":\"");
        writer.raw(service_name(fields.service));
        writer.raw("\",\"generation\":");
        writer.number(static_cast<long long>(fields.generation));
        writer.raw(",\"pid\":");
        writer.number(fields.pid);
        if (record.kind == static_cast<uint16_t>(EventCode::ProcessExited)) {
            writer.raw(",\"exit_status\":");
            writer.number(fields.exit_status);
        }
        break;
    }
    case EventCode::Heartbeat:
    case EventCode::HealthChanged: {
        const HealthFields& fields = record.payload.health;
        writer.raw("\"service\":\"");
        writer.raw(service_name(fields.service));
        writer.raw("\",\"generation\":");
        writer.number(static_cast<long long>(fields.generation));
        writer.raw(",\"state\":\"");
        writer.raw(state_name(fields.state));
        writer.raw("\",\"reason\":\"");
        writer.raw(reason_name(fields.reason));
        writer.raw("\"");
        break;
    }
    case EventCode::FaultRequested:
    case EventCode::FaultApplied:
    case EventCode::FaultCleared: {
        const FaultFields& fields = record.payload.fault;
        writer.raw("\"fault_id\":\"");
        writer.raw(fields.fault_id[0] != '\0' ? fields.fault_id : "crash-1");
        writer.raw("\",\"type\":\"");
        writer.raw(fault_type_name(fields.type));
        writer.raw("\",\"target\":\"");
        writer.raw(fault_target_name(fields.target));
        writer.raw("\",\"reason\":\"");
        writer.raw(reason_name(fields.reason));
        writer.raw("\"");
        if (record.kind ==
                static_cast<uint16_t>(EventCode::FaultApplied) &&
            fields.has_actual != 0) {
            writer.raw(",\"actual_time_us\":");
            writer.number(fields.actual_time_us);
        }
        break;
    }
    case EventCode::IpcResult: {
        const IpcFields& fields = record.payload.ipc;
        char uuid[37];
        request_uuid_for(run_id, fields.request_id, uuid);
        writer.raw("\"request_id\":\"");
        writer.raw(uuid);
        writer.raw("\",\"peer\":\"");
        writer.raw(service_name(fields.peer));
        writer.raw("\",\"elapsed_us\":");
        writer.number(fields.elapsed_us);
        writer.raw(",\"result\":\"");
        writer.raw(ipc_result_name(fields.result));
        writer.raw("\"");
        if (fields.result != static_cast<uint8_t>(IpcResultCode::Ok)) {
            writer.raw(",\"errno\":");
            writer.number(fields.error);
        }
        break;
    }
    case EventCode::ControlCycle: {
        const CycleFields& fields = record.payload.cycle;
        writer.raw("\"cycle_index\":");
        writer.unumber(fields.cycle_index);
        writer.raw(",\"release_us\":");
        writer.number(fields.release_us);
        writer.raw(",\"start_us\":");
        writer.number(fields.start_us);
        writer.raw(",\"finish_us\":");
        writer.number(fields.finish_us);
        writer.raw(",\"deadline_us\":");
        writer.number(fields.deadline_us);
        writer.raw(",\"output_mode\":\"");
        writer.raw(output_mode_name(fields.output_mode));
        writer.raw("\",\"output_valid\":");
        writer.boolean(fields.output_valid != 0);
        if ((fields.flags & kCycleHasRequest) != 0) {
            char uuid[37];
            request_uuid_for(run_id, fields.request_id, uuid);
            writer.raw(",\"request_id\":\"");
            writer.raw(uuid);
            writer.raw("\"");
        }
        if ((fields.flags & kCycleHasSampleAge) != 0) {
            writer.raw(",\"sample_age_us\":");
            writer.number(fields.sample_age_us);
        }
        writer.raw(",\"speed_mm_s\":");
        writer.number(fields.speed_mm_s);
        break;
    }
    case EventCode::CycleSkipped: {
        const SkippedFields& fields = record.payload.skipped;
        writer.raw("\"first_cycle_index\":");
        writer.unumber(fields.first_cycle);
        writer.raw(",\"count\":");
        writer.unumber(fields.count);
        writer.raw(",\"reason\":\"");
        writer.raw(reason_name(fields.reason));
        writer.raw("\"");
        break;
    }
    case EventCode::FallbackEnter:
    case EventCode::FallbackExit: {
        const FallbackFields& fields = record.payload.fallback;
        writer.raw("\"reason\":\"");
        writer.raw(reason_name(fields.reason));
        writer.raw("\",\"service\":\"");
        writer.raw(service_name(fields.service));
        writer.raw("\",\"cycle_index\":");
        writer.unumber(fields.cycle_index);
        break;
    }
    case EventCode::RecoveryStarted:
    case EventCode::RecoveryStable:
    case EventCode::RecoveryFailed: {
        const RecoveryFields& fields = record.payload.recovery;
        writer.raw("\"service\":\"");
        writer.raw(service_name(fields.service));
        writer.raw("\",\"generation\":");
        writer.number(static_cast<long long>(fields.generation));
        writer.raw(",\"reason\":\"");
        writer.raw(reason_name(fields.reason));
        writer.raw("\"");
        if (fields.has_fault != 0) {
            writer.raw(",\"fault_id\":\"");
            writer.raw(fields.fault_id[0] != '\0' ? fields.fault_id
                                                  : "crash-1");
            writer.raw("\"");
        }
        break;
    }
    case EventCode::TelemetryDropped: {
        const DroppedFields& fields = record.payload.dropped;
        writer.raw("\"source\":\"");
        writer.raw(source_name(record.source));
        writer.raw("\",\"count\":");
        writer.unumber(fields.count);
        writer.raw(",\"reason\":\"");
        writer.raw(reason_name(fields.reason));
        writer.raw("\"");
        break;
    }
    case EventCode::CleanupResult: {
        const CleanupFields& fields = record.payload.cleanup;
        writer.raw("\"remaining_workloads\":");
        writer.unumber(fields.remaining);
        writer.raw(",\"active_faults\":");
        writer.unumber(fields.active);
        writer.raw(",\"status\":\"");
        writer.raw(fields.status == 1 ? "OK" : "CLEANUP_FAILED");
        writer.raw("\"");
        break;
    }
    case EventCode::CpuLoadSample: {
        const CpuLoadFields& fields = record.payload.cpu_load;
        int32_t milli = fields.measured_milli_percent;
        if (milli < 0) {
            milli = 0;
        }
        if (milli > 100000) {
            milli = 100000;
        }
        writer.raw("\"intensity_percent\":");
        writer.number(fields.intensity_percent);
        writer.raw(",\"window_ms\":");
        writer.number(fields.window_ms);
        writer.raw(",\"busy_us\":");
        writer.number(fields.busy_us);
        writer.raw(",\"wall_us\":");
        writer.number(fields.wall_us);
        writer.raw(",\"measured_percent\":");
        writer.format("%d.%03d", milli / 1000, milli % 1000);
        break;
    }
    case EventCode::SensorFaultState: {
        const SensorFaultFields& fields = record.payload.sensor_fault;
        writer.raw("\"mode\":\"");
        writer.raw(sensor_fault_mode_name(fields.mode));
        writer.raw("\",\"active\":");
        writer.boolean(fields.active != 0);
        writer.raw(",\"cycle_index\":");
        writer.unumber(fields.cycle_index);
        writer.raw(",\"reason\":\"");
        writer.raw(reason_name(fields.reason));
        writer.raw("\"");
        break;
    }
    default:
        return 0;
    }

    writer.raw("}}");
    if (!writer.ok()) {
        return 0;
    }
    return writer.length();
}

template <typename T>
class SpscRing {
  public:
    bool push(const T& value) {
        const uint64_t tail = tail_.load(std::memory_order_relaxed);
        if (tail - head_.load(std::memory_order_acquire) >= kRingCapacity) {
            return false;
        }
        buffer_[tail & kRingMask] = value;
        tail_.store(tail + 1, std::memory_order_release);
        return true;
    }

    bool pop(T* value) {
        const uint64_t head = head_.load(std::memory_order_relaxed);
        if (head == tail_.load(std::memory_order_acquire)) {
            return false;
        }
        *value = buffer_[head & kRingMask];
        head_.store(head + 1, std::memory_order_release);
        return true;
    }

  private:
    std::atomic<uint64_t> head_{0};
    std::atomic<uint64_t> tail_{0};
    T buffer_[kRingCapacity];
};

/* One non-blocking frame write.  A frame is <= 4128 bytes < PIPE_BUF 5120. */
inline int write_frame_fd(int fd, const void* data, std::size_t size) {
    for (;;) {
        const ssize_t written = ::write(fd, data, size);
        if (written == static_cast<ssize_t>(size)) {
            return 0;
        }
        if (written < 0) {
            if (errno == EINTR) {
                continue;
            }
            return errno != 0 ? errno : EIO;
        }
        return EIO; /* partial frame: treat as a transport failure */
    }
}

/* Child-side producer: fixed records in, framed NDJSON out. */
class Daemon {
  public:
    Daemon() = default;
    Daemon(const Daemon&) = delete;
    Daemon& operator=(const Daemon&) = delete;
    ~Daemon() { stop(); }

    bool configure(int fd, const char* run_id, const char* boot_id,
                   SourceCode source, uint32_t generation) {
        if (fd < 0 || !canonical_uuid_text(run_id) ||
            !canonical_uuid_text(boot_id) || generation == 0) {
            return false;
        }
        std::memcpy(run_id_, run_id, 36);
        run_id_[36] = '\0';
        std::memcpy(boot_id_, boot_id, 36);
        boot_id_[36] = '\0';
        fd_ = fd;
        source_ = static_cast<uint8_t>(source);
        generation_ = generation;
        test_drop_budget_ = 0;
        if (source == SourceCode::Control) {
            const char* text = std::getenv("RL_TEST_TELEMETRY_DROP");
            if (text != nullptr && text[0] != '\0') {
                unsigned long parsed = 0;
                bool valid = true;
                for (const char* cursor = text; *cursor != '\0'; ++cursor) {
                    if (*cursor < '0' || *cursor > '9') {
                        valid = false;
                        break;
                    }
                    parsed = parsed * 10ul +
                             static_cast<unsigned long>(*cursor - '0');
                    if (parsed > kMaxTestDrop) {
                        valid = false;
                        break;
                    }
                }
                if (valid && parsed > 0) {
                    test_drop_budget_ = static_cast<uint32_t>(parsed);
                }
            }
        }
        return true;
    }

    bool start() {
        if (fd_ < 0 || started_) {
            return false;
        }
        const int flags = ::fcntl(fd_, F_GETFL);
        if (flags >= 0) {
            (void)::fcntl(fd_, F_SETFL, flags | O_NONBLOCK);
        }
        const int rc =
            pthread_create(&thread_, nullptr, &Daemon::thread_entry, this);
        if (rc != 0) {
            fd_ = -1;
            return false;
        }
        started_ = true;
        return true;
    }

    void stop() {
        if (!started_) {
            if (fd_ >= 0) {
                (void)::close(fd_);
                fd_ = -1;
            }
            return;
        }
        stop_.store(true, std::memory_order_release);
        (void)pthread_join(thread_, nullptr);
        started_ = false;
        if (fd_ >= 0) {
            (void)::close(fd_);
            fd_ = -1;
        }
    }

    bool active() const { return fd_ >= 0; }

    bool push(const Record& record) {
        if (!ring_.push(record)) {
            dropped_.fetch_add(1, std::memory_order_relaxed);
            return false;
        }
        return true;
    }

    uint32_t dropped_total() const {
        return dropped_.load(std::memory_order_relaxed);
    }

  private:
    static void* thread_entry(void* context) {
        /*
         * The producer side runs at the real-time priority requested by the
         * workload; the drain/encode thread must stay on SCHED_OTHER so it
         * can never preempt the critical cycle or server threads.
         */
        struct sched_param parameter = {};
        (void)pthread_setschedparam(pthread_self(), SCHED_OTHER, &parameter);
        static_cast<Daemon*>(context)->run();
        return nullptr;
    }

    int write_encoded(const Record& record, uint32_t seq,
                      uint32_t produced_total, uint32_t dropped_total) {
        char line[kLineMax];
        const int64_t mono =
            record.mono_us > 0 ? record.mono_us : monotonic_ns() / 1000;
        const std::size_t length =
            encode_event(run_id_, boot_id_, record, seq, mono, line,
                         sizeof(line));
        if (length == 0) {
            return EINVAL;
        }
        FrameHeader header;
        std::memset(&header, 0, sizeof(header));
        header.magic = kFrameMagic;
        header.version = kFrameVersion;
        header.kind = record.kind;
        header.source = source_;
        header.severity = record.severity;
        header.generation = generation_;
        header.seq = seq;
        header.length = static_cast<uint32_t>(length);
        header.checksum = fnv1a32(line, length);
        header.produced_total = produced_total;
        header.dropped_total = dropped_total;
        unsigned char buffer[kFrameMaxBytes];
        std::memcpy(buffer, &header, sizeof(header));
        std::memcpy(buffer + sizeof(header), line, length);
        return write_frame_fd(fd_, buffer, sizeof(header) + length);
    }

    int write_with_retry(const Record& record, uint32_t seq,
                         uint32_t produced_total, uint32_t dropped_total) {
        if (test_drop_budget_ > 0 &&
            record.kind != static_cast<uint16_t>(EventCode::TelemetryDropped) &&
            record.kind != static_cast<uint16_t>(EventCode::SourceSummary)) {
            /* Test-only: behave exactly like a pipe that stayed full. */
            --test_drop_budget_;
            return EAGAIN;
        }
        for (int attempt = 0; attempt < 50; ++attempt) {
            const int rc =
                write_encoded(record, seq, produced_total, dropped_total);
            if (rc == 0 || rc != EAGAIN) {
                return rc;
            }
            struct pollfd descriptor;
            descriptor.fd = fd_;
            descriptor.events = POLLOUT;
            descriptor.revents = 0;
            (void)::poll(&descriptor, 1, 5);
        }
        return EAGAIN;
    }

    void report_drops(uint32_t* seq, bool* transport_failed) {
        if (*transport_failed) {
            return;
        }
        const uint32_t total = dropped_.load(std::memory_order_relaxed);
        if (total == dropped_reported_) {
            return;
        }
        Record notice = make_record(EventCode::TelemetryDropped,
                                    static_cast<SourceCode>(source_),
                                    generation_, SeverityCode::Warn, 0);
        notice.payload.dropped.count = total - dropped_reported_;
        notice.payload.dropped.reason = static_cast<uint16_t>(ReasonCode::RingFull);
        ++(*seq);
        const int rc = write_with_retry(notice, *seq, *seq, total);
        if (rc != 0) {
            if (rc != EAGAIN) {
                *transport_failed = true;
            }
            return;
        }
        dropped_reported_ = total;
    }

    void run() {
        uint32_t seq = 0;
        bool transport_failed = false;
        for (;;) {
            Record record;
            if (ring_.pop(&record)) {
                if (!transport_failed) {
                    ++seq;
                    const int rc = write_with_retry(
                        record, seq, seq,
                        dropped_.load(std::memory_order_relaxed));
                    if (rc == EAGAIN) {
                        dropped_.fetch_add(1, std::memory_order_relaxed);
                    } else if (rc != 0) {
                        transport_failed = true;
                    }
                    report_drops(&seq, &transport_failed);
                }
                continue;
            }
            report_drops(&seq, &transport_failed);
            if (stop_.load(std::memory_order_acquire)) {
                break;
            }
            sleep_milliseconds(2);
        }
        report_drops(&seq, &transport_failed);
        if (!transport_failed) {
            const uint32_t dropped = dropped_.load(std::memory_order_relaxed);
            ++seq;
            Record summary = make_record(EventCode::SourceSummary,
                                         static_cast<SourceCode>(source_),
                                         generation_, SeverityCode::Info, 0);
            summary.payload.summary.first_seq = 1;
            summary.payload.summary.last_seq = static_cast<int64_t>(seq);
            summary.payload.summary.produced = static_cast<int64_t>(seq - 1);
            summary.payload.summary.dropped = static_cast<int64_t>(dropped);
            summary.payload.summary.generation = generation_;
            (void)write_with_retry(summary, seq, seq - 1, dropped);
        }
    }

    static void sleep_milliseconds(int milliseconds) {
        struct timespec request;
        request.tv_sec = milliseconds / 1000;
        request.tv_nsec = static_cast<long>(milliseconds % 1000) * 1000000L;
        while (nanosleep(&request, &request) != 0 && errno == EINTR) {
        }
    }

    SpscRing<Record> ring_;
    std::atomic<uint32_t> dropped_{0};
    std::atomic<bool> stop_{false};
    int fd_ = -1;
    bool started_ = false;
    pthread_t thread_{};
    char run_id_[37]{};
    char boot_id_[37]{};
    uint8_t source_ = 0;
    uint32_t generation_ = 0;
    uint32_t dropped_reported_ = 0;
    uint32_t test_drop_budget_ = 0;
};

struct SourceSummaryValue {
    uint8_t source;
    uint32_t generation;
    int64_t first_seq;
    int64_t last_seq;
    int64_t produced;
    int64_t dropped;
};

/* Supervisor collector: sole writer of events.ndjson. */
class Collector {
  public:
    bool start(int output_fd, const char* run_id, const char* boot_id) {
        if (output_fd < 0 || !canonical_uuid_text(run_id) ||
            !canonical_uuid_text(boot_id)) {
            return false;
        }
        output_fd_ = output_fd;
        std::memcpy(run_id_, run_id, 36);
        run_id_[36] = '\0';
        std::memcpy(boot_id_, boot_id, 36);
        boot_id_[36] = '\0';
        pthread_mutex_init(&mutex_, nullptr);
        const int rc =
            pthread_create(&thread_, nullptr, &Collector::thread_entry, this);
        if (rc != 0) {
            pthread_mutex_destroy(&mutex_);
            return false;
        }
        started_ = true;
        return true;
    }

    bool push_supervisor(const Record& record) {
        if (!ring_.push(record)) {
            supervisor_dropped_.fetch_add(1, std::memory_order_relaxed);
            return false;
        }
        pending_.fetch_add(1, std::memory_order_acq_rel);
        return true;
    }

    void add_child(int fd, uint8_t source, uint32_t generation) {
        if (fd < 0) {
            return;
        }
        const int flags = ::fcntl(fd, F_GETFL);
        if (flags >= 0) {
            (void)::fcntl(fd, F_SETFL, flags | O_NONBLOCK);
        }
        pthread_mutex_lock(&mutex_);
        if (pending_count_ < static_cast<int>(kMaxCollectorStreams)) {
            pending_slots_[pending_count_].fd = fd;
            pending_slots_[pending_count_].source = source;
            pending_slots_[pending_count_].generation = generation;
            ++pending_count_;
            added_streams_.fetch_add(1, std::memory_order_acq_rel);
        } else {
            (void)::close(fd);
            added_streams_.fetch_add(1, std::memory_order_acq_rel);
            closed_streams_.fetch_add(1, std::memory_order_acq_rel);
        }
        pthread_mutex_unlock(&mutex_);
    }

    int added_streams() const {
        return added_streams_.load(std::memory_order_acquire);
    }

    int closed_streams() const {
        return closed_streams_.load(std::memory_order_acquire);
    }

    uint32_t supervisor_seq() const {
        return supervisor_seq_.load(std::memory_order_acquire);
    }

    bool wait_idle(int timeout_ms) {
        const int64_t start = monotonic_ns();
        const int64_t limit = start >= 0 ? start + static_cast<int64_t>(timeout_ms) * 1000000LL : -1;
        for (;;) {
            if (pending_.load(std::memory_order_acquire) == 0) {
                return true;
            }
            if (limit >= 0 && monotonic_ns() >= limit) {
                return false;
            }
            sleep_milliseconds(1);
        }
    }

    int snapshot(SourceSummaryValue* out, int max) const {
        int count = 0;
        pthread_mutex_lock(&mutex_);
        for (int index = 0; index < stream_count_ && count < max; ++index) {
            const Stream& stream = streams_[index];
            if (!stream.saw_summary) {
                continue;
            }
            out[count].source = stream.source;
            out[count].generation = stream.generation;
            out[count].first_seq = 1;
            out[count].last_seq = stream.summary_last_seq;
            out[count].produced = stream.summary_produced;
            out[count].dropped = stream.summary_dropped;
            ++count;
        }
        pthread_mutex_unlock(&mutex_);
        return count;
    }

    uint64_t bytes() const { return bytes_.load(std::memory_order_acquire); }
    uint64_t lines() const { return lines_.load(std::memory_order_acquire); }
    bool failed() const { return failed_.load(std::memory_order_acquire); }

    bool stop_and_join() {
        if (!started_) {
            return !failed_.load();
        }
        stop_.store(true, std::memory_order_release);
        (void)pthread_join(thread_, nullptr);
        started_ = false;
        if (output_fd_ >= 0) {
            (void)::fsync(output_fd_);
            (void)::close(output_fd_);
            output_fd_ = -1;
        }
        pthread_mutex_destroy(&mutex_);
        return !failed_.load();
    }

  private:
    struct Pending {
        int fd = -1;
        uint8_t source = 0;
        uint32_t generation = 0;
    };

    struct Stream {
        int fd = -1;
        uint8_t source = 0;
        uint32_t generation = 0;
        bool active = false;
        bool saw_summary = false;
        bool corrupt = false;
        unsigned char header[kFrameHeaderBytes]{};
        std::size_t header_len = 0;
        FrameHeader pending{};
        char line[kLineMax]{};
        std::size_t line_len = 0;
        int64_t first_seq = 0;
        int64_t last_seq = 0;
        int64_t summary_last_seq = 0;
        int64_t summary_produced = 0;
        int64_t summary_dropped = 0;
    };

    static void* thread_entry(void* context) {
        static_cast<Collector*>(context)->run();
        return nullptr;
    }

    static void sleep_milliseconds(int milliseconds) {
        struct timespec request;
        request.tv_sec = milliseconds / 1000;
        request.tv_nsec = static_cast<long>(milliseconds % 1000) * 1000000L;
        while (nanosleep(&request, &request) != 0 && errno == EINTR) {
        }
    }

    bool write_line(const char* line, std::size_t length) {
        if (failed_.load(std::memory_order_acquire)) {
            return false;
        }
        if (bytes_.load(std::memory_order_relaxed) + length + 1 >
            kMaxRunFileBytes) {
            failed_.store(true, std::memory_order_release);
            return false;
        }
        unsigned char newline = '\n';
        if (write_all_local(line, length) != 0 ||
            write_all_local(&newline, 1) != 0) {
            failed_.store(true, std::memory_order_release);
            return false;
        }
        bytes_.fetch_add(length + 1, std::memory_order_acq_rel);
        lines_.fetch_add(1, std::memory_order_acq_rel);
        return true;
    }

    int write_all_local(const void* data, std::size_t size) const {
        const auto* bytes = static_cast<const unsigned char*>(data);
        std::size_t left = size;
        while (left > 0) {
            const ssize_t written = ::write(output_fd_, bytes, left);
            if (written < 0) {
                if (errno == EINTR) {
                    continue;
                }
                return errno != 0 ? errno : EIO;
            }
            if (written == 0) {
                return EIO;
            }
            bytes += written;
            left -= static_cast<std::size_t>(written);
        }
        return 0;
    }

    void merge_pending() {
        Pending local[kMaxCollectorStreams];
        int local_count = 0;
        pthread_mutex_lock(&mutex_);
        for (int index = 0; index < pending_count_; ++index) {
            local[local_count++] = pending_slots_[index];
        }
        pending_count_ = 0;
        pthread_mutex_unlock(&mutex_);

        for (int index = 0; index < local_count; ++index) {
            if (stream_count_ >= static_cast<int>(kMaxCollectorStreams)) {
                (void)::close(local[index].fd);
                continue;
            }
            Stream& stream = streams_[stream_count_];
            stream.fd = local[index].fd;
            stream.source = local[index].source;
            stream.generation = local[index].generation;
            stream.active = true;
            ++stream_count_;
        }
    }

    void drain_supervisor() {
        Record record;
        while (ring_.pop(&record)) {
            const uint32_t dropped =
                supervisor_dropped_.load(std::memory_order_relaxed);
            report_supervisor_drops(dropped);
            uint32_t seq = record.seq;
            if (seq == 0) {
                seq = supervisor_seq_.load(std::memory_order_relaxed) + 1;
            }
            if (seq > supervisor_seq_.load(std::memory_order_relaxed)) {
                supervisor_seq_.store(seq, std::memory_order_release);
            }
            Record outgoing = record;
            if (record.kind ==
                static_cast<uint16_t>(EventCode::SourceSummary)) {
                outgoing.payload.summary.first_seq = 1;
                outgoing.payload.summary.last_seq =
                    static_cast<int64_t>(seq);
                outgoing.payload.summary.produced =
                    static_cast<int64_t>(seq - 1);
                outgoing.payload.summary.dropped =
                    static_cast<int64_t>(dropped);
                outgoing.payload.summary.generation = record.generation;
            }
            char line[kLineMax];
            const int64_t mono =
                outgoing.mono_us > 0 ? outgoing.mono_us : monotonic_ns() / 1000;
            const std::size_t length =
                encode_event(run_id_, boot_id_, outgoing, seq, mono, line,
                             sizeof(line));
            if (length != 0) {
                (void)write_line(line, length);
            } else {
                failed_.store(true, std::memory_order_release);
            }
            pending_.fetch_sub(1, std::memory_order_acq_rel);
        }
        report_supervisor_drops(
            supervisor_dropped_.load(std::memory_order_relaxed));
    }

    void report_supervisor_drops(uint32_t total) {
        if (total == supervisor_dropped_reported_) {
            return;
        }
        const uint32_t delta = total - supervisor_dropped_reported_;
        supervisor_dropped_reported_ = total;
        const uint32_t seq =
            supervisor_seq_.load(std::memory_order_relaxed) + 1;
        supervisor_seq_.store(seq, std::memory_order_release);
        Record notice = make_record(
            EventCode::TelemetryDropped, SourceCode::Supervisor, 1,
            SeverityCode::Warn, 0);
        notice.payload.dropped.count = delta;
        notice.payload.dropped.reason =
            static_cast<uint16_t>(ReasonCode::RingFull);
        char line[kLineMax];
        const std::size_t length = encode_event(
            run_id_, boot_id_, notice, seq, monotonic_ns() / 1000, line,
            sizeof(line));
        if (length != 0) {
            (void)write_line(line, length);
        }
    }

    void read_stream(Stream& stream) {
        unsigned char buffer[4096];
        for (;;) {
            const ssize_t got = ::read(stream.fd, buffer, sizeof(buffer));
            if (got > 0) {
                for (ssize_t index = 0; index < got; ++index) {
                    consume(stream, buffer[index]);
                }
                continue;
            }
            if (got < 0 && errno == EINTR) {
                continue;
            }
            if (got < 0 && errno == EAGAIN) {
                return;
            }
            finish_stream(stream);
            return;
        }
    }

    void consume(Stream& stream, unsigned char byte) {
        if (stream.corrupt) {
            return;
        }
        if (stream.header_len < kFrameHeaderBytes) {
            stream.header[stream.header_len++] = byte;
            if (stream.header_len == kFrameHeaderBytes) {
                std::memcpy(&stream.pending, stream.header,
                            sizeof(stream.pending));
                if (stream.pending.magic != kFrameMagic ||
                    stream.pending.version != kFrameVersion ||
                    stream.pending.length == 0 ||
                    stream.pending.length > kLineMax ||
                    stream.pending.source != stream.source ||
                    stream.pending.generation != stream.generation) {
                    stream.corrupt = true;
                    stream.header_len = 0;
                    return;
                }
                stream.line_len = 0;
            }
            return;
        }
        stream.line[stream.line_len++] = static_cast<char>(byte);
        if (stream.line_len == stream.pending.length) {
            if (fnv1a32(stream.line, stream.line_len) !=
                stream.pending.checksum) {
                stream.corrupt = true;
                stream.header_len = 0;
                stream.line_len = 0;
                return;
            }
            (void)write_line(stream.line, stream.line_len);
            ++stream.first_seq;
            stream.last_seq = stream.pending.seq;
            if (stream.pending.kind ==
                static_cast<uint16_t>(EventCode::SourceSummary)) {
                stream.saw_summary = true;
                stream.summary_last_seq = stream.pending.seq;
                stream.summary_produced = stream.pending.produced_total;
                stream.summary_dropped = stream.pending.dropped_total;
            }
            stream.header_len = 0;
            stream.line_len = 0;
        }
    }

    void finish_stream(Stream& stream) {
        if (stream.active) {
            stream.active = false;
            if (stream.header_len != 0 || stream.line_len != 0) {
                stream.saw_summary = false;
            }
            if (stream.fd >= 0) {
                (void)::close(stream.fd);
                stream.fd = -1;
            }
            closed_streams_.fetch_add(1, std::memory_order_acq_rel);
        }
    }

    void run() {
        while (!stop_.load(std::memory_order_acquire)) {
            merge_pending();
            drain_supervisor();

            struct pollfd descriptors[kMaxCollectorStreams];
            int mapping[kMaxCollectorStreams];
            int used = 0;
            for (int index = 0; index < stream_count_; ++index) {
                if (!streams_[index].active) {
                    continue;
                }
                descriptors[used].fd = streams_[index].fd;
                descriptors[used].events = POLLIN;
                descriptors[used].revents = 0;
                mapping[used] = index;
                ++used;
            }
            if (used > 0) {
                const int ready = ::poll(descriptors, static_cast<nfds_t>(used),
                                         10);
                if (ready > 0) {
                    for (int slot = 0; slot < used; ++slot) {
                        if (descriptors[slot].revents &
                            (POLLIN | POLLHUP | POLLERR | POLLNVAL)) {
                            read_stream(streams_[mapping[slot]]);
                        }
                    }
                }
            } else {
                sleep_milliseconds(5);
            }
        }
        merge_pending();
        drain_supervisor();
        for (int index = 0; index < stream_count_; ++index) {
            if (streams_[index].active) {
                finish_stream(streams_[index]);
            }
        }
    }

    SpscRing<Record> ring_;
    std::atomic<uint32_t> supervisor_dropped_{0};
    std::atomic<uint64_t> pending_{0};
    std::atomic<uint32_t> supervisor_seq_{0};
    std::atomic<uint64_t> bytes_{0};
    std::atomic<uint64_t> lines_{0};
    std::atomic<bool> failed_{false};
    std::atomic<bool> stop_{false};
    std::atomic<int> added_streams_{0};
    std::atomic<int> closed_streams_{0};

    mutable pthread_mutex_t mutex_;
    Pending pending_slots_[kMaxCollectorStreams];
    int pending_count_ = 0;
    Stream streams_[kMaxCollectorStreams];
    int stream_count_ = 0;

    int output_fd_ = -1;
    bool started_ = false;
    pthread_t thread_{};
    char run_id_[37]{};
    char boot_id_[37]{};
    uint32_t supervisor_dropped_reported_ = 0;
};

}  // namespace telemetry
}  // namespace rl
