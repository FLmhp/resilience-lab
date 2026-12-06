# Experiment and suite DSL

ResilienceLab has two strict YAML documents:

- an **experiment** (`schema_version: 1`), validated by
  `host/resiliencelab/contracts.py` and described by
  `schemas/experiment.schema.json`;
- a **suite** (`schema_version: 1`), validated by
  `host/resiliencelab/batch.py`, which runs a serial list of experiment
  entries and writes one batch result document.

Both loaders reject unknown keys, duplicate mapping keys, booleans used as
integers, non-finite numbers and YAML spellings outside the accepted scalar
forms. Experiment bytes are capped at 65,536. The canonical schemas can be
regenerated from the models with:

```powershell
.\.venv\Scripts\python.exe -m resiliencelab export-schemas
```

That command writes `schemas/event.schema.json`,
`schemas/experiment.schema.json`, `schemas/protocol.schema.json` and
`schemas/report.schema.json`.

## Experiment document

Top-level keys (all required):

| Field | Type | Constraint | Meaning |
| --- | --- | --- | --- |
| `schema_version` | integer | exactly `1` | Frozen experiment version |
| `name` | string | `^[a-z][a-z0-9_-]{0,63}$` | Experiment name; must equal the scenario id when loaded from the allowlist |
| `workload` | string | exactly `virtual_sdv` | Only project-owned simulated SDV workload |
| `seed` | integer | 0 to 4,294,967,295 | Deterministic sample seed |
| `run` | object | see below | Window, period, deadline and mode |
| `fault` | object or `null` | see below | At most one allowlisted fault |
| `recovery` | object | see below | Restart policy |
| `assertions` | array | 1-4 entries, unique metrics | Acceptance checks |

The model is `extra="forbid"`: adding a field is a validation error, not an
ignored extension.

### `run`

| Field | Type | Constraint | Meaning |
| --- | --- | --- | --- |
| `duration_ms` | integer | 1-60,000 | Full run window including warmup |
| `warmup_ms` | integer | 0-59,999 and `< duration_ms` | Excluded from metrics |
| `period_us` | integer | exactly `10000` | Control/Sensor release period |
| `deadline_us` | integer | exactly `10000` | Control deadline after release |
| `mode` | string | `protected` or `unprotected` | Recovery policy |
| `ipc_timeout_us` | integer | `3000` in protected, `30000` in unprotected | SEND/REPLY timeout |
| `max_sample_age_us` | integer | exactly `60000` | Maximum accepted sample age |

`mode` is part of the run specification, not a UI preference. The two modes
are not symmetric: only a protected experiment may restart a service, and the
unprotected transform is derived by the host, not hand-written.

### `fault`

`fault: null` means no fault. Otherwise `type` is the discriminator and exactly
one shape applies:

| `type` | Target | Fields | Bounds and cross-field rules |
| --- | --- | --- | --- |
| `process_crash` | `fusion` | `id`, `type`, `target`, `at_ms` | `at_ms` in `[warmup_ms, duration_ms)` |
| `ipc_delay` | `fusion` | `id`, `type`, `target`, `at_ms`, `delay_ms`, `hold_ms` | `delay_ms` 1-30; `hold_ms` 1-2000; `at_ms + hold_ms <= duration_ms` |
| `cpu_load` | `cpuload` | `id`, `type`, `target`, `at_ms`, `intensity_percent`, `duration_ms` | intensity 1-100; duration 1-30,000; `at_ms + duration_ms <= duration_ms` |
| `sensor_fault` | `sensor` | `id`, `type`, `target`, `at_ms`, `duration_ms`, `modes` | duration 1-5000; 1-4 unique modes; each mode gets at least a 50 ms sub-window; `at_ms + duration_ms <= duration_ms` |

Every fault `id` follows the same `^[a-z][a-z0-9_-]{0,63}$` rule. `cpu_load`
and `sensor_fault` are bounded, no-restart faults: setting `recovery.restart`
or a non-zero `max_restarts` with either is a validation error. `target` is a
literal per fault type; there is no arbitrary PID, service name or command.

