# Architecture

ResilienceLab separates three planes:

1. a **real-time target plane** on the QNX guest: fixed native processes that
   produce, fuse, consume and supervise simulated vehicle speed samples;
2. a **host orchestration plane** on Windows: a Python runner, a single-run
   orchestrator, a verifier and a local REST/SSE API;
3. a **review plane**: a React dashboard that reads the API and never computes
   a verdict.

Recovery happens entirely in plane 1. Plane 2 may start a run, fetch evidence
and fail, but it is never in the control loop and cannot change the local
fallback or restart decision.

## Components

### Target (QNX 8.0 x86_64 guest)

| Process | Source | Role |
| --- | --- | --- |
| `rl-sensor` | `target/workloads/sensor.cpp` | 10 ms deterministic sample generator; serves cross-process `sample.fetch` requests |
| `rl-fusion` | `target/workloads/fusion.cpp` | 20 ms fetch from Sensor, cached answer for Control; crash/delay fault target |
| `rl-control` | `target/workloads/control.cpp` | 10 ms Control cycle, 10 ms deadline, real RPC to Fusion, local fallback |
| `rl-cpuload` | `target/workloads/cpuload.cpp` | Optional bounded CPU-load worker for registered experiments; `SCHED_OTHER` |
| `rl-supervisor` | `target/supervisor/main.cpp` | Spawns exact children, registers endpoints, tracks heartbeats and `waitpid`, restarts Fusion, owns the 60 s watchdog and the single telemetry collector |
| `rl-gateway` | `target/gateway/main.cpp` | Fixed six-operation control surface over loopback TCP or stdio; spawns the supervisor in its own session; never in the recovery path |
| `rl-contract-check` | `target/contracts/main.cpp` | Native verifier over the shared 73-case v1 fixture and the 36-case P1 fixture |

`target/resmgr/` is an optional, unvalidated resource-manager source with its
own `target/resmgr.mk`. It is not in the default build, deployment or accepted
surface; see [QNX_TECHNOLOGIES.md](QNX_TECHNOLOGIES.md).

Shared headers:

- `target/common/ipc.hpp`: fixed wire structs, channel/name helpers, timeouts,
  endpoint discovery and generation handoff.
- `target/common/timing.hpp`: absolute `CLOCK_MONOTONIC` releases.
- `target/common/telemetry.hpp`: fixed SPSC rings and framed NDJSON transport.
- `target/common/baseline.hpp`, `extended.hpp`: fixed record layouts.
- `target/workloads/workload_common.hpp`: registration, FIFO request, summary
  reporting, stop handling.
- `target/workloads/fallback.hpp`: the pure fallback output.

### Host (Windows)

| Component | Source | Role |
| --- | --- | --- |
| Runner | `scripts/rl.py`, `rl_build.py`, `rl_target.py`, `rl_matrix.py` | Allowlisted build, deploy, live cases, matrix and evidence sessions |
| Orchestrator | `host/resiliencelab/orchestrator.py` | One active run, lifecycle state machine, persistence, adoption, comparisons |
| Live backend | `host/resiliencelab/live.py`, `gateway.py` | Pinned SSH tunnel, token-authenticated gateway session, raw event download |
| Verifier | `host/resiliencelab/evidence.py` | Recomputes a verdict from raw v1 events; never repairs missing data |
| Store | `host/resiliencelab/store.py` | SQLite query cache and import helper over the same NDJSON; never the source of truth |
| Metrics/report | `host/resiliencelab/metrics.py`, `report.py` | Recomputes metrics, evaluates assertions, writes JSON/HTML reports |
| Analyses | `host/resiliencelab/causality.py`, `diagnostics.py` | Evidence graph and advisory diagnosis over stored data |
| Batch | `host/resiliencelab/batch.py` | Serial suite execution and stable result documents |
| API | `host/resiliencelab/api.py` | Loopback REST/SSE view over stored runs and the single manager |
| Dashboard | `ui/` | Vite/React/TypeScript review UI; shows `LIVE`/`REPLAY`, never owns a verdict |

### Artifacts

```text
artifacts/
  runs/<run-id>/
    run.json
    config.json
    events.ndjson
    events.live.ndjson
    events.raw.ndjson        # live backend, after SHA-verified download
    report.json
    report.html
  comparisons/<comparison-id>/comparison.json
  batches/<file>.json
  matrix/<matrix-id>/{SUMMARY.md,matrix.json,MANIFEST.sha256,runs/}
  env/<session>/...
  build/<build-id>/...
```

SQLite (`artifacts/resiliencelab.sqlite3`) is a query cache over the same
NDJSON, never the source of truth. Raw run evidence stays local and is not
committed.

