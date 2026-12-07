# Host API reference

This page documents the HTTP and Server-Sent Events surface implemented by
`host/resiliencelab/api.py`. The generated contract in
[`docs/openapi.json`](openapi.json) is authoritative for paths, methods,
request models and documented status codes. The OpenAPI document does not
describe most response bodies because the application does not declare
`response_model` schemas for them; those bodies are documented here from the
handler code and the frozen models in `host/resiliencelab/contracts.py`.

The API is a view over one `orchestrator.RunManager`. It never computes a
verdict, never accepts a target address, path, command or PID, and `serve`
binds only to `127.0.0.1`. The stored host report is the only source of a
verdict.

## Base URL and conventions

- Base URL: `http://127.0.0.1:8000/api/v1` (the port is set by `serve --port`).
- Request and response bodies are UTF-8 JSON. Report downloads can also be
  HTML or Markdown.
- Every failure uses the frozen error body:

```json
{
  "error": {
    "code": "INVALID_REQUEST",
    "message": "human-readable, at most 512 characters",
    "retryable": false
  }
}
```

- `run_id` and `comparison_id` are canonical lowercase UUID strings. A value
  that is not one is rejected with `400 INVALID_REQUEST`.
- `cursor` is a zero-based index into the stored event sequence, not the
  event's own `seq` field.
- Run, integrity, diagnosis and export responses carry `data_mode` (`live` or
  `replay`) and, where present, a `provenance` block. Only `live` may be
  labelled `LIVE_QNX`; everything else is labelled `REPLAY`.
- The REST API has no authentication or rate limiting. See
  [SECURITY.md](../SECURITY.md). The gateway session token is a separate
  protocol between the host runner and `rl-gateway`; it is not an HTTP
  credential.

## Error codes

| HTTP | `error.code` | Retryable | Raised by |
| --- | --- | --- | --- |
| 400 | `INVALID_REQUEST` | false | Bad body, unknown scenario, bad mode, non-UUID id, bad config, invalid SSE resume value |
| 404 | `NOT_FOUND` | false | Unknown run, batch or comparison; missing stored file |
| 404 | `BENCHMARK_UNAVAILABLE` | false | The fixed P1-07 benchmark receipt is missing or unreadable |
| 405 | `METHOD_NOT_ALLOWED` | false | Wrong HTTP method |
| 409 | `RUN_ACTIVE` | true | A run or comparison already owns the single target |
| 409 | `REPORT_NOT_READY` | true | Report file is not available for this run |
| 409 | `ANALYSIS_NOT_READY` | true | A required analysis input (for example stored events) is absent |
| 422 | `EVIDENCE_INVALID` | false | Stored events or report exist but cannot be validated |
| 500 | `INTERNAL_ERROR` | false | Unhandled host error (message is generic) |
| 503 | `TARGET_UNAVAILABLE` | true | Configured target cannot be reached or was lost |
| 503 | `TARGET_BLOCKED` | false | Preflight refused the run (for example guest free space) |

FastAPI request-validation failures are converted to
`400 INVALID_REQUEST` with the message `request validation failed`. The
`422 HTTPValidationError` entries in `docs/openapi.json` are FastAPI's default
documentation for the validation handler, not the runtime error body. The
runtime body always has the `error` envelope above.

## Route summary

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Host version, data mode, target state, fixed capabilities |
| GET | `/scenarios` | Allowlisted scenarios and config hashes |
| POST | `/runs` | Queue one run |
| GET | `/runs` | List stored runs, newest first |
| GET | `/runs/{run_id}` | One run view |
| POST | `/runs/{run_id}/stop` | Idempotent stop request |
| GET | `/runs/{run_id}/events` | Cursor slice of validated events |
| GET | `/runs/{run_id}/stream` | SSE event stream with resume |
| GET | `/runs/{run_id}/report` | Stored report as JSON or HTML |
| GET | `/runs/{run_id}/report/export` | Provenance-labelled report bundle |
| GET | `/runs/{run_id}/causality` | Deterministic evidence graph |
| GET | `/runs/{run_id}/diagnosis` | Advisory diagnosis (rule-based by default) |
| GET | `/runs/{run_id}/integrity` | Sequence, drop, hash and truncation checks |
| GET | `/capabilities` | Optional feature status with reasons |
| GET | `/benchmarks/p1-07-overhead` | Recorded P1-07 overhead summary (read-only) |
| GET | `/batches` | Validated batch result files |
| GET | `/batches/{batch_id}` | One batch result document |
| POST | `/comparisons` | Queue a protected/unprotected comparison |
| GET | `/comparisons/{comparison_id}` | Comparison progress and result |