`modes` accepts, in order, `stale_timestamp`, `invalid_status`,
`bounded_value_anomaly` and `delayed_update`. The supervisor splits
`sensor_fault.duration_ms` into equal sub-windows in the listed order. The
`fusion-restart-exhaust` fault shape reuses `process_crash`; the exhaustion
behaviour is a fixed supervisor preset used by the live matrix, not a new DSL
field.

### `recovery`

| Field | Type | Constraint | Meaning |
| --- | --- | --- | --- |
| `restart` | boolean | true/false | Enable restart for a crash |
| `max_restarts` | integer | 0-3 | Total restart budget |
| `backoff_ms` | integer | exactly `100` | Delay before a restart |
| `stable_cycles` | integer | exactly `3` | Consecutive healthy cycles required for stability |

Cross-field rules:

- `restart: true` requires `max_restarts` in 1-3.
- `restart: false` requires `max_restarts: 0`.
- Unprotected runs require `restart: false` and `max_restarts: 0`.
- `cpu_load` and `sensor_fault` require the same no-restart policy.

### `assertions`

Each assertion is `{metric, op, value}`:

| `op` | Meaning |
| --- | --- |
| `==` | equal |
| `<=` | at most |
| `>=` | at least |
| `<` | less than |
| `>` | greater than |

`value` is a finite number. Metrics are unique within one experiment, and
there are at most four. The available metrics:

| Metric | Unit | Definition |
| --- | --- | --- |
| `control.deadline_miss_rate` | rate | `(cycles finishing after deadline + explicitly skipped + missing) / expected window cycles`; a finish exactly at the deadline is not a miss |
| `control.valid_output_rate` | rate | Completed cycles with `output_valid=true` and mode `NORMAL` or `DEGRADED`, divided by expected window cycles |
| `recovery.duration_ms` | ms | Crash: first `RECOVERY_STABLE` time minus `FAULT_APPLIED`. Bounded P1 faults: elapsed time from `FAULT_CLEARED` to the third consecutive healthy cycle. `null` if no stable recovery |
| `telemetry.required_dropped` | count | Sum over required sources of the larger of notified and summarised dropped counts |
| `control.latency_p95_us` | microseconds | Nearest-rank p95 of `finish_us - release_us` over completed window cycles |
| `control.jitter_p99_us` | microseconds | Nearest-rank p99 of `abs(start_us - release_us)` over completed window cycles |
| `control.degraded_rate` | rate | Completed `DEGRADED` outputs divided by expected window cycles |
| `load.measured_percent` | percent | Last `CPU_LOAD.measured_percent` sample in the run |

The stored `report.metrics` block always contains the four frozen v1 metrics:
`control.deadline_miss_rate`, `control.valid_output_rate`,
`recovery.duration_ms` and `telemetry.required_dropped`. All eight metrics can
be used as experiment assertions; the additional four are carried in the
report's assertion rows. Percentiles are nearest-rank and are never averaged
across runs.

A missing value is normally `INVALID`. The one exception is a confirmed crash
in protected mode that never reaches `RECOVERY_STABLE`: the
`recovery.duration_ms` assertion is `FAIL`, never a fabricated `0`.

## Real experiments

The host allowlist (`orchestrator.SCENARIO_FILES`) contains exactly these five
scenario ids and files:

| Scenario id | File |
| --- | --- |
| `baseline` | `experiments/baseline.yaml` |
| `fusion-crash` | `experiments/fusion-crash.yaml` |
| `fusion-delay` | `experiments/fusion-delay.yaml` |
| `cpu-load` | `experiments/cpu-load.yaml` |
| `sensor-fault` | `experiments/sensor-fault.yaml` |

Other YAML files under `experiments/` are source inputs for the target presets
or the matrix, but they are not selectable by `scenario_id` through the host
API.

