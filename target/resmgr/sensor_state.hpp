#pragma once

// Bounded, self-expiring sample/fault state for the optional virtual sensor.
// Pure C++ so the resource manager glue stays a thin QNX layer.

#include "protocol.hpp"

#include <cstdint>

namespace rl::resmgr {

inline constexpr std::uint64_t kNanosecondsPerSecond = 1'000'000'000ULL;
inline constexpr int kNominalMinMmS = 8000;
inline constexpr int kNominalSpanMmS = 2001;
inline constexpr int kAnomalyMinMmS = 200000;
inline constexpr int kAnomalySpanMmS = 1000;

struct Sample {
    std::uint64_t seq;
    std::uint64_t ts_ns;
    std::int32_t speed_mm_s;
    FaultMode mode;
    std::uint32_t remaining_ms;
};

inline const char* mode_name(FaultMode mode) {
    switch (mode) {
        case FaultMode::Stale:
            return "stale";
        case FaultMode::Invalid:
            return "invalid";
        case FaultMode::Anomaly:
            return "anomaly";
        default:
            return "none";
    }
}

inline const char* status_name(FaultMode mode) {
    switch (mode) {
        case FaultMode::Stale:
            return "stale";
        case FaultMode::Invalid:
            return "invalid";
        default:
            return "valid";
    }
}

class SensorState {
   public:
    // Each call advances the sequence and returns one sample.  A due fault
    // expires here, so leaving a fault active can never outlive its deadline.
    Sample sample(std::uint64_t now_ns) {
        expire(now_ns);
        Sample result{};
        result.seq = ++seq_;
        result.mode = mode_;
        result.ts_ns = (mode_ == FaultMode::Stale) ? frozen_ts_ns_ : now_ns;
        switch (mode_) {
            case FaultMode::Invalid:
                result.speed_mm_s = 0;
                break;
            case FaultMode::Anomaly:
                result.speed_mm_s =
                    kAnomalyMinMmS + static_cast<int>(result.seq % kAnomalySpanMmS);
                break;
            default:
                result.speed_mm_s =
                    kNominalMinMmS + static_cast<int>((result.seq * 137) % kNominalSpanMmS);
                break;
        }
        result.remaining_ms = remaining_ms(now_ns);
        return result;
    }

    bool apply_fault(FaultMode mode, unsigned seconds, std::uint64_t now_ns) {
        if (mode == FaultMode::None || seconds == 0 || seconds > kMaxFaultSeconds) {
            return false;
        }
        mode_ = mode;
        deadline_ns_ = now_ns + seconds * kNanosecondsPerSecond;
        frozen_ts_ns_ = now_ns;
        return true;
    }

    void clear_fault() {
        mode_ = FaultMode::None;
        deadline_ns_ = 0;
        frozen_ts_ns_ = 0;
    }

    std::uint64_t seq() const { return seq_; }
    std::uint32_t remaining_ms(std::uint64_t now_ns) const {
        if (mode_ == FaultMode::None || now_ns >= deadline_ns_) {
            return 0;
        }
        return static_cast<std::uint32_t>(
            (deadline_ns_ - now_ns + 999'999ULL) / 1'000'000ULL);
    }

    // Returns a fault mode exactly once after it self-expired; the caller
    // prints the bounded-fault telemetry line.
    FaultMode take_expired() {
        const FaultMode expired = expired_;
        expired_ = FaultMode::None;
        return expired;
    }

   private:
    void expire(std::uint64_t now_ns) {
        if (mode_ != FaultMode::None && now_ns >= deadline_ns_) {
            expired_ = mode_;
            clear_fault();
        }
    }

    std::uint64_t seq_ = 0;
    FaultMode mode_ = FaultMode::None;
    FaultMode expired_ = FaultMode::None;
    std::uint64_t deadline_ns_ = 0;
    std::uint64_t frozen_ts_ns_ = 0;
};

}  // namespace rl::resmgr
