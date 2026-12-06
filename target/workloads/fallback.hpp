#pragma once

/*
 * Pure control fallback.  No I/O, no clock, no shared state: the caller
 * decides when the real output is unusable and substitutes this value.
 */

#include <cstdint>

namespace rl {

enum class OutputState : int32_t {
    Normal = 1,
    Degraded = 2,
    Unavailable = 3,
};

struct ControlOutput {
    int32_t speed_mm_s;
    OutputState state;
    bool output_valid;
};

inline ControlOutput fallback() {
    ControlOutput output;
    output.speed_mm_s = 0;
    output.state = OutputState::Degraded;
    output.output_valid = true;
    return output;
}

}  // namespace rl