All paths below are relative to `/api/v1`.

## GET /health

Returns the host identity, the current backend data mode, a bounded target
probe, the fixed capability list advertised by this process, and the number of
allowlisted scenarios.

```json
{
  "host": "resiliencelab",
  "version": "0.1.0",
  "data_mode": "live",
  "target": {
    "configured": true,
    "state": "CONNECTED",
    "transport": "ssh-tcp-forward",
    "last_error": null
  },
  "capabilities": [
    "events",
    "single_run",
    "token_auth",
    "comparisons",
    "replay",
    "sse"
  ],
  "scenarios": 5
}
```

- `data_mode` comes from the backend (`live`, `replay`, or `unknown` for a
  backend that does not declare one).
- `target.state` is one of `UNKNOWN`, `CONNECTED`, `DISCONNECTED`. A stored
  run view instead reports `transport: "recorded"` and `state: "UNKNOWN"`
  because it has no live connection.
- `token_auth` names the gateway protocol capability. It does not mean the
  REST API authenticates callers.
- The endpoint never returns a token, credential or host path.

## GET /scenarios

Returns the fixed scenario order defined by
`orchestrator.SCENARIO_FILES`: `baseline`, `fusion-crash`, `fusion-delay`,
`cpu-load`, `sensor-fault`.

```json
{
  "schema_version": 1,
  "scenarios": [
    {
      "scenario_id": "baseline",
      "name": "baseline",
      "schema_version": 1,
      "mode": "protected",
      "config_hash": "355121f63820a1b91006bc05b02daceb24498fb7208c3ac015d46cbb0620099b",
      "source": "experiments/baseline.yaml"
    }
  ]
}
```

`config_hash` is the SHA-256 of the canonical experiment bytes (see
[EXPERIMENT_DSL.md](EXPERIMENT_DSL.md)). Files that exist under `experiments/`
but are not in `SCENARIO_FILES` (for example
`experiments/fusion-restart-exhaust.yaml`) are not returned here and cannot be
selected by `scenario_id`.

## POST /runs

Request body (`RunRequest`; `extra="forbid"`, strict types):

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `scenario_id` | string, 1-64 chars | one of this or `config` | Allowlisted scenario id |
| `config` | object or string | one of this or `scenario_id` | Experiment YAML/JSON text or an equivalent object |
| `mode` | `"protected"` or `"unprotected"` | no | Optional mode selection |

Exactly one of `scenario_id` and `config` must be supplied. `mode` can select
`unprotected` only for a protected scenario; it can never upgrade an
unprotected scenario. An inline `config` is validated and then compared by
canonical hash with the frozen allowlist (including the deterministic
unprotected transform); arbitrary experiments are rejected. Inline config
bytes are capped at 65,536.

Response `202`:

```json
{
  "run_id": "00000000-0000-0000-0000-000000000000",
  "state": "QUEUED",
  "data_mode": "live",
  "scenario_id": "fusion-crash",
  "config_hash": "<sha256>",
  "links": {
    "self": "/api/v1/runs/<run_id>",
    "events": "/api/v1/runs/<run_id>/events",
    "stream": "/api/v1/runs/<run_id>/stream",
    "report": "/api/v1/runs/<run_id>/report"
  }
}
```

The UUID above is a placeholder, not a run that exists. The run is accepted
before execution; poll the run view or the stream for progress. A second
active run or comparison returns `409 RUN_ACTIVE`. A target preflight failure
returns `503 TARGET_UNAVAILABLE` or `503 TARGET_BLOCKED`.

## GET /runs

Query parameters:

| Name | Type | Default | Bounds |
| --- | --- | --- | --- |
| `limit` | integer | 50 | 1-100 |
| `offset` | integer | 0 | >= 0 |

Response:

```json
{
  "runs": ["<run view objects>"],
  "limit": 50,
  "offset": 0
}
```