## Process and telemetry flow

```mermaid
flowchart TB
  subgraph HOST["Windows host"]
    RUNNER["rl.py / rl.ps1<br/>allowlisted runner"]
    ORCH["RunManager<br/>one active run"]
    LIVE["Live backend<br/>pinned SSH + tunnel"]
    VER["Verifier + metrics<br/>evidence.py"]
    API["FastAPI<br/>127.0.0.1:8000"]
    UI["React dashboard<br/>127.0.0.1:5173"]
  end

  subgraph GUEST["QNX 8.0 x86_64 guest"]
    GW["rl-gateway<br/>six operations<br/>token on stdin"]
    SUP["rl-supervisor<br/>spawn/waitpid/watchdog"]
    SEN["rl-sensor<br/>10 ms"]
    FUS["rl-fusion<br/>20 ms"]
    CTL["rl-control<br/>10 ms deadline"]
    LOAD["rl-cpuload<br/>optional"]
    COL["Collector<br/>events.ndjson"]
  end

  RUNNER --> ORCH
  ORCH --> LIVE
  LIVE -->|"SSH local forward"| GW
  GW -->|"START_RUN / STOP_RUN / GET_EVENTS"| SUP
  SUP -->|"posix_spawn + registration pipes"| SEN
  SUP --> FUS
  SUP --> CTL
  SUP --> LOAD
  SEN -->|"named channel<br/>sample.fetch"| FUS
  CTL -->|"named channel<br/>MsgSend/MsgReply"| FUS
  SEN -->|"fixed frames"| COL
  FUS -->|"fixed frames"| COL
  CTL -->|"fixed frames"| COL
  SUP -->|"supervisor records"| COL
  COL -->|"pinned SCP download"| LIVE
  LIVE --> VER
  VER --> API
  API --> UI
```

### 1. Gateway session

`rl-gateway` reads a session token from its first stdin line before it opens
any listener. It accepts only `--listen 127.0.0.1:8765` or `--stdio`. The host
reaches the listener through a pinned SSH local forward; there is no remote
interface. The gateway validates every frame against the shared v1 validator
and supports exactly `HELLO`, `PING`, `START_RUN`, `GET_STATUS`, `STOP_RUN`
and `GET_EVENTS`.

`START_RUN` maps a config name plus canonical SHA-256 to a compiled preset and
spawns `./rl-supervisor` with `posix_spawn` in its own session
(`POSIX_SPAWN_SETSID`). Because the supervisor is not in the gateway's process
group, a gateway exit or client disconnect cannot terminate the run. The
gateway waits only for the exact child it spawned and is never in the recovery
path.

### 2. Supervisor and children

The supervisor starts Sensor, Fusion and Control with `posix_spawn` and
private pipes for registration, child reports and telemetry. It does not use a
shell and never accepts an arbitrary executable, PID or argument; presets are
fixed in the binary.

Each child registers its service, PID and generation. The supervisor sends
the common absolute T0 and the registered peer PIDs. Sensor and Fusion create
run-scoped channels and name-service names; Control opens Fusion by name.
Children report Ready before T0; a late child fails the run instead of joining
silently.

During the run the supervisor:

- reaps only registered PIDs with `waitpid(..., WNOHANG)`;
- receives Fusion heartbeats as pulses on a private channel and treats three
  missed 50 ms heartbeats (150 ms) as a failure;
- applies the fixed fault at the preset's declared instant;
- restarts Fusion after 100 ms with a generation bump, at most three times;
- re-registers the new Fusion PID/generation with Sensor and Control;
- latches `LATCHED_FAILED` when the budget is exhausted;
- enforces a local 60 s watchdog and performs cleanup of its own children.

There is no host call in any of those steps.

### 3. Sensor, Fusion and Control

- **Sensor** publishes deterministic speed samples through a bounded
  single-writer slot and serves `sample.fetch` over a QNX channel.
- **Fusion** fetches from Sensor every 20 ms, caches the validated sample and
  serves Control. Its server thread validates magic, version, type,
  `request_id`, generation, peer PID, structure and length before replying.
- **Control** performs a real cross-process `MsgSend` every 10 ms. It requires
  a structurally valid `Ok` reply whose `request_id` and generation match. It
  also checks sample age (60 ms), value range (8000-10000 mm/s), sequence
  monotonicity and generation.
- On any failure, protected Control emits `DEGRADED` with `speed_mm_s = 0` and
  `output_valid = true`; unprotected Control emits `UNAVAILABLE`.