### Fault-free baseline

```yaml
schema_version: 1
name: baseline
workload: virtual_sdv
seed: 42
run:
  duration_ms: 12000
  warmup_ms: 2000
  period_us: 10000
  deadline_us: 10000
  mode: protected
  ipc_timeout_us: 3000
  max_sample_age_us: 60000
fault: null
recovery:
  restart: false
  max_restarts: 0
  backoff_ms: 100
  stable_cycles: 3
assertions:
  - metric: control.deadline_miss_rate
    op: "<="
    value: 0.01
  - metric: control.valid_output_rate
    op: ">="
    value: 0.99
  - metric: telemetry.required_dropped
    op: "=="
    value: 0
```

`fault: null` forbids a `recovery.duration_ms` assertion. No fault is
injected; the run is still a real 12-second window.

### Fusion crash

```yaml
schema_version: 1
name: fusion-crash
workload: virtual_sdv
seed: 42
run:
  duration_ms: 12000
  warmup_ms: 2000
  period_us: 10000
  deadline_us: 10000
  mode: protected
  ipc_timeout_us: 3000
  max_sample_age_us: 60000
fault:
  id: crash-1
  type: process_crash
  target: fusion
  at_ms: 4000
recovery:
  restart: true
  max_restarts: 3
  backoff_ms: 100
  stable_cycles: 3
assertions:
  - metric: control.deadline_miss_rate
    op: "<="
    value: 0.01
  - metric: control.valid_output_rate
    op: ">="
    value: 0.99
  - metric: recovery.duration_ms
    op: "<="
    value: 500
  - metric: telemetry.required_dropped
    op: "=="
    value: 0
```

### Fusion IPC delay

```yaml
schema_version: 1
name: fusion-delay
workload: virtual_sdv
seed: 42
run:
  duration_ms: 12000
  warmup_ms: 2000
  period_us: 10000
  deadline_us: 10000
  mode: protected
  ipc_timeout_us: 3000
  max_sample_age_us: 60000
fault:
  id: delay-1
  type: ipc_delay
  target: fusion
  at_ms: 4000
  delay_ms: 30
  hold_ms: 1000
recovery:
  restart: false
  max_restarts: 0
  backoff_ms: 100
  stable_cycles: 3
assertions:
  - metric: control.deadline_miss_rate
    op: "<="
    value: 0.01
  - metric: control.valid_output_rate
    op: ">="
    value: 0.99
  - metric: telemetry.required_dropped
    op: "=="
    value: 0
```

The 30 ms delay exceeds the 10 ms period on purpose. A protected run times the
reply out, falls back locally and returns to normal; an unprotected run keeps
waiting and misses deadlines.

### CPU load

```yaml
name: cpu-load
run:
  mode: protected
  ipc_timeout_us: 3000
fault:
  id: load-1
  type: cpu_load
  target: cpuload
  at_ms: 4000
  intensity_percent: 50
  duration_ms: 4000
recovery:
  restart: false
  max_restarts: 0
  backoff_ms: 100
  stable_cycles: 3
assertions:
  - metric: control.deadline_miss_rate
    op: "<="
    value: 0.02
  - metric: control.latency_p95_us
    op: "<="
    value: 10000
  - metric: control.jitter_p99_us
    op: "<="
    value: 10000
  - metric: recovery.duration_ms
    op: "<="
    value: 200
```

(Abridged: the full file also contains `schema_version`, `workload`, `seed`
and every `run` field.)

The load worker is a registered `rl-cpuload` child that burns bounded CPU in
its own thread. It runs at `SCHED_OTHER`; the FIFO workloads preempt it.

### Sensor fault