Runs are sorted by `created_at` and then `run_id`, newest first. Only
directories with canonical UUID names and readable `run.json` metadata appear.

## GET /runs/{run_id}

Returns one run view. An active in-memory session returns the live view; a
finished or adopted run returns the view reconstructed from `run.json`.

```json
{
  "run_id": "00000000-0000-0000-0000-000000000000",
  "state": "COMPLETED",
  "verdict": "PASS",
  "mode": "protected",
  "data_mode": "live",
  "scenario_id": "fusion-crash",
  "config_hash": "<sha256>",
  "created_at": "2026-12-06T00:00:00+00:00",
  "updated_at": "2026-12-06T00:00:00+00:00",
  "started_at": "2026-12-06T00:00:00+00:00",
  "finished_at": "2026-12-06T00:00:00+00:00",
  "reasons": [],
  "stop_requested": false,
  "target": {
    "configured": true,
    "state": "CONNECTED",
    "transport": "ssh-tcp-forward",
    "last_error": null
  },
  "events": {
    "count": 0,
    "bytes": 0,
    "sha256": null,
    "raw_sha256": null,
    "path": "events.ndjson"
  },
  "report": {
    "available": false
  }
}
```

Field notes:

- `state` follows the frozen lifecycle: `QUEUED`, `CONNECTING`, `RUNNING`,
  `COLLECTING`, `VERIFYING`, then `COMPLETED`, `ABORTED` or `ERROR`.
- `verdict` is independent of `state`: `PASS`, `FAIL`, `INVALID` or
  `NOT_EVALUATED`. A cancelled run is never `PASS`.
- `reasons` is a bounded list of sanitised strings.
- When a report exists, `report` contains `available: true`, `verdict`,
  `metrics`, `json`, `html`, `sha256`; a stored metadata view can also contain
  `html_sha256`.
- `events.sha256` is the host-side canonical event digest;
  `events.raw_sha256` is the downloaded QNX NDJSON digest when the live backend
  fetched the raw file.

## POST /runs/{run_id}/stop

Requests cancellation. The call is idempotent and returns immediately; it
does not wait for the worker.

```json
{
  "run_id": "00000000-0000-0000-0000-000000000000",
  "state": "RUNNING",
  "stop_requested": true
}
```

Repeating the call keeps `stop_requested: true`. For a run that is already
terminal, the stored state is returned and no verdict is changed.

## GET /runs/{run_id}/events

Query parameters:

| Name | Type | Default | Bounds |
| --- | --- | --- | --- |
| `cursor` | integer | 0 | >= 0 |
| `limit` | integer | 200 | 1-500 |

Response:

```json
{
  "run_id": "<run-id>",
  "events": [
    {
      "cursor": 0,
      "event": {
        "schema_version": 1,
        "event_id": "<run-id>/supervisor/1/1",
        "run_id": "<uuid>",
        "target_boot_id": "<uuid>",
        "source_id": "supervisor",
        "generation": 1,
        "seq": 1,
        "mono_us": 0,
        "kind": "RUN_START",
        "severity": "INFO",
        "data": {}
      }
    }
  ],
  "next_cursor": 1,
  "has_more": false
}
```

Events are validated with `contracts.parse_event` before they are served. The
event envelope carries `schema_version`, `event_id`, `run_id`,
`target_boot_id`, `source_id` (one of `sensor`, `fusion`, `control`,
`supervisor`, `gateway`, `cpuload`), `generation`, `seq`, `mono_us`, `kind`,
`severity` (`INFO`, `WARN`, `ERROR`) and a kind-specific `data` object.
`event_id` is the composite string
`<run_id>/<source_id>/<generation>/<seq>`, not an independent UUID. See
`schemas/event.schema.json` for the frozen data models. `kind` values include
`RUN_START`, `RUN_END`, `SOURCE_SUMMARY`, `PROCESS_STARTED`,
`PROCESS_EXITED`, `HEARTBEAT`, `HEALTH_CHANGED`, `FAULT_REQUESTED`,
`FAULT_APPLIED`, `FAULT_CLEARED`, `IPC_RESULT`, `CONTROL_CYCLE`,
`CYCLE_SKIPPED`, `FALLBACK_ENTER`, `FALLBACK_EXIT`, `RECOVERY_STARTED`,
`RECOVERY_STABLE`, `RECOVERY_FAILED`, `TELEMETRY_DROPPED`,
`CLEANUP_RESULT`, `CPU_LOAD` and `SENSOR_FAULT`.

