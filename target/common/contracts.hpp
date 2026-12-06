#pragma once

/*
 * Frozen v1 data contracts (T03).
 *
 * Authoritative sources: docs/RESILIENCELAB_AGENT_PLAN_WINDOWS.md 4.1-4.5, 5.1.
 * The same functions back the fixed fixture verifier (rl-contract-check) and
 * the future local Gateway, so there is exactly one validator per surface.
 *
 * Parsing is deliberately strict and bounded: UTF-8 JSON only, no raw CR/NUL,
 * duplicate object keys rejected, NaN/Infinity rejected, JSON depth capped.
 * Original numeric tokens are retained so assertion thresholds are canonicalised
 * from their lexeme (never through a double round trip).
 */

#include <cstddef>
#include <cstdint>
#include <iosfwd>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "nlohmann/json.hpp"

namespace rl::contract {

using Json = nlohmann::json;

inline constexpr std::size_t kMaxFrameBytes = 65536;
inline constexpr std::size_t kMaxJsonTextBytes = 1024 * 1024;
inline constexpr std::size_t kMaxFixtureFileBytes = 8 * 1024 * 1024;
inline constexpr std::size_t kMaxJsonDepth = 32;
inline constexpr const char* kFixtureFileName = "contract-v1.ndjson";
inline constexpr const char* kFixtureFileNameP1 = "contract-p1.ndjson";

/* Validated JSON plus JSON Pointer -> raw numeric token. */
struct ParsedJson {
    Json value;
    std::map<std::string, std::string> number_lexemes;
};

/* Bounded strict JSON parse (no duplicate keys, no non-finite numbers). */
bool parse_strict_json(std::string_view text, ParsedJson& out, std::string& error);

/* Strict single-line protocol frame: one trailing LF, 65536 bytes max including LF. */
bool parse_frame(std::string_view wire, ParsedJson& out, std::string& error);

/* Exact Decimal normalisation of one JSON number token. Exponents are exact,
 * at most six fractional places survive, -0 becomes 0. */
std::optional<std::string> canonical_decimal(std::string_view lexeme);

/* Lowercase hex SHA-256. */
std::string sha256_hex(std::string_view bytes);

/* Event envelope + per-kind exact data key set (4.1). */
bool validate_event(const Json& event, std::string& error);

/* Protocol command or response shape (4.3), including independent START_RUN hash. */
bool validate_protocol_message(const ParsedJson& message, std::string& error);

/* YAML experiment DSL already converted to JSON (4.2). config_pointer locates the
 * config in ParsedJson::number_lexemes ("" for a root document). On success the
 * canonical bytes and SHA-256 are returned. */
bool validate_experiment(const ParsedJson& document, const std::string& config_pointer,
                         std::string& canonical, std::string& hash_hex, std::string& error);

/* Lifecycle transition [from, to] (4.5). */
bool validate_transition(const Json& pair, std::string& error);

/* Fixed fixture verifier. Prints one runner-compatible line per case. */
bool verify_fixture_text(std::string_view ndjson, std::ostream& out,
                         std::size_t& total_cases, bool& all_passed, std::string& error);
bool load_fixture_file(const std::string& file_name, std::string& text, std::string& error);

}  // namespace rl::contract