```yaml
name: sensor-fault
run:
  mode: protected
  ipc_timeout_us: 3000
fault:
  id: sensor-1
  type: sensor_fault
  target: sensor
  at_ms: 4000
  duration_ms: 1600
  modes:
    - stale_timestamp
    - invalid_status
    - bounded_value_anomaly
    - delayed_update
recovery:
  restart: false
  max_restarts: 0
  backoff_ms: 100
  stable_cycles: 3
assertions:
  - metric: control.deadline_miss_rate
    op: "<="
    value: 0.01
  - metric: control.degraded_rate
    op: ">="
    value: 0.10
  - metric: recovery.duration_ms
    op: "<="
    value: 100
  - metric: telemetry.required_dropped
    op: "=="
    value: 0
```

(Abridged as above.) The four modes are scheduled in this order, each in a
400 ms sub-window of the 1600 ms program. The protected run must degrade and
then recover; it must not drop required telemetry.

The repository also contains `experiments/cpu-load-unprotected.yaml` and
`experiments/sensor-fault-unprotected.yaml`. They are comparison inputs with
`mode: unprotected` and `ipc_timeout_us: 30000`; they are not host scenario
ids.

## Config hash and freeze rules

Every validated experiment is converted to canonical bytes by
`contracts.canonical_config`:

1. Dump the Pydantic model in Python mode.
2. Encode JSON compactly with object keys sorted recursively.
3. Render enums as their string values and decimals in canonical form.
4. Encode as UTF-8 without a BOM.

`config_hash` is the lowercase SHA-256 hex digest of those bytes. The same
canonical bytes (with a trailing newline) are written to
`artifacts/runs/<run_id>/config.json`, and the same hash is recorded in
`RUN_START`, `RUN_END` verification and the report.

Freeze rules enforced by the host:

- A scenario loaded from `experiments/<file>.yaml` must declare `name` equal
  to its allowlisted scenario id.
- An inline `config` (object or YAML/JSON string) is parsed with the same
  strict model and then accepted only if its hash is one of the frozen
  allowlist hashes.
- The allowlist also contains the deterministic unprotected transform of every
  protected scenario. The transform changes `run.mode` to `unprotected`,
  `run.ipc_timeout_us` to `30000`, sets `recovery.restart=false` and
  `max_restarts=0`, and drops only the `recovery.duration_ms` assertion.
- A requested `mode` must match the frozen mode for that hash. A protected
  hash cannot be relabelled unprotected, and an unprotected scenario cannot be
  upgraded.
- Unknown scenario ids, a missing allowlisted file, duplicate keys, an
  oversized document or any schema violation is rejected before a run starts.

The QNX side independently freezes the same inputs. `target/gateway/main.cpp`
contains compiled-in config names and canonical SHA-256 values; a `START_RUN`
is accepted only when both the name and the recomputed hash match a compiled
preset. `target/supervisor/main.cpp` accepts only fixed `--preset` values.
Consequently, editing an experiment YAML without rebuilding and redeploying
the target makes the run fail closed; the host will never send an arbitrary
experiment to the guest.

## Suite document

Suites are the batch layer. They are not experiments and are not accepted by
`POST /runs`.

Top-level keys:

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `schema_version` | integer | yes | Exactly `1` |
| `name` | string | yes | Suite name |
| `description` | string | no | Human description |
| `baseline` | string | no | Path to a previous batch result for deltas |
| `entries` | list | yes, non-empty | Serial entries; ids must be unique |

Unknown top-level keys are rejected. `sha256` of the suite's raw bytes is
recorded in the result document, so a result is tied to the exact suite text.

### Suite entry

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `id` | string | no | Unique entry id; defaults to `entry-N` |
| `scenario_id` | string | one of this or `experiment` | Allowlisted scenario id |
| `experiment` | string | one of this or `scenario_id` | Must be `experiments/<allowlisted>.yaml` |
| `mode` | string | no | `protected` or `unprotected` |
| `rounds` | integer | no | 1-10, default 1 |
| `overrides` | mapping | no | Recursive experiment overrides, revalidated |
| `thresholds` | mapping | no | Per-metric `min`/`max` gates |
| `expect` | string | no | `required`, `advisory` or `expected_negative`; default `required` |