`next_cursor` equals `cursor + len(events)`. `has_more` is true when more
events exist after the returned slice. Events are parsed with the frozen v1
parser before serving; the route never fabricates an event.

## GET /runs/{run_id}/stream

Server-Sent Events over the same validated event sequence. The response media
type is `text/event-stream`, with `Cache-Control: no-cache` and
`X-Accel-Buffering: no`.

Event types emitted:

| SSE `event` | `data` | Has `id` |
| --- | --- | --- |
| `run_event` | One event envelope, identical to the `event` field above | Yes: the event's `cursor` |
| `state` | `{"run_id": "<id>", "state": "<state>", "verdict": "<verdict>"}` | No |
| `end` | `{"run_id": "<id>", "state": "<terminal>", "verdict": "<verdict>"}` | No |

A `state` event is written whenever the run state changes. The stream ends
with `end` after a terminal state has been reached and all available events
have been sent. While non-terminal and caught up, the server polls every
150 ms.

Resume behavior:

- The `id` field is the event cursor (zero-based).
- A browser `EventSource` sends the last received `id` as the
  `Last-Event-ID` header. The server treats that header as "last delivered"
  and resumes at `value + 1`, so the acknowledged event is not replayed.
- The query parameter `last_event_id` is the dashboard's inclusive cursor: it
  resumes at the given cursor and does replay that event.
- An empty header or parameter means cursor 0.
- A negative or non-integer value returns `400 INVALID_REQUEST`.

The run must exist before the stream starts. The server does not accept a
`run_id` from a body or a query string.

## GET /runs/{run_id}/report

Query parameter:

| Name | Values | Default |
| --- | --- | --- |
| `format` | `json`, `html` | `json` |

Returns the stored report file with `Content-Disposition: attachment` and
media type `application/json` or `text/html`. The route serves the bytes of
`report.json`/`report.html` written at finalization; it does not recompute or
re-serialise the report. The `sha256` exposed in run metadata is the digest of
that stored file.

If no report is available, the route returns `409 REPORT_NOT_READY`. If the
metadata says a report exists but the stored file is missing, the route returns
`404 NOT_FOUND`. The browser never recomputes a verdict or a report.

Report document fields:

| Field | Meaning |
| --- | --- |
| `schema_version` | Always `1` |
| `run_id`, `boot_id` | Canonical UUIDs |
| `config`, `config_hash`, `mode` | The exact frozen experiment and its canonical hash |
| `state`, `verdict` | Run lifecycle result and independent verdict |
| `environment_id` | Environment identifier recorded in `RUN_START` |
| `window` | `start_us`, `duration_ms`, `warmup_ms`, `expected_cycles` |
| `metrics` | `control.deadline_miss_rate`, `control.valid_output_rate`, `recovery.duration_ms`, `telemetry.required_dropped` |
| `samples` | `completed_cycles`, `skipped_cycles`, `latency_samples` |
| `assertions` | `metric`, `op`, `expected`, `actual`, `status` (`PASS`, `FAIL`, `INVALID`) |
| `evidence` | Relative `path` and `sha256` entries; paths cannot be absolute or contain `..` |
| `verdict_reasons` | Bounded, deduplicated strings explaining a non-PASS verdict |

Metric values can be `null` when they are not computable. `null` means "not
computable", never zero. `recovery.duration_ms` is `null` for a fault-free
baseline and for a delay/CPU-load/sensor run with no recovery assertion.

## GET /runs/{run_id}/report/export

Query parameter:

| Name | Values | Default |
| --- | --- | --- |
| `format` | `json`, `markdown` | `json` |

Builds a report bundle from the stored report, integrity check, causality
graph and advisory diagnosis. JSON output is canonical (recursively sorted
keys, compact separators, one trailing newline). Markdown output contains
metric, assertion, integrity, graph and diagnosis tables. Both are attachments.

Bundle top level:

```json
{
  "schema_version": 1,
  "kind": "resilience-experiment-report",
  "generated_at": "<timestamp>",
  "run_id": "<uuid>",
  "provenance": {
    "run_id": "<uuid>",
    "data_mode": "live",
    "live": true,
    "verification_scope": "LIVE_QNX",
    "labels": ["LIVE_QNX"],
    "host_version": "0.1.0",
    "report_sha256": "<sha256>",
    "graph_schema_version": 1,
    "integrity_schema_version": 1,
    "diagnosis_schema_version": 1
  },
  "report": {"<report document>": "<see above>"},
  "integrity": {"<integrity document>": "<see below>"},
  "causality": {
    "schema_version": 1,
    "run_id": "<uuid>",
    "data_mode": "live",
    "graph": {"<graph document>": "<see below>"}
  },
  "diagnosis": {"<diagnosis envelope>": "<see below>"}
}
```

Export requires stored events and a stored report. Unparsable events return
`422 EVIDENCE_INVALID`; a missing report returns `409 REPORT_NOT_READY`.

## GET /runs/{run_id}/causality

Builds a deterministic dependency graph from the stored v1 events and, when
present, the stored report. The route works without a report (the graph is
built with `report=None`), but it needs validated events. No events returns
`409 ANALYSIS_NOT_READY`; unparsable events return `422 EVIDENCE_INVALID`.

Response envelope:

```json
{
  "schema_version": 1,
  "kind": "run-causality",
  "generated_at": "<timestamp>",
  "run_id": "<uuid>",
  "data_mode": "live",
  "provenance": {
    "run_id": "<uuid>",
    "data_mode": "live",
    "live": true,
    "verification_scope": "LIVE_QNX",
    "labels": ["LIVE_QNX"],
    "host_version": "0.1.0"
  },
  "report": {"available": true, "sha256": "<sha256>"},
  "events": {"count": 0, "bytes": 0},
  "graph": {"<graph>": "<see below>"}
}
```

Graph document:

| Field | Meaning |
| --- | --- |
| `schema_version` | `1` |
| `run_id` | Run the graph describes |
| `integrity` | `complete` or `incomplete`; incomplete when the report is absent/INVALID/non-COMPLETED or structural findings exist |
| `mode` | Run mode when known |
| `summary` | `node_count`, `edge_count`, `warning_count`, `counts_by_kind`, `counts_by_relation`, `counts_by_basis` |
| `nodes` | `node_id`, `kind`, `label`, `service`, `generation`, `event_ids`, `attributes` |
| `edges` | `edge_id`, `source`, `target`, `relation`, `basis`, `confidence`, `rule`, `rationale`, `evidence` |
| `warnings` | `code`, `message`, `event_ids` |

Every node and edge cites real `event_id` values. The graph is advisory and
cannot change the stored verdict.

## GET /runs/{run_id}/diagnosis

Returns one advisory diagnosis. It requires a stored report and validated
events, so a missing report returns `409 REPORT_NOT_READY` and no events
returns `409 ANALYSIS_NOT_READY`. The deterministic rule-based result is
always returned as `diagnosis`; the legacy external provider is only used when
the application was created with one and `allow_external_diagnosis=True`. An
independent, opt-in DeepSeek `llm_diagnosis` envelope may also be present; it
is labelled `llm`, never merged into `diagnosis`, and is described in
`docs/DIAGNOSTICS.md`.

```json
{
  "schema_version": 1,
  "kind": "run-diagnosis",
  "generated_at": "<timestamp>",
  "run_id": "<uuid>",
  "data_mode": "live",
  "provider": {
    "configured": false,
    "external_enabled": false,
    "provenance": "rule_based"
  },
  "diagnosis": {
    "provenance": "rule_based",
    "probable_root_cause": "<text>",
    "supporting_evidence": [{"event_id": "<run-id>/supervisor/1/1", "kind": "FAULT_APPLIED"}],
    "affected_components": ["<component>"],
    "recovery_explanation": "<text>",
    "confidence": {"level": "high", "score": 0.0},
    "recommended_actions": ["<text>"],
    "uncertainty": ["<text>"],
    "limitations": ["<text>"],
    "provider_error": null
  },
  "llm_diagnosis": {
    "enabled": false,
    "available": false,
    "status": "disabled",
    "reason": "<text>"
  },
  "report": {"available": true, "sha256": "<sha256>"}
}
```