- A restart is not considered recovered until three consecutive healthy
  cycles from the new generation produce `RECOVERY_STABLE`.
- Non-critical discovery threads perform `name_open` and
  `ConnectServerInfo`; the critical thread only consumes a bounded handoff.
  The old endpoint is retired off the critical path.

### 4. Telemetry

Each producer owns a fixed `SpscRing` of 8192 records. A cycle thread only
fills a fixed record and pushes it; it performs no allocation, JSON, file or
network I/O. One non-critical drain thread per producer encodes v1 NDJSON,
frames it with a 36-byte header, and writes the frame with one non-blocking
`write` to the supervisor's collector pipe. A frame is atomic with respect to
`PIPE_BUF`.

The supervisor collector is the only writer of
`runs/<run_id>/events.ndjson`. It multiplexes supervisor records and child
pipes, caps a run file at 50 MiB, and records `TELEMETRY_DROPPED` instead of
blocking a cycle. A generation that dies without a `SOURCE_SUMMARY` is closed
through its absence plus `PROCESS_EXITED`; the collector never invents data.

### 5. Host orchestration and evidence

The host `RunManager` owns one run at a time and moves it through
`QUEUED -> CONNECTING -> RUNNING -> COLLECTING -> VERIFYING -> COMPLETED`
(or `ABORTED`/`ERROR`). The verdict is independent of the lifecycle.

On a live run the backend:

1. opens the pinned SSH forward and an authenticated gateway session;
2. sends `START_RUN` with the frozen experiment and canonical hash;
3. polls status and events, or serves them to the API;
4. on terminal status, downloads the authoritative raw NDJSON over the
   pinned path, checks that its parsed events match the gateway stream, and
   records the raw and canonical SHA-256 digests;
5. runs `evidence.verify_run` against the exact experiment/mode;
6. builds the frozen report from recomputed metrics and stores
   `report.json`, `report.html` and `run.json`.

`data_mode` is `live` only when the backend is the live QNX link. Replay and
test backends are labelled `replay` and never claim live QNX evidence.

The API reads the same stored run directory and report. It can stream events,
return integrity findings, build a causality graph, produce an advisory
diagnosis and export a provenance-labelled bundle. None of those operations
can mutate the stored report or verdict.

The dashboard reads the API. If the API becomes unreachable it shows `OFFLINE`
and labels retained data `STALE`. It never recomputes a metric, assertion or
verdict.

## Safety and trust boundaries

| Boundary | Guarantee |
| --- | --- |
| Host -> target | Pinned SSH host key, fixed ciphers, batch mode, no agent forwarding, no proxy; deployment and downloads use fixed argv, not a shell |
| Gateway -> supervisor | Fixed presets only; token-authenticated session; supervisor in its own session |
| Supervisor -> children | Only PIDs it spawned; no `waitpid(-1)`; no arbitrary signal target |
| Fault injection | One of four frozen fault types, bounded times/durations, allowlisted config hash, default off |
| Recovery | Local supervisor/Control only; host, API, UI and gateway are outside the recovery path |
| Evidence | Raw NDJSON retained; verifier returns `INVALID` rather than filling gaps; reports cite relative evidence paths and SHA-256 |
| UI/API | Loopback only; no verdict computation in the browser |

The QNX guest runs only project-owned simulated workloads. There is no
physical actuator, production system or arbitrary fault target.

## Failure containment

- **Gateway dies or the client disconnects:** the supervisor is in its own
  session and continues; the host can reconnect or recover the run file.
- **Host process dies:** recovery already running on the guest continues.
  Persisted metadata allows the orchestrator to adopt a live run, but full API
  restart recovery is listed as not fully verified in `docs/STATUS.md`.
- **Control loses Fusion:** it falls back locally within the same cycle.
- **Fusion crashes repeatedly:** the supervisor exhausts its budget and
  latches; Control remains defined and degraded.
- **Telemetry back-pressure:** a full ring increments a dropped counter and
  emits a notice; the cycle is not blocked.
- **Evidence is incomplete:** the verifier returns `INVALID`; the report
  records the reason instead of substituting data.

## Related documents

- [QNX_TECHNOLOGIES.md](QNX_TECHNOLOGIES.md): the exact QNX APIs and call sites.
- [API_REFERENCE.md](API_REFERENCE.md): HTTP/SSE surface.
- [EXPERIMENT_DSL.md](EXPERIMENT_DSL.md): experiment and suite schemas.
- [REPRODUCIBILITY.md](REPRODUCIBILITY.md): clean-checkout procedure and
  evidence verification.
- [TUTORIAL.md](TUTORIAL.md): guided walkthrough of the native mechanisms.
