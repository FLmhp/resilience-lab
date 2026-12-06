/*
 * Frozen v1 contract validation, canonicalisation, and the fixed fixture
 * verifier.  See contracts.hpp for the bounded parsing rules.
 *
 * nlohmann/json v3.11.3 is vendored under target/vendor/nlohmann (MIT).
 */

#include "contracts.hpp"

#include <openssl/evp.h>

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <fstream>
#include <set>
#include <sstream>
#include <utility>

namespace rl::contract {
namespace {

bool fail(std::string& error, std::string message) {
    error = std::move(message);
    return false;
}

bool one_of(std::string_view value, std::initializer_list<std::string_view> set) {
    for (std::string_view item : set) {
        if (item == value) return true;
    }
    return false;
}

bool ascii_identifier(std::string_view value) {
    if (value.empty() || value.size() > 64) return false;
    const unsigned char first = static_cast<unsigned char>(value.front());
    if (first < 'a' || first > 'z') return false;
    for (unsigned char c : value) {
        const bool ok = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '-';
        if (!ok) return false;
    }
    return true;
}

bool uppercase_code(std::string_view value) {
    if (value.empty() || value.size() > 32) return false;
    for (std::size_t i = 0; i < value.size(); ++i) {
        const unsigned char c = static_cast<unsigned char>(value[i]);
        const bool ok = (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_';
        if (i == 0 && !(c >= 'A' && c <= 'Z')) return false;
        if (!ok) return false;
    }
    return true;
}

bool lowercase_uuid(std::string_view value) {
    if (value.size() != 36) return false;
    for (std::size_t i = 0; i < value.size(); ++i) {
        if (i == 8 || i == 13 || i == 18 || i == 23) {
            if (value[i] != '-') return false;
            continue;
        }
        const unsigned char c = static_cast<unsigned char>(value[i]);
        const bool hex = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
        if (!hex) return false;
    }
    return true;
}

bool sha256_text(std::string_view value) {
    if (value.size() != 64) return false;
    for (unsigned char c : value) {
        const bool hex = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
        if (!hex) return false;
    }
    return true;
}

/* ShortText: 1..256 Unicode characters, no C0 controls and no DEL. */
bool short_text(std::string_view value) {
    if (value.empty()) return false;
    std::size_t characters = 0;
    for (unsigned char c : value) {
        if (c < 0x20 || c == 0x7f) return false;
        if ((c & 0xc0) != 0x80) ++characters;
    }
    return characters <= 256;
}

bool bounded_text(std::string_view value, std::size_t min_length, std::size_t max_length) {
    std::size_t characters = 0;
    for (unsigned char c : value) {
        if ((c & 0xc0) != 0x80) ++characters;
    }
    return characters >= min_length && characters <= max_length;
}

bool check_keys(const Json& object, std::initializer_list<std::string_view> required,
                std::initializer_list<std::string_view> optional, std::string& error,
                const char* context) {
    if (!object.is_object()) return fail(error, std::string(context) + " must be an object");
    for (auto it = object.begin(); it != object.end(); ++it) {
        const std::string_view key = it.key();
        bool known = false;
        for (std::string_view candidate : required) known = known || candidate == key;
        for (std::string_view candidate : optional) known = known || candidate == key;
        if (!known) {
            return fail(error, std::string(context) + ": unknown key '" + std::string(key) + "'");
        }
    }
    for (std::string_view key : required) {
        if (!object.contains(std::string(key))) {
            return fail(error, std::string(context) + ": missing key '" + std::string(key) + "'");
        }
    }
    return true;
}

bool get_i64(const Json& object, const char* key, std::int64_t low, std::int64_t high,
             std::int64_t& out, std::string& error, const char* context) {
    const auto it = object.find(key);
    if (it == object.end()) {
        return fail(error, std::string(context) + ": missing key '" + key + "'");
    }
    const Json& value = *it;
    if (value.is_number_unsigned()) {
        const std::uint64_t raw = value.get<std::uint64_t>();
        if (high < 0 || raw > static_cast<std::uint64_t>(high) ||
            (low > 0 && raw < static_cast<std::uint64_t>(low))) {
            return fail(error, std::string(context) + ": '" + key + "' out of range");
        }
        out = static_cast<std::int64_t>(raw);
        return true;
    }
    if (value.is_number_integer()) {
        const std::int64_t raw = value.get<std::int64_t>();
        if (raw < low || raw > high) {
            return fail(error, std::string(context) + ": '" + key + "' out of range");
        }
        out = raw;
        return true;
    }
    return fail(error, std::string(context) + ": '" + key + "' must be an integer");
}

bool get_signed64(const Json& object, const char* key, std::int64_t& out, std::string& error,
                  const char* context) {
    const auto it = object.find(key);
    if (it == object.end()) {
        return fail(error, std::string(context) + ": missing key '" + key + "'");
    }
    const Json& value = *it;
    if (value.is_number_unsigned()) {
        const std::uint64_t raw = value.get<std::uint64_t>();
        if (raw > static_cast<std::uint64_t>(INT64_MAX)) {
            return fail(error, std::string(context) + ": '" + key + "' out of range");
        }
        out = static_cast<std::int64_t>(raw);
        return true;
    }
    if (value.is_number_integer()) {
        out = value.get<std::int64_t>();
        return true;
    }
    return fail(error, std::string(context) + ": '" + key + "' must be an integer");
}

bool get_string(const Json& object, const char* key, std::string& out, std::string& error,
                const char* context) {
    const auto it = object.find(key);
    if (it == object.end()) {
        return fail(error, std::string(context) + ": missing key '" + key + "'");
    }
    if (!it->is_string()) {
        return fail(error, std::string(context) + ": '" + key + "' must be a string");
    }
    out = it->get<std::string>();
    return true;
}

bool get_bool(const Json& object, const char* key, bool& out, std::string& error,
              const char* context) {
    const auto it = object.find(key);
    if (it == object.end()) {
        return fail(error, std::string(context) + ": missing key '" + key + "'");
    }
    if (!it->is_boolean()) {
        return fail(error, std::string(context) + ": '" + key + "' must be a boolean");
    }
    out = it->get<bool>();
    return true;
}

bool child_object(const Json& object, const char* key, const Json*& out, std::string& error,
                  const char* context) {
    const auto it = object.find(key);
    if (it == object.end()) {
        return fail(error, std::string(context) + ": missing key '" + key + "'");
    }
    if (!it->is_object()) {
        return fail(error, std::string(context) + ": '" + key + "' must be an object");
    }
    out = &*it;
    return true;
}

bool require_enum(const std::string& value, std::initializer_list<std::string_view> allowed,
                  std::string& error, const char* context) {
    if (!one_of(value, allowed)) {
        return fail(error, std::string(context) + ": illegal value '" + value + "'");
    }
    return true;
}

/* ---------- strict SAX builder ---------- */

class StrictBuilder final : public nlohmann::json_sax<Json> {
  public:
    bool null() override { return scalar(Json(nullptr)); }
    bool boolean(bool value) override { return scalar(Json(value)); }

    bool number_integer(Json::number_integer_t value) override {
        return number(Json(value), std::to_string(value));
    }
    bool number_unsigned(Json::number_unsigned_t value) override {
        return number(Json(value), std::to_string(value));
    }
    bool number_float(Json::number_float_t value, const Json::string_t& token) override {
        (void)value;
        return number(Json(value), token);
    }

    bool string(Json::string_t& value) override { return scalar(Json(std::move(value))); }

    bool binary(Json::binary_t&) override {
        return fail(error_, "binary JSON values are not accepted");
    }

    bool start_object(std::size_t) override { return start_container(true); }
    bool end_object() override { return end_container(true); }
    bool start_array(std::size_t) override { return start_container(false); }
    bool end_array() override { return end_container(false); }

    bool key(Json::string_t& value) override {
        if (frames_.empty() || !frames_.back().object) {
            return fail(error_, "object key outside object");
        }
        Frame& frame = frames_.back();
        if (!frame.keys.insert(value).second) {
            return fail(error_, "duplicate object key '" + value + "'");
        }
        frame.key = std::move(value);
        frame.key_ready = true;
        return true;
    }

    bool parse_error(std::size_t position, const std::string& last_token,
                     const nlohmann::detail::exception& exception) override {
        std::ostringstream message;
        message << "JSON parse error at byte " << position << ": " << exception.what();
        if (!last_token.empty()) message << " near '" << last_token << "'";
        return fail(error_, message.str());
    }

    bool ok() const { return !failed_; }
    const std::string& error() const { return error_; }
    Json take_root() { return std::move(root_); }
    std::map<std::string, std::string> take_lexemes() { return std::move(lexemes_); }

  private:
    struct Frame {
        Json container;
        bool object = false;
        bool key_ready = false;
        std::string key;
        std::size_t index = 0;
        std::set<std::string> keys;
        std::string path;
    };

    static constexpr std::size_t kMaxNodes = 200000;

    static std::string escape_pointer(std::string_view value) {
        std::string out;
        for (char c : value) {
            if (c == '~') {
                out += "~0";
            } else if (c == '/') {
                out += "~1";
            } else {
                out.push_back(c);
            }
        }
        return out;
    }

    std::string pending_path() const {
        const Frame& frame = frames_.back();
        if (frame.object) return frame.path + "/" + escape_pointer(frame.key);
        return frame.path + "/" + std::to_string(frame.index);
    }

    bool count_node() {
        if (++nodes_ > kMaxNodes) return fail(error_, "too many JSON values");
        return true;
    }

    bool scalar(Json value) {
        if (!count_node()) return false;
        if (frames_.empty()) {
            if (rooted_) return fail(error_, "multiple JSON roots");
            root_ = std::move(value);
            rooted_ = true;
            return true;
        }
        Frame& frame = frames_.back();
        if (frame.object) {
            if (!frame.key_ready) return fail(error_, "object value without key");
            const auto inserted = frame.container.emplace(frame.key, std::move(value));
            if (!inserted.second) return fail(error_, "duplicate object key '" + frame.key + "'");
            frame.key.clear();
            frame.key_ready = false;
        } else {
            frame.container.push_back(std::move(value));
            ++frame.index;
        }
        return true;
    }

    bool number(Json value, const std::string& token) {
        if (!frames_.empty()) lexemes_[pending_path()] = token;
        return scalar(std::move(value));
    }

    bool start_container(bool object) {
        if (frames_.size() >= kMaxJsonDepth) {
            return fail(error_, "JSON nesting exceeds " + std::to_string(kMaxJsonDepth));
        }
        if (!count_node()) return false;
        Frame frame;
        frame.container = object ? Json::object() : Json::array();
        frame.object = object;
        frame.path = frames_.empty() ? std::string() : pending_path();
        frames_.push_back(std::move(frame));
        return true;
    }

    bool end_container(bool object) {
        if (frames_.empty() || frames_.back().object != object) {
            return fail(error_, "unbalanced JSON container");
        }
        Frame frame = std::move(frames_.back());
        frames_.pop_back();
        if (frame.object && frame.key_ready) {
            return fail(error_, "object key without value");
        }
        if (frames_.empty()) {
            if (rooted_) return fail(error_, "multiple JSON roots");
            root_ = std::move(frame.container);
            rooted_ = true;
            return true;
        }
        Frame& parent = frames_.back();
        if (parent.object) {
            if (!parent.key_ready) return fail(error_, "object value without key");
            const auto inserted = parent.container.emplace(parent.key, std::move(frame.container));
            if (!inserted.second) return fail(error_, "duplicate object key '" + parent.key + "'");
            parent.key.clear();
            parent.key_ready = false;
        } else {
            parent.container.push_back(std::move(frame.container));
            ++parent.index;
        }
        return true;
    }

    std::vector<Frame> frames_;
    Json root_;
    bool rooted_ = false;
    bool failed_ = false;
    std::string error_;
    std::size_t nodes_ = 0;
    std::map<std::string, std::string> lexemes_;
};

bool has_raw_control(std::string_view text) {
    for (char c : text) {
        if (c == '\0' || c == '\r') return true;
    }
    return false;
}

/* ---------- canonical experiment emission ---------- */

std::string json_quote(std::string_view value) {
    std::string out;
    out.reserve(value.size() + 2);
    out.push_back('"');
    for (unsigned char c : value) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            case '\t': out += "\\t"; break;
            case '\r': out += "\\r"; break;
            default:
                if (c < 0x20) {
                    char buffer[7];
                    std::snprintf(buffer, sizeof(buffer), "\\u%04x", static_cast<unsigned>(c));
                    out += buffer;
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    out.push_back('"');
    return out;
}

struct Experiment {
    struct Assertion {
        std::string metric;
        std::string op;
        std::string value;
    };

    std::string name;
    std::string workload;
    std::string mode;
    std::int64_t seed = 0;
    std::int64_t duration_ms = 0;
    std::int64_t warmup_ms = 0;
    std::int64_t period_us = 0;
    std::int64_t deadline_us = 0;
    std::int64_t ipc_timeout_us = 0;
    std::int64_t max_sample_age_us = 0;
    bool has_fault = false;
    std::string fault_id;
    std::string fault_type;
    std::string fault_target;
    std::int64_t at_ms = 0;
    std::int64_t delay_ms = 0;
    std::int64_t hold_ms = 0;
    bool has_delay = false;
    std::int64_t intensity_percent = 0;
    std::int64_t fault_duration_ms = 0;
    std::vector<std::string> modes;
    bool restart = false;
    std::int64_t max_restarts = 0;
    std::int64_t backoff_ms = 0;
    std::int64_t stable_cycles = 0;
    std::vector<Assertion> assertions;
};

std::string emit_canonical(const Experiment& config) {
    std::string out;
    out.reserve(640);
    out += "{\"assertions\":[";
    for (std::size_t i = 0; i < config.assertions.size(); ++i) {
        if (i != 0) out.push_back(',');
        const Experiment::Assertion& assertion = config.assertions[i];
        out += "{\"metric\":" + json_quote(assertion.metric);
        out += ",\"op\":" + json_quote(assertion.op);
        out += ",\"value\":" + assertion.value;
        out.push_back('}');
    }
    out += "],\"fault\":";
    if (!config.has_fault) {
        out += "null";
    } else {
        out += "{\"at_ms\":" + std::to_string(config.at_ms);
        if (config.has_delay) {
            out += ",\"delay_ms\":" + std::to_string(config.delay_ms);
            out += ",\"hold_ms\":" + std::to_string(config.hold_ms);
        }
        if (config.fault_type == "cpu_load" || config.fault_type == "sensor_fault") {
            out += ",\"duration_ms\":" + std::to_string(config.fault_duration_ms);
        }
        out += ",\"id\":" + json_quote(config.fault_id);
        if (config.fault_type == "cpu_load") {
            out += ",\"intensity_percent\":" + std::to_string(config.intensity_percent);
        }
        if (config.fault_type == "sensor_fault") {
            out += ",\"modes\":[";
            for (std::size_t i = 0; i < config.modes.size(); ++i) {
                if (i != 0) out.push_back(',');
                out += json_quote(config.modes[i]);
            }
            out += "]";
        }
        out += ",\"target\":" + json_quote(config.fault_target);
        out += ",\"type\":" + json_quote(config.fault_type);
        out.push_back('}');
    }
    out += ",\"name\":" + json_quote(config.name);
    out += ",\"recovery\":{\"backoff_ms\":" + std::to_string(config.backoff_ms);
    out += ",\"max_restarts\":" + std::to_string(config.max_restarts);
    out += ",\"restart\":";
    out += config.restart ? "true" : "false";
    out += ",\"stable_cycles\":" + std::to_string(config.stable_cycles);
    out += "},\"run\":{\"deadline_us\":" + std::to_string(config.deadline_us);
    out += ",\"duration_ms\":" + std::to_string(config.duration_ms);
    out += ",\"ipc_timeout_us\":" + std::to_string(config.ipc_timeout_us);
    out += ",\"max_sample_age_us\":" + std::to_string(config.max_sample_age_us);
    out += ",\"mode\":" + json_quote(config.mode);
    out += ",\"period_us\":" + std::to_string(config.period_us);
    out += ",\"warmup_ms\":" + std::to_string(config.warmup_ms);
    out += "},\"schema_version\":1,\"seed\":" + std::to_string(config.seed);
    out += ",\"workload\":" + json_quote(config.workload) + "}";
    return out;
}

/* ---------- event data validators ---------- */

constexpr std::int64_t kMaxTime = INT64_MAX;

bool validate_source(const Json& value, const char* context, bool allow_gateway,
                     std::string& error) {
    if (!value.is_string()) return fail(error, std::string(context) + " must be a string");
    const std::string source = value.get<std::string>();
    if (allow_gateway) {
        return require_enum(source,
                            {"sensor", "fusion", "control", "supervisor", "gateway", "cpuload"},
                            error, context);
    }
    return require_enum(source, {"sensor", "fusion", "control", "supervisor", "cpuload"}, error,
                        context);
}

bool validate_service(const Json& data, std::string& error, const char* context) {
    std::string service;
    if (!get_string(data, "service", service, error, context)) return false;
    return require_enum(service, {"sensor", "fusion", "control", "supervisor", "cpuload"}, error,
                        context);
}

bool validate_reason(const Json& data, std::string& error, const char* context) {
    std::string reason;
    if (!get_string(data, "reason", reason, error, context)) return false;
    if (!short_text(reason)) {
        return fail(error, std::string(context) + ": reason must be 1..256 characters without controls");
    }
    return true;
}

bool validate_optional_uuid(const Json& data, const char* key, std::string& error,
                            const char* context) {
    const auto it = data.find(key);
    if (it == data.end() || it->is_null()) return true;
    if (!it->is_string() || !lowercase_uuid(it->get<std::string>())) {
        return fail(error, std::string(context) + ": '" + key + "' must be a lowercase UUID");
    }
    return true;
}

bool validate_event_data(const std::string& kind, const Json& data, std::int64_t mono_us,
                         std::string& error) {
    if (!data.is_object()) return fail(error, "event.data must be an object");

    if (kind == "RUN_START") {
        if (!check_keys(data, {"config_hash", "mode", "start_us", "duration_us",
                               "expected_sources", "environment_id"}, {}, error, "data"))
            return false;
        std::string hash;
        if (!get_string(data, "config_hash", hash, error, "data")) return false;
        if (!sha256_text(hash)) return fail(error, "data.config_hash must be lowercase SHA-256");
        std::string mode, environment;
        if (!get_string(data, "mode", mode, error, "data")) return false;
        if (!require_enum(mode, {"protected", "unprotected"}, error, "data.mode")) return false;
        std::int64_t start = 0, duration = 0;
        if (!get_i64(data, "start_us", 0, kMaxTime, start, error, "data")) return false;
        if (!get_i64(data, "duration_us", 1, 60000000, duration, error, "data")) return false;
        const auto sources = data.find("expected_sources");
        if (sources == data.end() || !sources->is_array() || sources->empty() ||
            sources->size() > 5)
            return fail(error, "data.expected_sources must be 1..5 sources");
        std::set<std::string> seen;
        for (const Json& source : *sources) {
            if (!validate_source(source, "data.expected_sources", true, error)) return false;
            if (!seen.insert(source.get<std::string>()).second)
                return fail(error, "data.expected_sources must be unique");
        }
        if (!get_string(data, "environment_id", environment, error, "data")) return false;
        if (!ascii_identifier(environment))
            return fail(error, "data.environment_id must be an ASCII identifier");
        return true;
    }

    if (kind == "RUN_END") {
        if (!check_keys(data, {"status", "end_us", "cleanup_ok", "expected_cycles",
                               "source_summaries"}, {}, error, "data"))
            return false;
        std::string status;
        if (!get_string(data, "status", status, error, "data")) return false;
        if (!require_enum(status, {"COMPLETED", "ABORTED", "ERROR"}, error, "data.status"))
            return false;
        std::int64_t end = 0, cycles = 0;
        if (!get_i64(data, "end_us", 0, kMaxTime, end, error, "data")) return false;
        if (!get_i64(data, "expected_cycles", 0, kMaxTime, cycles, error, "data")) return false;
        bool cleanup = false;
        if (!get_bool(data, "cleanup_ok", cleanup, error, "data")) return false;
        const auto summaries = data.find("source_summaries");
        if (summaries == data.end() || !summaries->is_array() || summaries->size() > 5)
            return fail(error, "data.source_summaries must be an array of at most 5 entries");
        for (const Json& summary : *summaries) {
            if (!check_keys(summary, {"source_id", "first_seq", "last_seq", "produced",
                                      "dropped", "generation"}, {}, error, "data.source_summaries"))
                return false;
            if (!validate_source(summary.at("source_id"), "source_summaries.source_id", true, error))
                return false;
            std::int64_t first = 0, last = 0, produced = 0, dropped = 0, generation = 0;
            if (!get_i64(summary, "first_seq", 1, kMaxTime, first, error, "source_summaries"))
                return false;
            if (!get_i64(summary, "last_seq", 1, kMaxTime, last, error, "source_summaries"))
                return false;
            if (last < first) return fail(error, "source_summaries.last_seq must be >= first_seq");
            if (!get_i64(summary, "produced", 0, kMaxTime, produced, error, "source_summaries"))
                return false;
            if (!get_i64(summary, "dropped", 0, kMaxTime, dropped, error, "source_summaries"))
                return false;
            if (!get_i64(summary, "generation", 1, kMaxTime, generation, error, "source_summaries"))
                return false;
        }
        return true;
    }

    if (kind == "SOURCE_SUMMARY") {
        if (!check_keys(data, {"first_seq", "last_seq", "produced", "dropped", "generation"}, {},
                        error, "data"))
            return false;
        std::int64_t first = 0, last = 0, produced = 0, dropped = 0, generation = 0;
        if (!get_i64(data, "first_seq", 1, kMaxTime, first, error, "data")) return false;
        if (!get_i64(data, "last_seq", 1, kMaxTime, last, error, "data")) return false;
        if (last < first) return fail(error, "data.last_seq must be >= first_seq");
        if (!get_i64(data, "produced", 0, kMaxTime, produced, error, "data")) return false;
        if (!get_i64(data, "dropped", 0, kMaxTime, dropped, error, "data")) return false;
        if (!get_i64(data, "generation", 1, kMaxTime, generation, error, "data")) return false;
        return true;
    }

    if (kind == "PROCESS_STARTED" || kind == "PROCESS_EXITED") {
        if (kind == "PROCESS_STARTED") {
            if (!check_keys(data, {"service", "generation", "pid"}, {}, error, "data")) return false;
        } else {
            if (!check_keys(data, {"service", "generation", "pid", "exit_status"}, {}, error,
                            "data"))
                return false;
            std::int64_t status = 0;
            if (!get_signed64(data, "exit_status", status, error, "data")) return false;
        }
        if (!validate_service(data, error, "data")) return false;
        std::int64_t generation = 0, pid = 0;
        if (!get_i64(data, "generation", 1, kMaxTime, generation, error, "data")) return false;
        if (!get_i64(data, "pid", 1, kMaxTime, pid, error, "data")) return false;
        return true;
    }

    if (kind == "HEARTBEAT" || kind == "HEALTH_CHANGED") {
        if (!check_keys(data, {"service", "generation", "state", "reason"}, {}, error, "data"))
            return false;
        if (!validate_reason(data, error, "data")) return false;
        if (!validate_service(data, error, "data")) return false;
        std::int64_t generation = 0;
        if (!get_i64(data, "generation", 1, kMaxTime, generation, error, "data")) return false;
        std::string state;
        if (!get_string(data, "state", state, error, "data")) return false;
        return require_enum(state,
                            {"STARTING", "RUNNING", "EXITED", "RESTARTING", "LATCHED_FAILED"},
                            error, "data.state");
    }

    if (kind == "FAULT_REQUESTED" || kind == "FAULT_APPLIED" || kind == "FAULT_CLEARED") {
        if (kind == "FAULT_APPLIED") {
            if (!check_keys(data, {"fault_id", "type", "target", "reason", "actual_time_us"}, {},
                            error, "data"))
                return false;
        } else {
            if (!check_keys(data, {"fault_id", "type", "target", "reason"}, {}, error, "data"))
                return false;
        }
        std::string id, type, target;
        if (!get_string(data, "fault_id", id, error, "data")) return false;
        if (!ascii_identifier(id)) return fail(error, "data.fault_id must be an ASCII identifier");
        if (!get_string(data, "type", type, error, "data")) return false;
        if (!require_enum(type, {"process_crash", "ipc_delay", "cpu_load", "sensor_fault"}, error,
                          "data.type"))
            return false;
        if (!get_string(data, "target", target, error, "data")) return false;
        if (!require_enum(target, {"fusion", "sensor", "cpuload"}, error, "data.target"))
            return false;
        if (!validate_reason(data, error, "data")) return false;
        if (kind == "FAULT_APPLIED") {
            std::int64_t applied = 0;
            if (!get_i64(data, "actual_time_us", 0, kMaxTime, applied, error, "data")) return false;
        }
        return true;
    }

    if (kind == "IPC_RESULT") {
        if (!check_keys(data, {"request_id", "peer", "elapsed_us", "result"}, {"errno"}, error,
                        "data"))
            return false;
        std::string request, result;
        if (!get_string(data, "request_id", request, error, "data")) return false;
        if (!lowercase_uuid(request)) return fail(error, "data.request_id must be a UUID");
        if (!validate_source(data.at("peer"), "data.peer", false, error)) return false;
        std::int64_t elapsed = 0;
        if (!get_i64(data, "elapsed_us", 0, kMaxTime, elapsed, error, "data")) return false;
        if (!get_string(data, "result", result, error, "data")) return false;
        if (!uppercase_code(result))
            return fail(error, "data.result must be an uppercase code");
        const auto err = data.find("errno");
        const bool errno_present = err != data.end() && !err->is_null();
        std::int64_t errno_value = 0;
        if (errno_present && !get_signed64(data, "errno", errno_value, error, "data"))
            return false;
        if (result == "OK" && errno_present)
            return fail(error, "data.errno must be absent when result is OK");
        if (result != "OK" && !errno_present)
            return fail(error, "data.errno is required when result is not OK");
        return true;
    }

    if (kind == "CONTROL_CYCLE") {
        if (!check_keys(data, {"cycle_index", "release_us", "start_us", "finish_us", "deadline_us",
                               "output_mode", "output_valid"},
                        {"request_id", "sample_age_us", "speed_mm_s"}, error, "data"))
            return false;
        std::int64_t cycle = 0, release = 0, start = 0, finish = 0, deadline = 0;
        if (!get_i64(data, "cycle_index", 0, kMaxTime, cycle, error, "data")) return false;
        if (!get_i64(data, "release_us", 0, kMaxTime, release, error, "data")) return false;
        if (!get_i64(data, "start_us", 0, kMaxTime, start, error, "data")) return false;
        if (!get_i64(data, "finish_us", 0, kMaxTime, finish, error, "data")) return false;
        if (!get_i64(data, "deadline_us", 0, kMaxTime, deadline, error, "data")) return false;
        std::string mode;
        if (!get_string(data, "output_mode", mode, error, "data")) return false;
        if (!require_enum(mode, {"NORMAL", "DEGRADED", "UNAVAILABLE"}, error, "data.output_mode"))
            return false;
        bool valid = false;
        if (!get_bool(data, "output_valid", valid, error, "data")) return false;
        if (!validate_optional_uuid(data, "request_id", error, "data")) return false;
        const auto age = data.find("sample_age_us");
        if (age != data.end() && !age->is_null()) {
            std::int64_t age_value = 0;
            if (!get_i64(data, "sample_age_us", 0, kMaxTime, age_value, error, "data")) return false;
        }
        const auto speed = data.find("speed_mm_s");
        const bool speed_present = speed != data.end() && !speed->is_null();
        std::int64_t speed_value = 0;
        if (speed_present &&
            !get_i64(data, "speed_mm_s", 0, kMaxTime, speed_value, error, "data"))
            return false;
        if (mode == "DEGRADED") {
            if (!speed_present)
                return fail(error, "DEGRADED control cycles must report speed_mm_s=0");
            if (speed_value != 0)
                return fail(error, "DEGRADED control cycles must report speed_mm_s=0");
        }
        if (mono_us != finish) return fail(error, "CONTROL_CYCLE mono_us must equal data.finish_us");
        return true;
    }

    if (kind == "CYCLE_SKIPPED") {
        if (!check_keys(data, {"first_cycle_index", "count", "reason"}, {}, error, "data"))
            return false;
        std::int64_t first = 0, count = 0;
        if (!get_i64(data, "first_cycle_index", 0, kMaxTime, first, error, "data")) return false;
        if (!get_i64(data, "count", 1, kMaxTime, count, error, "data")) return false;
        return validate_reason(data, error, "data");
    }

    if (kind == "FALLBACK_ENTER" || kind == "FALLBACK_EXIT") {
        if (!check_keys(data, {"reason", "service", "cycle_index"}, {}, error, "data")) return false;
        if (!validate_reason(data, error, "data")) return false;
        if (!validate_service(data, error, "data")) return false;
        std::int64_t cycle = 0;
        return get_i64(data, "cycle_index", 0, kMaxTime, cycle, error, "data");
    }

    if (kind == "RECOVERY_STARTED" || kind == "RECOVERY_STABLE" || kind == "RECOVERY_FAILED") {
        if (!check_keys(data, {"service", "generation", "reason"}, {"fault_id"}, error, "data"))
            return false;
        if (!validate_service(data, error, "data")) return false;
        std::int64_t generation = 0;
        if (!get_i64(data, "generation", 1, kMaxTime, generation, error, "data")) return false;
        if (!validate_reason(data, error, "data")) return false;
        const auto fault = data.find("fault_id");
        if (fault != data.end() && !fault->is_null()) {
            if (!fault->is_string() || !ascii_identifier(fault->get<std::string>()))
                return fail(error, "data.fault_id must be an ASCII identifier");
        }
        return true;
    }

    if (kind == "TELEMETRY_DROPPED") {
        if (!check_keys(data, {"source", "count", "reason"}, {}, error, "data")) return false;
        if (!validate_source(data.at("source"), "data.source", true, error)) return false;
        std::int64_t count = 0;
        if (!get_i64(data, "count", 1, kMaxTime, count, error, "data")) return false;
        return validate_reason(data, error, "data");
    }

    if (kind == "CLEANUP_RESULT") {
        if (!check_keys(data, {"remaining_workloads", "active_faults", "status"}, {}, error,
                        "data"))
            return false;
        std::int64_t remaining = 0, active = 0;
        if (!get_i64(data, "remaining_workloads", 0, kMaxTime, remaining, error, "data"))
            return false;
        if (!get_i64(data, "active_faults", 0, kMaxTime, active, error, "data")) return false;
        std::string status;
        if (!get_string(data, "status", status, error, "data")) return false;
        if (!uppercase_code(status))
            return fail(error, "data.status must be an uppercase code");
        return true;
    }

    if (kind == "CPU_LOAD") {
        if (!check_keys(data,
                        {"intensity_percent", "window_ms", "busy_us", "wall_us",
                         "measured_percent"},
                        {}, error, "data"))
            return false;
        std::int64_t intensity = 0, window = 0, busy = 0, wall = 0;
        if (!get_i64(data, "intensity_percent", 1, 100, intensity, error, "data")) return false;
        if (!get_i64(data, "window_ms", 0, 60000, window, error, "data")) return false;
        if (!get_i64(data, "busy_us", 0, kMaxTime, busy, error, "data")) return false;
        if (!get_i64(data, "wall_us", 1, kMaxTime, wall, error, "data")) return false;
        const auto measured = data.find("measured_percent");
        if (measured == data.end() || !measured->is_number())
            return fail(error, "data.measured_percent must be a number");
        const double percent = measured->get<double>();
        if (!(percent >= 0.0 && percent <= 100.0))
            return fail(error, "data.measured_percent must be within 0..100");
        if (busy > wall) return fail(error, "data.busy_us must not exceed data.wall_us");
        return true;
    }

    if (kind == "SENSOR_FAULT") {
        if (!check_keys(data, {"mode", "active", "cycle_index", "reason"}, {}, error, "data"))
            return false;
        std::string mode;
        if (!get_string(data, "mode", mode, error, "data")) return false;
        if (!require_enum(mode,
                          {"stale_timestamp", "invalid_status", "bounded_value_anomaly",
                           "delayed_update"},
                          error, "data.mode"))
            return false;
        bool active = false;
        if (!get_bool(data, "active", active, error, "data")) return false;
        std::int64_t cycle = 0;
        if (!get_i64(data, "cycle_index", 0, kMaxTime, cycle, error, "data")) return false;
        return validate_reason(data, error, "data");
    }

    return fail(error, "unknown event kind '" + kind + "'");
}

const std::set<std::string>& event_kinds() {
    static const std::set<std::string> kinds = {
        "RUN_START",       "RUN_END",          "SOURCE_SUMMARY", "PROCESS_STARTED",
        "PROCESS_EXITED",  "HEARTBEAT",        "HEALTH_CHANGED", "FAULT_REQUESTED",
        "FAULT_APPLIED",   "FAULT_CLEARED",    "IPC_RESULT",     "CONTROL_CYCLE",
        "CYCLE_SKIPPED",   "FALLBACK_ENTER",   "FALLBACK_EXIT",  "RECOVERY_STARTED",
        "RECOVERY_STABLE", "RECOVERY_FAILED",  "TELEMETRY_DROPPED", "CLEANUP_RESULT",
        "CPU_LOAD",        "SENSOR_FAULT"};
    return kinds;
}

bool validate_run_state(const Json& value, std::string& error, const char* context) {
    if (!value.is_string()) return fail(error, std::string(context) + " must be a string");
    return require_enum(value.get<std::string>(),
                        {"QUEUED", "CONNECTING", "RUNNING", "COLLECTING", "VERIFYING",
                         "COMPLETED", "ABORTED", "ERROR"},
                        error, context);
}

bool validate_protocol_command(const Json& message, const std::string& type,
                               const ParsedJson& parsed, std::string& error) {
    if (type == "HELLO") {
        if (!check_keys(message, {"v", "type", "request_id", "token", "client_id"}, {}, error,
                        "HELLO"))
            return false;
        std::string request, token, client;
        if (!get_string(message, "request_id", request, error, "HELLO")) return false;
        if (!lowercase_uuid(request)) return fail(error, "HELLO.request_id must be a UUID");
        if (!get_string(message, "token", token, error, "HELLO")) return false;
        if (!bounded_text(token, 1, 256))
            return fail(error, "HELLO.token must be 1..256 characters");
        if (!get_string(message, "client_id", client, error, "HELLO")) return false;
        if (!lowercase_uuid(client)) return fail(error, "HELLO.client_id must be a UUID");
        return true;
    }

    if (type == "PING") {
        if (!check_keys(message, {"v", "type", "request_id"}, {}, error, "PING")) return false;
        std::string request;
        if (!get_string(message, "request_id", request, error, "PING")) return false;
        if (!lowercase_uuid(request)) return fail(error, "PING.request_id must be a UUID");
        return true;
    }

    if (type == "START_RUN" || type == "GET_STATUS" || type == "STOP_RUN") {
        if (type == "START_RUN") {
            if (!check_keys(message, {"v", "type", "request_id", "run_id", "payload"}, {}, error,
                            "START_RUN"))
                return false;
        } else {
            if (!check_keys(message, {"v", "type", "request_id", "run_id"}, {}, error, type.c_str()))
                return false;
        }
        std::string request, run;
        if (!get_string(message, "request_id", request, error, type.c_str())) return false;
        if (!lowercase_uuid(request))
            return fail(error, type + ".request_id must be a UUID");
        if (!get_string(message, "run_id", run, error, type.c_str())) return false;
        if (!lowercase_uuid(run)) return fail(error, type + ".run_id must be a UUID");
        if (type != "START_RUN") return true;

        const auto payload_it = message.find("payload");
        if (payload_it == message.end() || !payload_it->is_object())
            return fail(error, "START_RUN.payload must be an object");
        const Json& payload = *payload_it;
        if (!check_keys(payload, {"config", "config_hash"}, {}, error, "START_RUN.payload"))
            return false;
        std::string claimed;
        if (!get_string(payload, "config_hash", claimed, error, "START_RUN.payload")) return false;
        if (!sha256_text(claimed))
            return fail(error, "START_RUN.payload.config_hash must be lowercase SHA-256");
        std::string canonical, computed;
        if (!validate_experiment(parsed, "/payload/config", canonical, computed, error))
            return false;
        if (computed != claimed)
            return fail(error, "START_RUN config_hash does not match the canonical config");
        if (canonical.size() > kMaxFrameBytes)
            return fail(error, "START_RUN canonical config exceeds the frame bound");
        return true;
    }

    if (type == "GET_EVENTS") {
        if (!check_keys(message, {"v", "type", "request_id", "run_id", "payload"}, {}, error,
                        "GET_EVENTS"))
            return false;
        std::string request, run;
        if (!get_string(message, "request_id", request, error, "GET_EVENTS")) return false;
        if (!lowercase_uuid(request)) return fail(error, "GET_EVENTS.request_id must be a UUID");
        if (!get_string(message, "run_id", run, error, "GET_EVENTS")) return false;
        if (!lowercase_uuid(run)) return fail(error, "GET_EVENTS.run_id must be a UUID");
        const auto payload_it = message.find("payload");
        if (payload_it == message.end() || !payload_it->is_object())
            return fail(error, "GET_EVENTS.payload must be an object");
        const Json& payload = *payload_it;
        if (!check_keys(payload, {"cursor", "limit"}, {}, error, "GET_EVENTS.payload"))
            return false;
        std::int64_t cursor = 0, limit = 0;
        if (!get_i64(payload, "cursor", 0, kMaxTime, cursor, error, "GET_EVENTS.payload"))
            return false;
        if (!get_i64(payload, "limit", 1, 1000, limit, error, "GET_EVENTS.payload"))
            return false;
        return true;
    }

    return fail(error, "unknown command type '" + type + "'");
}

bool validate_protocol_response(const Json& message, const std::string& type,
                                std::string& error) {
    if (type == "HELLO_ACK") {
        if (!check_keys(message,
                        {"v", "type", "request_id", "boot_id", "session_id", "qnx_version",
                         "capabilities"},
                        {}, error, "HELLO_ACK"))
            return false;
        std::string request, boot, session, version;
        if (!get_string(message, "request_id", request, error, "HELLO_ACK")) return false;
        if (!lowercase_uuid(request)) return fail(error, "HELLO_ACK.request_id must be a UUID");
        if (!get_string(message, "boot_id", boot, error, "HELLO_ACK")) return false;
        if (!lowercase_uuid(boot)) return fail(error, "HELLO_ACK.boot_id must be a UUID");
        if (!get_string(message, "session_id", session, error, "HELLO_ACK")) return false;
        if (!lowercase_uuid(session)) return fail(error, "HELLO_ACK.session_id must be a UUID");
        if (!get_string(message, "qnx_version", version, error, "HELLO_ACK")) return false;
        if (!short_text(version))
            return fail(error, "HELLO_ACK.qnx_version must be 1..256 characters without controls");
        const auto capabilities = message.find("capabilities");
        if (capabilities == message.end() || !capabilities->is_array() ||
            capabilities->size() > 64)
            return fail(error, "HELLO_ACK.capabilities must be an array of at most 64 entries");
        std::set<std::string> seen;
        for (const Json& capability : *capabilities) {
            if (!capability.is_string() || !ascii_identifier(capability.get<std::string>()))
                return fail(error, "HELLO_ACK.capabilities entries must be identifiers");
            if (!seen.insert(capability.get<std::string>()).second)
                return fail(error, "HELLO_ACK.capabilities must be unique");
        }
        return true;
    }

    if (type == "ACK") {
        if (!check_keys(message, {"v", "type", "request_id", "run_id", "ok", "status"}, {}, error,
                        "ACK"))
            return false;
        std::string request, run;
        if (!get_string(message, "request_id", request, error, "ACK")) return false;
        if (!lowercase_uuid(request)) return fail(error, "ACK.request_id must be a UUID");
        if (!get_string(message, "run_id", run, error, "ACK")) return false;
        if (!lowercase_uuid(run)) return fail(error, "ACK.run_id must be a UUID");
        bool ok = false;
        if (!get_bool(message, "ok", ok, error, "ACK")) return false;
        if (!ok) return fail(error, "ACK.ok must be true");
        const auto status = message.find("status");
        if (status == message.end()) return fail(error, "ACK: missing key 'status'");
        return validate_run_state(*status, error, "ACK.status");
    }

    if (type == "PONG") {
        if (!check_keys(message, {"v", "type", "request_id"}, {}, error, "PONG")) return false;
        std::string request;
        if (!get_string(message, "request_id", request, error, "PONG")) return false;
        if (!lowercase_uuid(request)) return fail(error, "PONG.request_id must be a UUID");
        return true;
    }

    if (type == "ERROR") {
        if (!check_keys(message, {"v", "type", "request_id", "ok", "error"}, {"run_id"}, error,
                        "ERROR"))
            return false;
        std::string request;
        if (!get_string(message, "request_id", request, error, "ERROR")) return false;
        if (!lowercase_uuid(request)) return fail(error, "ERROR.request_id must be a UUID");
        bool ok = true;
        if (!get_bool(message, "ok", ok, error, "ERROR")) return false;
        if (ok) return fail(error, "ERROR.ok must be false");
        const auto detail = message.find("error");
        if (detail == message.end() || !detail->is_object())
            return fail(error, "ERROR.error must be an object");
        if (!check_keys(*detail, {"code", "message", "retryable"}, {}, error, "ERROR.error"))
            return false;
        std::string code, text;
        if (!get_string(*detail, "code", code, error, "ERROR.error")) return false;
        if (!uppercase_code(code)) return fail(error, "ERROR.error.code must be an uppercase code");
        if (!get_string(*detail, "message", text, error, "ERROR.error")) return false;
        if (!short_text(text))
            return fail(error, "ERROR.error.message must be 1..256 characters without controls");
        bool retryable = false;
        if (!get_bool(*detail, "retryable", retryable, error, "ERROR.error")) return false;
        const auto run = message.find("run_id");
        if (run != message.end() && !run->is_null()) {
            if (!run->is_string() || !lowercase_uuid(run->get<std::string>()))
                return fail(error, "ERROR.run_id must be a UUID");
        }
        return true;
    }

    if (type == "EVENT") {
        if (!check_keys(message, {"v", "type", "request_id", "run_id", "cursor", "event"}, {},
                        error, "EVENT"))
            return false;
        std::string request, run;
        if (!get_string(message, "request_id", request, error, "EVENT")) return false;
        if (!lowercase_uuid(request)) return fail(error, "EVENT.request_id must be a UUID");
        if (!get_string(message, "run_id", run, error, "EVENT")) return false;
        if (!lowercase_uuid(run)) return fail(error, "EVENT.run_id must be a UUID");
        std::int64_t cursor = 0;
        if (!get_i64(message, "cursor", 0, kMaxTime, cursor, error, "EVENT")) return false;
        const auto event = message.find("event");
        if (event == message.end()) return fail(error, "EVENT: missing key 'event'");
        if (!validate_event(*event, error)) return false;
        const auto event_run = event->find("run_id");
        if (event_run == event->end() || !event_run->is_string() ||
            event_run->get<std::string>() != run)
            return fail(error, "EVENT.event.run_id must match the frame run_id");
        return true;
    }

    if (type == "EVENTS_END") {
        if (!check_keys(message, {"v", "type", "request_id", "run_id", "next_cursor", "has_more"},
                        {}, error, "EVENTS_END"))
            return false;
        std::string request, run;
        if (!get_string(message, "request_id", request, error, "EVENTS_END")) return false;
        if (!lowercase_uuid(request)) return fail(error, "EVENTS_END.request_id must be a UUID");
        if (!get_string(message, "run_id", run, error, "EVENTS_END")) return false;
        if (!lowercase_uuid(run)) return fail(error, "EVENTS_END.run_id must be a UUID");
        std::int64_t cursor = 0;
        if (!get_i64(message, "next_cursor", 0, kMaxTime, cursor, error, "EVENTS_END"))
            return false;
        bool more = false;
        return get_bool(message, "has_more", more, error, "EVENTS_END");
    }

    return fail(error, "unknown response type '" + type + "'");
}

/* ---------- fixture helpers ---------- */

enum class FixtureKind { Experiment, Event, Frame, Transition, YamlSubset };

const char* kind_name(FixtureKind kind) {
    switch (kind) {
        case FixtureKind::Experiment: return "experiment";
        case FixtureKind::Event: return "event";
        case FixtureKind::Frame: return "frame";
        case FixtureKind::Transition: return "transition";
        case FixtureKind::YamlSubset: return "yaml_subset";
    }
    return "unknown";
}

bool parse_kind(const std::string& text, FixtureKind& kind) {
    if (text == "experiment") kind = FixtureKind::Experiment;
    else if (text == "event") kind = FixtureKind::Event;
    else if (text == "frame") kind = FixtureKind::Frame;
    else if (text == "transition") kind = FixtureKind::Transition;
    else if (text == "yaml_subset") kind = FixtureKind::YamlSubset;
    else return false;
    return true;
}

struct FixtureCase {
    std::string id;
    FixtureKind kind = FixtureKind::Experiment;
    bool accept = false;
    std::string wire;
    std::optional<std::string> canonical;
    std::optional<std::string> sha256;
    std::optional<std::int64_t> pad_to;
};

struct Outcome {
    bool accepted = false;
    bool has_canonical = false;
    std::string canonical;
    std::string hash;
};

Outcome evaluate(const FixtureCase& fixture, std::string& detail) {
    Outcome outcome;
    std::string wire = fixture.wire;
    if (fixture.pad_to) {
        const std::int64_t target = *fixture.pad_to;
        if (wire.empty() || wire.back() != '\n' ||
            static_cast<std::int64_t>(wire.size()) > target) {
            detail = "pad_to requires a shorter LF-terminated wire";
            return outcome;
        }
        wire.insert(wire.size() - 1, static_cast<std::size_t>(target - wire.size()), ' ');
    }

    if (fixture.kind == FixtureKind::Frame) {
        ParsedJson parsed;
        if (!parse_frame(wire, parsed, detail)) return outcome;
        if (!validate_protocol_message(parsed, detail)) return outcome;
        outcome.accepted = true;
        if (parsed.value.contains("type") && parsed.value.at("type") == "START_RUN") {
            std::string canonical, hash;
            std::string ignored;
            if (validate_experiment(parsed, "/payload/config", canonical, hash, ignored)) {
                outcome.has_canonical = true;
                outcome.canonical = std::move(canonical);
                outcome.hash = std::move(hash);
            }
        }
        return outcome;
    }

    ParsedJson parsed;
    if (!parse_strict_json(wire, parsed, detail)) return outcome;

    if (fixture.kind == FixtureKind::Event) {
        outcome.accepted = validate_event(parsed.value, detail);
        return outcome;
    }
    if (fixture.kind == FixtureKind::Transition) {
        outcome.accepted = validate_transition(parsed.value, detail);
        return outcome;
    }

    /* experiment and yaml_subset (JSON-form YAML) share full DSL validation */
    std::string canonical, hash;
    outcome.accepted = validate_experiment(parsed, "", canonical, hash, detail);
    if (outcome.accepted) {
        outcome.has_canonical = true;
        outcome.canonical = std::move(canonical);
        outcome.hash = std::move(hash);
    }
    return outcome;
}

}  // namespace

/* ---------- public API ---------- */

bool parse_strict_json(std::string_view text, ParsedJson& out, std::string& error) {
    if (text.size() > kMaxJsonTextBytes) return fail(error, "JSON document exceeds size bound");
    if (has_raw_control(text)) return fail(error, "raw CR/NUL is not permitted");
    StrictBuilder builder;
    const bool parsed = Json::sax_parse(text, &builder, Json::input_format_t::json, true, false);
    if (!parsed || !builder.ok()) {
        return fail(error, builder.error().empty() ? "invalid JSON" : builder.error());
    }
    out.value = builder.take_root();
    out.number_lexemes = builder.take_lexemes();
    return true;
}

bool parse_frame(std::string_view wire, ParsedJson& out, std::string& error) {
    if (wire.size() > kMaxFrameBytes)
        return fail(error, "frame exceeds 65536 bytes including LF");
    if (wire.empty()) return fail(error, "empty frame");
    if (wire.back() != '\n') return fail(error, "frame must end with exactly one LF");
    if (wire.find('\n') != wire.size() - 1) return fail(error, "frame must be a single line");
    if (has_raw_control(wire)) return fail(error, "raw CR/NUL is not permitted");
    return parse_strict_json(wire.substr(0, wire.size() - 1), out, error);
}

std::optional<std::string> canonical_decimal(std::string_view lexeme) {
    std::size_t i = 0;
    bool negative = false;
    if (i < lexeme.size() && lexeme[i] == '-') {
        negative = true;
        ++i;
    }
    if (i >= lexeme.size()) return std::nullopt;

    const std::size_t integer_start = i;
    if (lexeme[i] == '0') {
        ++i;
        if (i < lexeme.size() && std::isdigit(static_cast<unsigned char>(lexeme[i])))
            return std::nullopt;
    } else if (lexeme[i] >= '1' && lexeme[i] <= '9') {
        while (i < lexeme.size() && std::isdigit(static_cast<unsigned char>(lexeme[i]))) ++i;
    } else {
        return std::nullopt;
    }

    std::string digits(lexeme.substr(integer_start, i - integer_start));
    std::size_t fraction_length = 0;
    if (i < lexeme.size() && lexeme[i] == '.') {
        ++i;
        const std::size_t fraction_start = i;
        while (i < lexeme.size() && std::isdigit(static_cast<unsigned char>(lexeme[i]))) ++i;
        if (i == fraction_start) return std::nullopt;
        fraction_length = i - fraction_start;
        digits.append(lexeme.substr(fraction_start, fraction_length));
    }

    std::int64_t exponent = 0;
    if (i < lexeme.size() && (lexeme[i] == 'e' || lexeme[i] == 'E')) {
        ++i;
        bool exponent_negative = false;
        if (i < lexeme.size() && (lexeme[i] == '+' || lexeme[i] == '-')) {
            exponent_negative = lexeme[i] == '-';
            ++i;
        }
        const std::size_t exponent_start = i;
        while (i < lexeme.size() && std::isdigit(static_cast<unsigned char>(lexeme[i]))) ++i;
        if (i == exponent_start || i - exponent_start > 9) return std::nullopt;
        exponent = 0;
        for (std::size_t k = exponent_start; k < i; ++k)
            exponent = exponent * 10 + (lexeme[k] - '0');
        if (exponent_negative) exponent = -exponent;
    }
    if (i != lexeme.size()) return std::nullopt;

    std::int64_t scale = exponent - static_cast<std::int64_t>(fraction_length);
    const std::size_t first_nonzero = digits.find_first_not_of('0');
    if (first_nonzero == std::string::npos) return std::string("0");
    digits.erase(0, first_nonzero);
    if (digits.size() > 4096) return std::nullopt;
    while (!digits.empty() && digits.back() == '0') {
        digits.pop_back();
        ++scale;
    }
    if (digits.empty()) return std::string("0");

    std::string out;
    if (scale >= 0) {
        if (digits.size() + static_cast<std::size_t>(scale) > 4096) return std::nullopt;
        out = digits;
        out.append(static_cast<std::size_t>(scale), '0');
    } else {
        const std::int64_t fraction_digits = -scale;
        if (fraction_digits > 6) return std::nullopt;
        const std::size_t count = static_cast<std::size_t>(fraction_digits);
        if (digits.size() <= count) {
            out = "0.";
            out.append(count - digits.size(), '0');
            out += digits;
        } else {
            const std::size_t split = digits.size() - count;
            out = digits.substr(0, split);
            out.push_back('.');
            out += digits.substr(split);
        }
        while (!out.empty() && out.back() == '0') out.pop_back();
        if (!out.empty() && out.back() == '.') out.pop_back();
    }
    if (negative && out != "0") out.insert(out.begin(), '-');
    return out;
}

std::string sha256_hex(std::string_view bytes) {
    unsigned char digest[EVP_MAX_MD_SIZE];
    unsigned int length = 0;
    EVP_MD_CTX* context = EVP_MD_CTX_new();
    if (context == nullptr) return std::string();
    const bool ok = EVP_DigestInit_ex(context, EVP_sha256(), nullptr) == 1 &&
                    EVP_DigestUpdate(context, bytes.data(), bytes.size()) == 1 &&
                    EVP_DigestFinal_ex(context, digest, &length) == 1;
    EVP_MD_CTX_free(context);
    if (!ok || length != 32) return std::string();
    static const char* kHex = "0123456789abcdef";
    std::string out;
    out.reserve(64);
    for (unsigned int i = 0; i < length; ++i) {
        out.push_back(kHex[digest[i] >> 4]);
        out.push_back(kHex[digest[i] & 0x0f]);
    }
    return out;
}

bool validate_event(const Json& event, std::string& error) {
    if (!check_keys(event,
                    {"schema_version", "event_id", "run_id", "target_boot_id", "source_id",
                     "generation", "seq", "mono_us", "kind", "severity", "data"},
                    {}, error, "event"))
        return false;

    std::int64_t version = 0;
    if (!get_i64(event, "schema_version", 1, 2, version, error, "event")) return false;

    std::string run_id, boot_id, source, kind, severity;
    if (!get_string(event, "run_id", run_id, error, "event")) return false;
    if (!lowercase_uuid(run_id)) return fail(error, "event.run_id must be a lowercase UUID");
    if (!get_string(event, "target_boot_id", boot_id, error, "event")) return false;
    if (!lowercase_uuid(boot_id))
        return fail(error, "event.target_boot_id must be a lowercase UUID");
    if (!get_string(event, "source_id", source, error, "event")) return false;
    if (!require_enum(source,
                      {"sensor", "fusion", "control", "supervisor", "gateway", "cpuload"}, error,
                      "event.source_id"))
        return false;
    std::int64_t generation = 0, seq = 0, mono_us = 0;
    if (!get_i64(event, "generation", 1, kMaxTime, generation, error, "event")) return false;
    if (!get_i64(event, "seq", 1, kMaxTime, seq, error, "event")) return false;
    if (!get_i64(event, "mono_us", 0, kMaxTime, mono_us, error, "event")) return false;
    if (!get_string(event, "kind", kind, error, "event")) return false;
    if (event_kinds().find(kind) == event_kinds().end())
        return fail(error, "event.kind is unknown");
    const bool version_two_kind = kind == "CPU_LOAD" || kind == "SENSOR_FAULT";
    if (version_two_kind ? version != 2 : version != 1)
        return fail(error, "event.schema_version does not match the event kind");
    if (!get_string(event, "severity", severity, error, "event")) return false;
    if (!require_enum(severity, {"INFO", "WARN", "ERROR"}, error, "event.severity")) return false;

    std::string event_id;
    if (!get_string(event, "event_id", event_id, error, "event")) return false;
    const std::string expected =
        run_id + "/" + source + "/" + std::to_string(generation) + "/" + std::to_string(seq);
    if (event_id != expected)
        return fail(error, "event.event_id must be run_id/source_id/generation/seq");

    const auto data = event.find("data");
    if (data == event.end()) return fail(error, "event: missing key 'data'");
    return validate_event_data(kind, *data, mono_us, error);
}

bool validate_protocol_message(const ParsedJson& message, std::string& error) {
    const Json& root = message.value;
    if (!root.is_object()) return fail(error, "frame must be a JSON object");
    std::int64_t version = 0;
    if (!get_i64(root, "v", 1, 1, version, error, "frame")) return false;
    std::string type;
    if (!get_string(root, "type", type, error, "frame")) return false;

    if (one_of(type, {"HELLO", "PING", "START_RUN", "GET_STATUS", "STOP_RUN", "GET_EVENTS"})) {
        return validate_protocol_command(root, type, message, error);
    }
    if (one_of(type, {"HELLO_ACK", "ACK", "PONG", "ERROR", "EVENT", "EVENTS_END"})) {
        return validate_protocol_response(root, type, error);
    }
    return fail(error, "unknown protocol type '" + type + "'");
}

bool validate_transition(const Json& pair, std::string& error) {
    if (!pair.is_array() || pair.size() != 2)
        return fail(error, "transition must be a two-element array");
    if (!pair[0].is_string() || !pair[1].is_string())
        return fail(error, "transition states must be strings");
    const std::string from = pair[0].get<std::string>();
    const std::string to = pair[1].get<std::string>();
    const auto known = [](const std::string& state) {
        return one_of(state, {"QUEUED", "CONNECTING", "RUNNING", "COLLECTING", "VERIFYING",
                              "COMPLETED", "ABORTED", "ERROR"});
    };
    if (!known(from)) return fail(error, "unknown source state '" + from + "'");
    if (!known(to)) return fail(error, "unknown target state '" + to + "'");
    if (from == to) return fail(error, "same-state transitions are not permitted");
    if (from == "COMPLETED" || from == "ABORTED" || from == "ERROR")
        return fail(error, "terminal states have no outgoing transitions");
    if (to == "ABORTED" || to == "ERROR") return true;
    if (from == "QUEUED" && to == "CONNECTING") return true;
    if (from == "CONNECTING" && to == "RUNNING") return true;
    if (from == "RUNNING" && to == "COLLECTING") return true;
    if (from == "COLLECTING" && to == "VERIFYING") return true;
    if (from == "VERIFYING" && to == "COMPLETED") return true;
    return fail(error, "illegal lifecycle transition " + from + " -> " + to);
}

bool validate_experiment(const ParsedJson& document, const std::string& config_pointer,
                         std::string& canonical, std::string& hash_hex, std::string& error) {
    const Json* config = &document.value;
    if (!config_pointer.empty()) {
        try {
            config = &document.value.at(Json::json_pointer(config_pointer));
        } catch (const std::exception&) {
            return fail(error, "experiment config pointer is not present");
        }
    }
    if (!config->is_object()) return fail(error, "experiment config must be an object");

    Experiment parsed;
    if (!check_keys(*config,
                    {"schema_version", "name", "workload", "seed", "run", "fault", "recovery",
                     "assertions"},
                    {}, error, "experiment"))
        return false;

    std::int64_t version = 0;
    if (!get_i64(*config, "schema_version", 1, 1, version, error, "experiment")) return false;
    if (!get_string(*config, "name", parsed.name, error, "experiment")) return false;
    if (!ascii_identifier(parsed.name))
        return fail(error, "experiment.name must be an ASCII identifier");
    if (!get_string(*config, "workload", parsed.workload, error, "experiment")) return false;
    if (parsed.workload != "virtual_sdv")
        return fail(error, "experiment.workload must be 'virtual_sdv'");
    if (!get_i64(*config, "seed", 0, 4294967295LL, parsed.seed, error, "experiment")) return false;

    const Json* run = nullptr;
    if (!child_object(*config, "run", run, error, "experiment")) return false;
    if (!check_keys(*run,
                    {"duration_ms", "warmup_ms", "period_us", "deadline_us", "mode",
                     "ipc_timeout_us", "max_sample_age_us"},
                    {}, error, "experiment.run"))
        return false;
    if (!get_i64(*run, "duration_ms", 1, 60000, parsed.duration_ms, error, "experiment.run"))
        return false;
    if (!get_i64(*run, "warmup_ms", 0, parsed.duration_ms - 1, parsed.warmup_ms, error,
                 "experiment.run"))
        return false;
    if (!get_i64(*run, "period_us", 10000, 10000, parsed.period_us, error, "experiment.run"))
        return false;
    if (!get_i64(*run, "deadline_us", 10000, 10000, parsed.deadline_us, error, "experiment.run"))
        return false;
    if (!get_string(*run, "mode", parsed.mode, error, "experiment.run")) return false;
    if (!require_enum(parsed.mode, {"protected", "unprotected"}, error, "experiment.run.mode"))
        return false;
    const std::int64_t timeout = parsed.mode == "protected" ? 3000 : 30000;
    if (!get_i64(*run, "ipc_timeout_us", timeout, timeout, parsed.ipc_timeout_us, error,
                 "experiment.run"))
        return false;
    if (!get_i64(*run, "max_sample_age_us", 60000, 60000, parsed.max_sample_age_us, error,
                 "experiment.run"))
        return false;

    const auto fault_it = config->find("fault");
    if (fault_it == config->end()) return fail(error, "experiment: missing key 'fault'");
    if (!fault_it->is_null()) {
        const Json& fault = *fault_it;
        if (!fault.is_object()) return fail(error, "experiment.fault must be null or an object");
        const std::string hint = fault.contains("type") && fault.at("type").is_string()
                                     ? fault.at("type").get<std::string>()
                                     : std::string();
        if (hint == "ipc_delay") {
            if (!check_keys(fault, {"id", "type", "target", "at_ms", "delay_ms", "hold_ms"}, {},
                            error, "experiment.fault"))
                return false;
        } else if (hint == "cpu_load") {
            if (!check_keys(fault,
                            {"id", "type", "target", "at_ms", "intensity_percent", "duration_ms"},
                            {}, error, "experiment.fault"))
                return false;
        } else if (hint == "sensor_fault") {
            if (!check_keys(fault, {"id", "type", "target", "at_ms", "duration_ms", "modes"}, {},
                            error, "experiment.fault"))
                return false;
        } else {
            if (!check_keys(fault, {"id", "type", "target", "at_ms"}, {}, error, "experiment.fault"))
                return false;
        }
        if (!get_string(fault, "id", parsed.fault_id, error, "experiment.fault")) return false;
        if (!ascii_identifier(parsed.fault_id))
            return fail(error, "experiment.fault.id must be an ASCII identifier");
        if (!get_string(fault, "type", parsed.fault_type, error, "experiment.fault")) return false;
        if (!require_enum(parsed.fault_type,
                          {"process_crash", "ipc_delay", "cpu_load", "sensor_fault"}, error,
                          "experiment.fault.type"))
            return false;
        if (!get_string(fault, "target", parsed.fault_target, error, "experiment.fault"))
            return false;
        const char* expected_target = parsed.fault_type == "cpu_load"
                                          ? "cpuload"
                                          : parsed.fault_type == "sensor_fault" ? "sensor" : "fusion";
        if (parsed.fault_target != expected_target)
            return fail(error, std::string("experiment.fault.target must be '") + expected_target +
                                   "'");
        if (!get_i64(fault, "at_ms", parsed.warmup_ms, parsed.duration_ms - 1, parsed.at_ms, error,
                     "experiment.fault"))
            return false;
        if (parsed.fault_type == "ipc_delay") {
            if (!get_i64(fault, "delay_ms", 1, 30, parsed.delay_ms, error, "experiment.fault"))
                return false;
            if (!get_i64(fault, "hold_ms", 1, 2000, parsed.hold_ms, error, "experiment.fault"))
                return false;
            if (parsed.at_ms + parsed.hold_ms > parsed.duration_ms)
                return fail(error, "experiment.fault window runs past duration_ms");
            parsed.has_delay = true;
        } else if (parsed.fault_type == "cpu_load") {
            if (!get_i64(fault, "intensity_percent", 1, 100, parsed.intensity_percent, error,
                         "experiment.fault"))
                return false;
            if (!get_i64(fault, "duration_ms", 1, 30000, parsed.fault_duration_ms, error,
                         "experiment.fault"))
                return false;
            if (parsed.at_ms + parsed.fault_duration_ms > parsed.duration_ms)
                return fail(error, "experiment.fault window runs past duration_ms");
        } else if (parsed.fault_type == "sensor_fault") {
            if (!get_i64(fault, "duration_ms", 1, 5000, parsed.fault_duration_ms, error,
                         "experiment.fault"))
                return false;
            const auto modes_it = fault.find("modes");
            if (modes_it == fault.end() || !modes_it->is_array() || modes_it->empty() ||
                modes_it->size() > 4)
                return fail(error, "experiment.fault.modes must contain 1..4 modes");
            std::set<std::string> seen_modes;
            for (const Json& mode : *modes_it) {
                if (!mode.is_string())
                    return fail(error, "experiment.fault.modes entries must be strings");
                const std::string value = mode.get<std::string>();
                if (!one_of(value, {"stale_timestamp", "invalid_status",
                                    "bounded_value_anomaly", "delayed_update"}))
                    return fail(error, "experiment.fault.modes: illegal mode '" + value + "'");
                if (!seen_modes.insert(value).second)
                    return fail(error, "experiment.fault.modes must be unique");
                parsed.modes.push_back(value);
            }
            if (parsed.at_ms + parsed.fault_duration_ms > parsed.duration_ms)
                return fail(error, "experiment.fault window runs past duration_ms");
            if (parsed.fault_duration_ms <
                static_cast<std::int64_t>(50) * static_cast<std::int64_t>(parsed.modes.size()))
                return fail(error, "experiment.fault.duration_ms gives a mode less than 50 ms");
        }
        parsed.has_fault = true;
    }

    const Json* recovery = nullptr;
    if (!child_object(*config, "recovery", recovery, error, "experiment")) return false;
    if (!check_keys(*recovery, {"restart", "max_restarts", "backoff_ms", "stable_cycles"}, {},
                    error, "experiment.recovery"))
        return false;
    if (!get_bool(*recovery, "restart", parsed.restart, error, "experiment.recovery"))
        return false;
    if (!get_i64(*recovery, "max_restarts", 0, 3, parsed.max_restarts, error,
                 "experiment.recovery"))
        return false;
    if (!parsed.restart && parsed.max_restarts != 0)
        return fail(error, "experiment.recovery.max_restarts must be 0 when restart is false");
    if (parsed.restart) {
        if (parsed.max_restarts < 1)
            return fail(error, "experiment.recovery.max_restarts must be 1..3 when restart is true");
    }
    if (parsed.mode == "unprotected" && parsed.restart)
        return fail(error, "restart is disabled in unprotected mode");
    if (parsed.has_fault &&
        (parsed.fault_type == "cpu_load" || parsed.fault_type == "sensor_fault") &&
        (parsed.restart || parsed.max_restarts != 0))
        return fail(error, "experiment.recovery.restart must be false for bounded P1 faults");
    if (!get_i64(*recovery, "backoff_ms", 100, 100, parsed.backoff_ms, error,
                 "experiment.recovery"))
        return false;
    if (!get_i64(*recovery, "stable_cycles", 3, 3, parsed.stable_cycles, error,
                 "experiment.recovery"))
        return false;

    const auto assertions_it = config->find("assertions");
    if (assertions_it == config->end() || !assertions_it->is_array() ||
        assertions_it->empty() || assertions_it->size() > 4)
        return fail(error, "experiment.assertions must contain 1..4 entries");
    std::set<std::string> metrics;
    const Json& assertions = *assertions_it;
    for (std::size_t i = 0; i < assertions.size(); ++i) {
        const Json& assertion = assertions[i];
        if (!check_keys(assertion, {"metric", "op", "value"}, {}, error, "experiment.assertions"))
            return false;
        Experiment::Assertion parsed_assertion;
        if (!get_string(assertion, "metric", parsed_assertion.metric, error,
                        "experiment.assertions"))
            return false;
        if (!one_of(parsed_assertion.metric,
                    {"control.deadline_miss_rate", "control.valid_output_rate",
                     "recovery.duration_ms", "telemetry.required_dropped",
                     "control.latency_p95_us", "control.jitter_p99_us",
                     "control.degraded_rate", "load.measured_percent"}))
            return fail(error, "experiment.assertions metric is not registered");
        if (!metrics.insert(parsed_assertion.metric).second)
            return fail(error, "experiment.assertions metrics must be unique");
        if (parsed_assertion.metric == "recovery.duration_ms" &&
            (!parsed.has_fault || parsed.mode == "unprotected"))
            return fail(error, "recovery.duration_ms is not allowed for this experiment");
        if (!get_string(assertion, "op", parsed_assertion.op, error, "experiment.assertions"))
            return false;
        if (!one_of(parsed_assertion.op, {"==", "<=", ">=", "<", ">"}))
            return fail(error, "experiment.assertions op is not registered");
        const auto value = assertion.find("value");
        if (value == assertion.end() || !value->is_number())
            return fail(error, "experiment.assertions.value must be a JSON number");
        const std::string pointer =
            config_pointer + "/assertions/" + std::to_string(i) + "/value";
        const auto lexeme = document.number_lexemes.find(pointer);
        if (lexeme == document.number_lexemes.end())
            return fail(error, "experiment.assertions.value lexeme is unavailable");
        const auto normalized = canonical_decimal(lexeme->second);
        if (!normalized)
            return fail(error, "experiment.assertions.value needs at most six fractional places");
        parsed_assertion.value = *normalized;
        parsed.assertions.push_back(std::move(parsed_assertion));
    }

    canonical = emit_canonical(parsed);
    hash_hex = sha256_hex(canonical);
    if (hash_hex.empty()) return fail(error, "SHA-256 implementation failed");
    return true;
}

bool load_fixture_file(const std::string& file_name, std::string& text, std::string& error) {
    if (file_name != kFixtureFileName && file_name != kFixtureFileNameP1)
        return fail(error, "fixture name must be 'contract-v1.ndjson' or 'contract-p1.ndjson'");
    std::ifstream input(file_name, std::ios::binary);
    if (!input) return fail(error, "cannot open fixed fixture file " + file_name);
    input.seekg(0, std::ios::end);
    const std::streamoff length = input.tellg();
    if (length < 0 || static_cast<std::uint64_t>(length) > kMaxFixtureFileBytes)
        return fail(error, "fixture file exceeds size bound");
    input.seekg(0, std::ios::beg);
    text.resize(static_cast<std::size_t>(length));
    if (length > 0) {
        input.read(&text[0], length);
        if (!input) return fail(error, "failed to read fixture file");
    }
    return true;
}

bool verify_fixture_text(std::string_view ndjson, std::ostream& out,
                         std::size_t& total_cases, bool& all_passed, std::string& error) {
    total_cases = 0;
    all_passed = true;
    std::set<std::string> ids;
    std::size_t offset = 0;
    while (offset < ndjson.size()) {
        const std::size_t newline = ndjson.find('\n', offset);
        const std::size_t end = newline == std::string_view::npos ? ndjson.size() : newline;
        const std::string_view line = ndjson.substr(offset, end - offset);
        offset = newline == std::string_view::npos ? end : end + 1;
        if (line.empty()) {
            if (offset >= ndjson.size()) break;
            return fail(error, "empty fixture line");
        }

        ParsedJson document;
        std::string detail;
        if (!parse_strict_json(line, document, detail))
            return fail(error, "fixture line is not strict JSON: " + detail);
        const Json& entry = document.value;
        if (!check_keys(entry, {"id", "kind", "accept", "wire"},
                        {"canonical", "sha256", "pad_to"}, detail, "fixture"))
            return fail(error, detail);

        FixtureCase fixture;
        if (!get_string(entry, "id", fixture.id, detail, "fixture"))
            return fail(error, detail);
        if (!ascii_identifier(fixture.id)) return fail(error, "fixture id must be an identifier");
        if (!ids.insert(fixture.id).second)
            return fail(error, "duplicate fixture id '" + fixture.id + "'");
        std::string kind;
        if (!get_string(entry, "kind", kind, detail, "fixture")) return fail(error, detail);
        if (!parse_kind(kind, fixture.kind)) return fail(error, "unknown fixture kind '" + kind + "'");
        if (!get_bool(entry, "accept", fixture.accept, detail, "fixture"))
            return fail(error, detail);
        if (!get_string(entry, "wire", fixture.wire, detail, "fixture"))
            return fail(error, detail);
        if (entry.contains("canonical")) {
            if (!entry.at("canonical").is_string())
                return fail(error, "fixture canonical must be a string");
            fixture.canonical = entry.at("canonical").get<std::string>();
        }
        if (entry.contains("sha256")) {
            std::string hash;
            if (!get_string(entry, "sha256", hash, detail, "fixture")) return fail(error, detail);
            if (!sha256_text(hash)) return fail(error, "fixture sha256 must be lowercase SHA-256");
            fixture.sha256 = hash;
        }
        if (entry.contains("pad_to")) {
            std::int64_t target = 0;
            if (!get_i64(entry, "pad_to", 1, kMaxTime, target, detail, "fixture"))
                return fail(error, detail);
            fixture.pad_to = target;
        }

        ++total_cases;
        const Outcome outcome = evaluate(fixture, detail);
        bool passed = fixture.accept == outcome.accepted;
        if (passed && fixture.accept && fixture.canonical) {
            if (!outcome.has_canonical || outcome.canonical != *fixture.canonical) {
                passed = false;
                detail = "canonical bytes do not match the fixture";
            }
        }
        if (passed && fixture.accept && fixture.sha256) {
            if (!outcome.has_canonical || outcome.hash != *fixture.sha256) {
                passed = false;
                detail = "canonical SHA-256 does not match the fixture";
            }
        }
        if (!passed) all_passed = false;

        out << "T03 contract case id=" << fixture.id << " kind=" << kind_name(fixture.kind)
            << " expected=" << (fixture.accept ? "ACCEPT" : "REJECT")
            << " observed=" << (outcome.accepted ? "ACCEPT" : "REJECT")
            << " result=" << (passed ? "PASS" : "FAIL") << "\n";
        if (!passed && !detail.empty()) {
            std::fprintf(stderr, "fixture %s: %s\n", fixture.id.c_str(), detail.c_str());
        }
    }
    if (total_cases == 0) return fail(error, "fixture file is empty");
    return true;
}

}  // namespace rl::contract