The diagnosis is explicitly limited to the stored v1 event stream and report.
It cannot modify the verdict or the stored evidence. Citations are filtered
against real event ids; unknown citations are not presented as evidence. When
the opt-in LLM diagnosis is enabled, its envelope carries the provider, exact
model id, response id, token usage, prompt SHA-256, latency and per-claim
citation validation; provider failures degrade to `llm_unavailable` without
changing `diagnosis`.

## GET /runs/{run_id}/integrity

Reports structural evidence integrity even when the run is incomplete. It does
not require a report. The route returns `404 NOT_FOUND` only when the run
directory/metadata does not exist.

```json
{
  "schema_version": 1,
  "kind": "run-integrity",
  "generated_at": "<timestamp>",
  "run_id": "<uuid>",
  "data_mode": "live",
  "live": true,
  "verification_scope": "LIVE_QNX",
  "status": "COMPLETE",
  "complete": true,
  "verifier": {
    "name": "resiliencelab.evidence",
    "host_version": "0.1.0",
    "report_schema_version": 1,
    "event_schema_version": 1
  },
  "run": {
    "state": "COMPLETED",
    "verdict": "PASS",
    "terminal": true,
    "finished_at": "<timestamp>"
  },
  "events": {
    "count": 0,
    "recorded_count": 0,
    "bytes": 0,
    "recorded_bytes": 0,
    "sha256": "<sha256>",
    "recorded_sha256": "<sha256>",
    "sha256_matches": true,
    "path": "events.ndjson"
  },
  "sequence": {
    "gaps": [],
    "gap_count": 0,
    "missing_total": 0,
    "duplicates": [],
    "duplicate_total": 0,
    "sources": []
  },
  "dropped_records": {
    "total": 0,
    "notification_total": 0,
    "source_summary_total": 0,
    "notifications": [],
    "sources": []
  },
  "truncated": false,
  "incomplete": false,
  "warnings": [],
  "parse_errors": [],
  "report": {
    "available": true,
    "state": "COMPLETED",
    "verdict": "PASS",
    "sha256": "<sha256>",
    "sha256_matches": true
  }
}
```

`sequence.gaps` and `sequence.duplicates` are grouped by
`(source_id, generation)` and capped at 50 reported ranges/entries per source.
`warnings` can contain `EVENT_PARSE_ERROR`, `EVENTS_MISSING`,
`MISSING_RUN_START`, `DUPLICATE_RUN_START`, `MISSING_RUN_END`,
`DUPLICATE_RUN_END`, `RUN_NOT_COMPLETED`, `MIXED_BOOT_ID`, `SEQ_GAP`,
`SEQ_DUPLICATE`, `DROPPED_RECORDS`, `EVENT_HASH_MISMATCH`,
`RUN_NOT_TERMINAL`, `REPORT_INVALID` and `REPORT_UNAVAILABLE`.
`status` is `INCOMPLETE` when any structural finding applies.

## GET /capabilities

Lists optional features with an honest status and a reason. The fixed entries
are:

| `id` | Typical status | Reason source |
| --- | --- | --- |
| `kernel_trace` | `supported` | Optional kernel tracing works with an operator-granted `PROCMGR_AID_TRACE` launch; live-verified (1,389,790 events, 0 dropped); not part of the default matrix |
| `ham` | `supported` | Optional HAM comparison backend, live-verified in one bounded privileged session; HAM needs an operator-granted root launch, is not part of the default matrix, and the Supervisor remains the default recovery backend |
| `cpu_load` | `enabled` or `disabled` | Allowlisted `cpu_load` scenario file present and registered |
| `sensor_fault` | `enabled` or `disabled` | Allowlisted `sensor_fault` scenario file present and registered |
| `ai_llm` | `disabled` by default | Rule-based unless the opt-in DeepSeek LLM diagnosis is enabled (`RL_LLM_DIAGNOSTICS=1` plus a key) |
| `resource_manager` | `supported` | Optional native resource manager works with an operator-granted `PROCMGR_AID_PATHSPACE` launch; live-verified (9/9 client checks); not in the default build or matrix |
| `multi_target` | `disabled` | The orchestrator owns one target and one experiment at a time |

Optional experiment entries include `experiments` (relative paths) and
`scenario_ids`. The response also contains:

```json
{
  "schema_version": 1,
  "generated_at": "<timestamp>",
  "data_mode": "live",
  "live": true,
  "capabilities": ["<entries>"],
  "recovery": {
    "active": "supervisor",
    "backends": [
      {"id": "supervisor", "label": "Supervisor", "status": "enabled", "active": true, "reason": "<text>"},
      {"id": "ham", "label": "HAM", "status": "supported", "active": false, "reason": "optional HAM comparison backend is live-verified in a bounded privileged session; it requires an operator-granted root launch and is not part of the default matrix, so the Supervisor remains the default recovery backend"}
    ]
  },
  "diagnosis": {
    "provider": "rule_based",
    "external_enabled": false,
    "llm": {
      "enabled": false,
      "provider": "deepseek",
      "reason": "<text>"
    }
  }
}
```

The capability values describe this build. `kernel_trace`, `ham` and
`resource_manager` were also exercised live in bounded, operator-granted
sessions; `multi_target` remains unavailable.

## GET /benchmarks/p1-07-overhead

Returns a read-only summary of the fixed
`artifacts/baseline/p0-g3/p1-07-overhead.json` receipt. There is no path or
benchmark-id parameter: the handler resolves that one file under the project
root and rejects anything else. The response copies the recorded values; the
host does not recompute medians, intervals or conclusions.

The body contains `classification` (`LIVE_QNX`), `result`, `session`,
`build_id`, `source_revision`, `started_utc`, `finished_utc`, `receipt`,
`protocol` (`rounds`, `configs`, `statistics`, `workload`), `limitations` and:

- `configurations`: one entry per configuration with `runs_recorded`,
  `runs_passed` and `samples`. Each sample keeps the receipt's `n`, `median`,
  `p95`, `min` and `max`.
