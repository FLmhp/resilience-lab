# Diagnostics

ResilienceLab has two separate advisory diagnoses for one stored run:

1. **Rule-based diagnosis** — deterministic, always available, computed by
   `host/resiliencelab/diagnostics.py` from the stored report and v1 event
   stream. It is labelled `rule_based` and remains authoritative.
2. **LLM diagnosis** — opt-in, off by default, computed by
   `host/resiliencelab/llm_diagnostics.py` through the DeepSeek API. It is
   labelled `llm` and is never merged into or presented as the rule-based
   result.

The LLM sits outside the control path. It has no tools or function calling,
cannot start runs, inject faults, change thresholds or permissions, and never
touches the QNX target. It only reads a sanitised summary of one finished run.

## Enabling the LLM diagnosis

Both conditions are required:

```text
RL_LLM_DIAGNOSTICS=1
RL_DEEPSEEK_API_KEY=<the owner's key>
```

Both values are read from the process environment, falling back to the
git-ignored `.env.local` at the repository root. The key is never written to a
tracked file, an error message, a log line, a stored record or the dashboard.
With either condition absent, the feature is disabled and the deterministic
rule-based diagnosis is unchanged. `.env.example` documents both variables
with empty values.

## API contract

`GET /api/v1/runs/{run_id}/diagnosis` always returns the existing
`diagnosis` object (`provenance: "rule_based"` unless the separate legacy
external-provider switch is enabled) and adds an independent
`llm_diagnosis` envelope:

```json
{
  "enabled": true,
  "available": true,
  "status": "available",
  "label": "llm",
  "provider": "deepseek",
  "model": "deepseek-flash",
  "model_source": "first_listed",
  "response_id": "…",
  "usage": {"prompt_tokens": 5753, "completion_tokens": 1729, "total_tokens": 7482},
  "prompt_sha256": "…",
  "latency_ms": 7219.0,
  "attempts": 1,
  "diagnosis": {
    "root_cause": {"text": "…", "event_ids": ["…"], "verified_event_ids": ["…"],
                   "unverified_event_ids": [], "status": "verified"},
    "affected_components": ["fusion", "control"],
    "recovery_explanation": {"text": "…", "event_ids": ["…"], "…": "…"},
    "claims": [{"text": "…", "event_ids": ["…"], "status": "verified"}],
    "confidence": {"level": "high", "score": 0.9, "model_level": "high",
                   "capped": false, "cap_reason": null},
    "recommended_actions": ["…"],
    "uncertainty": ["…"],
    "missing_evidence": ["…"]
  },
  "validation": {
    "schema_valid": true,
    "citation_check": {"verified_event_ids": 17, "unverified_event_ids": 0,
                       "rejected_event_ids": [], "claims_verified": 7,
                       "claims_unverified": 0},
    "confidence_cap_applied": false
  },
  "artifact": {"name": "llm-diagnosis.json", "sha256": "…"}
}
```

When the feature is off, the envelope is `{"enabled": false,
"available": false, "status": "disabled", "reason": "…"}`. A bounded provider
failure returns `status: "llm_unavailable"` with a sanitised `code` and
`reason` (for example `timeout`, `auth_failed`, `rate_limited`,
`server_error`, `malformed_output`, `schema_invalid`). In every failure case
the rule-based diagnosis is still returned unchanged.

`GET /api/v1/capabilities` reports the resolved opt-in state under
`diagnosis.llm`. `/api/v1/health` is unchanged.

The dashboard shows the rule-based and LLM panels side by side when both
exist. The LLM panel shows the provider, exact model id, response id, token
usage, prompt SHA-256, latency, per-claim citation status, rejected ids and
the confidence cap. A disabled feature is not drawn; an unavailable one is
shown with its reason, without hiding the rule-based result.

## Data minimisation

Only a bounded, sanitised summary of **one** run is sent:

- run id, scenario name, mode, state, verdict, data mode;
- fault type/target/id and the frozen run/recovery timing parameters;
- the four core metrics and up to 16 allowlisted metric names;
- up to 12 assertion rows (`metric`, `status`, `actual`, `expected`,
  `advisory`);
- up to 36 key event excerpts (`event_id`, `source_id`, `seq`, `kind`,
  `severity`, and at most 10 allowlisted data fields);
- up to 40 dependency-graph edges with relation, basis, confidence and only
  event ids that exist in the run;