Exactly one of `scenario_id` and `experiment` is required. The `experiment`
path cannot be absolute or contain `..`, and its file name must match a known
scenario file. `overrides` may not change `schema_version`, `name` or
`run.mode`; change the mode through the entry's `mode` field. After merging,
the entry's requested mode must equal the validated experiment mode.

`thresholds` takes a metric name mapped to `{min, max}`. Both bounds are
optional but at least one is required. Shorthand keys are also accepted:
`max_recovery_ms`, `min_recovery_ms`, `max_deadline_miss_rate`,
`min_deadline_miss_rate`, `max_valid_output_rate`, `min_valid_output_rate`,
`max_required_dropped` and `min_required_dropped`. The evaluator reads the
report metrics block, which contains the four frozen v1 metrics; use those.

### Expectation classes

The suite's `expect` field is independent of the assertion class derived from
an experiment:

| Class | Used for | Gates the batch exit code? | Meaning |
| --- | --- | --- | --- |
| `required` | Protected acceptance | Yes | A FAIL, INVALID, BLOCKED or CANCELLED entry fails the batch |
| `advisory` | Reported comparison observation | No | Retained in the table, never gates |
| `expected_negative` | Negative control | No | The entry is "met" when it FAILs or is INVALID |

For experiment assertions, the class is derived:

- protected experiment -> `required`;
- unprotected experiment with `cpu_load` or `sensor_fault` ->
  `expected_negative`;
- every other unprotected experiment -> `advisory`.

This matches the frozen v1 comparison contract: unprotected rows are retained
and labelled, but they are never presented as protected acceptance.

### Example suite entry

From `experiments/suites/p0-regression.yaml`:

```yaml
entries:
  - id: p0-crash-protected
    scenario_id: fusion-crash
    mode: protected
    rounds: 1
    thresholds:
      control.deadline_miss_rate:
        max: 0.01
      control.valid_output_rate:
        min: 0.99
      recovery.duration_ms:
        max: 500
      telemetry.required_dropped:
        max: 0
    expect: required
  - id: p0-crash-unprotected
    experiment: experiments/fusion-crash.yaml
    mode: unprotected
    rounds: 1
    thresholds:
      control.deadline_miss_rate:
        max: 0.01
      control.valid_output_rate:
        min: 0.99
    expect: expected_negative
```

The suite uses `scenario_id` for the protected entry and the explicit
allowlisted file path for the negative control. Both resolve to the same
frozen scenario; the mode transform produces the unprotected config.

## Running a suite

The batch command lives on the host CLI, not on the REST API:

```powershell
.\.venv\Scripts\python.exe -m resiliencelab batch `
  --suite experiments/suites/p0-regression.yaml `
  --output artifacts/batches
```

Optional arguments:

- `--name <file>`: output file name, default `batch.json` (`.json` is added if
  missing);
- `--baseline <batch.json>`: compare against an earlier result;
- `--backend live|replay|fake`: assert the active backend mode.

The command runs entries strictly serially through one `RunManager`. A
cancellation or `KeyboardInterrupt` stops the active run and records all
remaining entries as `CANCELLED`; nothing is silently dropped. The result
document is written atomically and is served by `GET /api/v1/batches`.

Exit codes:

| Code | Meaning |
| --- | --- |
| 0 | All required entries passed |
| 2 | A required entry failed or was invalid |
| 3 | A required entry was blocked |
| 130 | Cancelled |
| 64 | Invalid suite or arguments |

Host-only backends label their result `HOST_ONLY`; only a backend whose
`data_mode` is exactly `live` may produce `LIVE_QNX`. A labelled negative
control is not live acceptance even when its file was produced by a live run.

## Explicit non-extensions

- No arbitrary executable, PID, path, endpoint or shell command.
- No more than one fault per experiment and no fault type outside the four
  frozen kinds.
- No custom assertion language: only the eight named metrics and five
  operators.
- No multi-target or parallel suite execution: one target and one run at a
  time.