- `comparisons`: one entry per recorded toggle with `baseline_config`,
  `treatment_config`, run counts and `metrics`. Each metric adds the two
  aggregate `baseline_median`/`treatment_median` values to the receipt's
  `median_difference`, `ci95_low`, `ci95_high`, `distinguishable` and the
  verbatim `note` (for example "not distinguishable inside run-to-run noise
  (95% bootstrap CI includes 0)").

If the receipt is absent or unreadable the route returns `404
BENCHMARK_UNAVAILABLE`; it never serves a partial or synthetic summary.

## GET /batches

Scans the configured batch directory (default `artifacts/batches`, overridable
with `RESILIENCELAB_BATCHES_DIR` or `create_app(batches_dir=...)`) for `*.json`
files and validates each with `batch.load_batch_result`. Invalid files are
listed separately; they do not make the route fail.

```json
{
  "schema_version": 1,
  "directory": "artifacts/batches",
  "count": 0,
  "batches": [
    {
      "batch_id": "<uuid>",
      "file": "batch.json",
      "kind": "batch-result",
      "schema_version": 1,
      "suite": "p0-regression",
      "started_at": "<timestamp>",
      "finished_at": "<timestamp>",
      "data_mode": "live",
      "verification_scope": "LIVE_QNX",
      "host_only": false,
      "cancelled": false,
      "exit_code": 0,
      "summary": {"<batch summary>": "<object>"},
      "baseline": {"comparable": true, "reason": "<text>"}
    }
  ],
  "invalid": [{"file": "broken.json", "reason": "<bounded error>"}]
}
```

Batch documents are produced by the batch CLI (`python -m resiliencelab
batch --suite ... --output ...`). The API never runs a suite.

## GET /batches/{batch_id}

`batch_id` must be a canonical lowercase UUID. The route scans valid batch
files and returns the matching document with an added `file` field. An unknown
id returns `404 NOT_FOUND`; a malformed id returns `400 INVALID_REQUEST`.

## POST /comparisons

Request body (`ComparisonRequest`):

| Field | Type | Default | Meaning |
| --- | --- | --- | --- |
| `scenario_id` | string | none | Start a comparison from an allowlisted scenario |
| `config` | object or string | none | Start from an allowlisted inline experiment |
| `run_ids` | list of strings | none | Compare two already stored runs |
| `rounds` | integer, 1-10 | 1 | Repetitions for a newly executed comparison |

Two mutually exclusive forms:

1. `run_ids` present: must contain exactly two stored run ids, must not be
   combined with `scenario_id` or `config`, and requires `rounds=1`. The list
   must contain one protected report and one unprotected report that form a
   frozen pair (identical config hash, or the protected config's deterministic
   unprotected transform); the order is not significant. This path does not
   touch the target and completes synchronously.
2. Otherwise exactly one of `scenario_id` and `config` is required. The
   resolved experiment must be protected; the job executes protected and
   unprotected members for each round.

Response `202` for stored runs:

```json
{
  "comparison_id": "<uuid>",
  "state": "COMPLETED",
  "rounds": 1,
  "run_ids": ["<run-id>", "<run-id>"]
}
```

Response `202` for newly executed runs:

```json
{
  "comparison_id": "<uuid>",
  "state": "QUEUED",
  "rounds": 1,
  "scenario_id": "fusion-crash"
}
```

A second concurrent comparison or run is rejected with `409 RUN_ACTIVE`.

## GET /comparisons/{comparison_id}

Returns the active job snapshot or the stored `comparison.json`. The id must
be a UUID string; otherwise the route returns `400 INVALID_REQUEST`. Unknown
ids return `404 NOT_FOUND`.

```json
{
  "comparison_id": "<uuid>",
  "state": "COMPLETED",
  "overall_verdict": "PASS",
  "scenario_id": "fusion-crash",
  "rounds_requested": 1,
  "run_ids": ["<protected-id>", "<unprotected-id>"],
  "error": null,
  "started_at": "<timestamp>",
  "finished_at": "<timestamp>",
  "config_hash": "<sha256>",
  "rounds": 1,
  "round_rows": [
    {
      "protected": {"run_id": "<uuid>", "verdict": "PASS", "metrics": {}},
      "unprotected": {"run_id": "<uuid>", "verdict": "PASS", "metrics": {}},
      "comparison": {"<comparison document>": "<object>"}
    }
  ],
  "aggregates": {
    "protected": {"<aggregate>": "<object or null>"},
    "unprotected": {"<aggregate>": "<object or null>"}
  },
  "comparison_hash": "<sha256>",
  "members": {
    "config_hash": "<sha256>",
    "protected": ["<run-id>"],
    "unprotected": ["<run-id>"]
  }
}
```

While queued or running, `result` fields are absent and `state` is `QUEUED`
or `RUNNING`. A failed job sets `state: "ERROR"` and an `error` string.
`overall_verdict` is `INVALID` if any member is `INVALID` or
`NOT_EVALUATED`, otherwise `FAIL` if any member failed, otherwise `PASS`.

An aggregate object has `config_hash`, `mode`, `runs`, `run_ids` and
`metrics`. Each metric entry has `metric`, `median`, `min`, `max`, `n` and
`missing`; percentiles are never averaged.

## Batch result documents

The batch CLI writes `batch-result` and `batch-comparison` documents. The API
surfaces `batch-result` files in `/batches`. The stable fields are:

- Identity: `schema_version`, `kind`, `batch_id`, `started_at`,
  `finished_at`.
- Suite: `suite` with `schema_version`, `name`, `description`, `source`,
  `sha256`, `entries`.
- Backend provenance: `backend` (`data_mode`, `transport`, `build_id`,
  `source_revision`), `data_mode`, `verification_scope`, `host_only`,
  `verifier`.
- Outcome: `cancelled`, `cancel_reason`, `entries`, `summary`, `baseline`,
  `exit_code`, `output`.
- Each entry: `entry_id`, `scenario_id`, `experiment`, `mode`, `config_hash`,
  `expect`, `gating`, `rounds`, `verdict`, `expectation_met`, `thresholds`,
  `verdicts`, `run_verdicts`, `aggregate`, `runs`.

Batch exit codes are `0` (all required entries pass), `2` (a required entry
failed or was invalid), `3` (a required entry was blocked), `130` (cancelled)
and `64` (invalid suite or arguments).

## Explicit non-goals

- There is no endpoint for an arbitrary target URL, host, path, command, PID
  or fault.
- There is no endpoint to write evidence or edit a report.
- There is no authentication, session cookie, CSRF token or TLS on the REST
  surface. Keep the process on loopback.
- There is no promise that every optional capability is live-verified. Read
  `/capabilities` and `docs/STATUS.md` before citing a feature.