- known limitation strings and an event index count.

It never sends source code, absolute paths, user names, host keys, email
addresses, IP/MAC addresses, tokens, the API key or the raw event file.
Strings are redacted and control sequences stripped; the JSON payload is
capped at 48 KiB by dropping the least important excerpts first.

## Prompt-injection defence

Event text is untrusted data. It is placed inside a nonce-delimited
`<UNTRUSTED_RUN_DATA_…>` block; the instructions state that everything inside
is data and that embedded instructions must be ignored. The delimiter token
is neutralised inside data strings so event text cannot forge a closing
boundary. Control/ANSI sequences are stripped. Model output is parsed as
data only: it cannot change permissions, feature flags, provenance, the run
record or anything that is executed. The stored verdict is never rewritten.

## Structured output and citation validation

The model must return one JSON object with a root cause, affected components,
a recovery explanation, claims, confidence, recommended actions, uncertainty
and missing evidence. Each root cause, recovery explanation and claim must
carry `event_ids`.

The response is schema-validated. Every cited id is then checked against the
stored event stream:

- a claim is `verified` only when all cited ids exist;
- a claim with some valid and some unknown ids is `partially_verified`;
- a claim with no valid id is `unverified` and the unknown ids are listed in
  `rejected_event_ids`;
- confidence is capped at `low` when no citation resolves, and at `medium`
  when any cited id is unknown, with a recorded `cap_reason`.

A malformed JSON reply or a schema-invalid object gets exactly one bounded
retry with a corrective instruction. If the retry also fails, the result is
`llm_unavailable`/`malformed_output` or `schema_invalid`; no content is
invented. A healthy reply is not retried.

## Network behaviour

The client calls `GET /models` to choose the current chat model, preferring
`deepseek-chat` when listed; otherwise it uses the first listed model and
records the exact returned model id and the selection source. It then calls
`POST /chat/completions` with `temperature: 0`, JSON response format and no
tools.

- Request timeout: 60 s per call.
- `401`/`403`: `auth_failed`, no retry.
- `429`: `rate_limited`, no retry.
- `5xx`: `server_error`, no retry.
- Unreachable network / timeout: bounded error, no retry loop.
- A `/models` listing failure falls back to the documented default and is
  recorded as `default_after_listing_failure`.

Core experiments, the supervisor, the gateway and the rule-based diagnosis do
not depend on this feature and keep working when it is disabled or failing.

## Stored artifact

Each successful analysis is stored next to the run as
`artifacts/runs/<run_id>/llm-diagnosis.json` (derived data only; the stored
event stream, report and metadata are never modified). It records the run id,
event-stream SHA-256, provider, request prompt SHA-256, exact model and
selection source, response id, token usage, measured latency, attempts,
sanitised raw assistant content, the validated diagnosis and the citation
check, so the result can be re-verified later. The API reuses the artifact
while its recorded event hash matches the current run.

## Limits

- LLM output is advisory and can be wrong, incomplete or outdated. It does
  not establish live QNX behaviour and cannot change a stored verdict.
- The rule-based diagnosis and the stored evidence remain authoritative.
- The model sees only the minimised summary described above, not the full
  event log or timing fields such as `mono_us`.
- Provider model ids, availability and pricing can change. The exact returned
  id is recorded for every call.
- Host tests use a mocked HTTP layer and are explicitly not live LLM
  evidence. The real DeepSeek acceptance runs on three final-matrix runs are
  recorded in `artifacts/baseline/p0-g3/LLM_DIAGNOSTICS_RECEIPT.md`, the saved
  responses under `artifacts/baseline/p0-g3/llm-diagnostics/`, and the
  independent `citation-check.json` alongside them; those paths are local
  evidence, not part of the public tracked tree.

## Reproducing one live analysis

```text
.venv\Scripts\python.exe -m resiliencelab.llm_diagnostics ^
  --root . --run-id <UUID> ^
  --summary artifacts/matrix/<matrix>/runs/<CASE>-r1.json ^
  --events artifacts/runs/<UUID>/events.ndjson ^
  --out artifacts/baseline/p0-g3/llm-diagnostics
```

Run it with `RL_LLM_DIAGNOSTICS=1` in the environment and the key present.
The command prints only run metadata, model id, token usage, latency, prompt
hash and citation counts; it never prints the key.
