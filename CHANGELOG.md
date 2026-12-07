# Changelog

All notable changes to this repository are recorded here. The format follows
Keep a Changelog. `v1.0.0` was released on 2026-12-06 at
`0b3dcff273742bedc369204cbf0d101c6509bbbd`. `v1.0.1` was released on 2026-12-07
and adds the live optional features plus documentation corrections.

Verification labels used below:

- `LIVE_QNX`: executed against the project-owned QNX 8.0 guest.
- `HOST_ONLY`: host tests or UI checks with no guest contact.
- `REPLAY`: recomputed from retained NDJSON, not a new live fault.
- `NOT_RUN` / `BLOCKED`: not executed or not permitted.

## [Unreleased]

### Fixed

- `host/tests/test_llm_diagnostics.py` is isolated from `RL_DEEPSEEK_API_KEY`
  and `RL_LLM_DIAGNOSTICS` by an autouse fixture, so the suite no longer
  depends on the caller's shell environment.
- Stale blocked/unsupported statements about kernel tracing, the resource
  manager, HAM and LLM diagnosis were corrected in `README.md`, `CHANGELOG.md`,
  `docs/STATUS.md`, `docs/SUBMISSION_CHECKLIST.md`, `docs/API_REFERENCE.md`,
  `docs/REPRODUCIBILITY.md`, the P1/P2 acceptance reports, the demo documents,
  `docs/DEVPOST_SUBMISSION.md` and `docs/RELEASE_PACKAGE.md`.
- FIX-011: Fusion kept its 50 ms heartbeat alive through teardown. The
  supervisor's 150 ms heartbeat-miss watchdog could kill a healthy Fusion exit
  under QEMU/TCG before its summary reached the supervisor, producing
  `run-incomplete`. `target/workloads/fusion.cpp` now stops and joins the
  heartbeat only after `report_summary`. No threshold, preset, experiment,
  protected assertion or verifier rule changed. Build
  `20261206T153409Z-9498a1a7` is the first committed-tree build with this fix;
  only `rl-fusion` differs from build `20261206T134007Z-6ce91bd9`
  (`dc911cb3` vs `b423ceb0`). The QEMU series on that build is 10/10 protected
  C02 PASS, all with independent verifier PASS.
- FIX-010: the Gateway experiment validator now accepts the additive P1
  `cpu_load` and `sensor_fault` fault shapes with the Host bounds and emits
  them in canonical order, so the Host API/CLI/dashboard can start both
  presets. The P1 event surface (`CPU_LOAD`, `SENSOR_FAULT`, `cpuload` source
  and service, `schema_version: 2`) is validated too. The v1 crash/delay
  canonical bytes and `tests/fixtures/contract/v1.ndjson` are unchanged; a
  new 36-case P1 fixture makes `t03-contract` 109 cases. Build
  `20261206T134007Z-6ce91bd9` (working tree at HEAD `7457a45c`; only
  `rl-gateway` and `rl-contract-check` changed): live Host-path cpu-load
  `9d7c5a90-de1b-435b-a684-83f7c4f5553d` and sensor-fault
  `c9fd644b-4b7e-426b-9e60-127bec152c8b` both `COMPLETED`/`PASS`/`LIVE`. That
  build and matrix `20261206T134658Z-6b7c7edc` are now superseded history.
  The first Host-path attempt was `INVALID` because stored
  events wrote `measured_percent` as a string; that run is retained and the
  encoder is fixed. The previous matrix `20261206T160300Z-a3b00233` is
  superseded history.

### Changed

- Final build and matrix: build `20261206T153409Z-9498a1a7` from committed
  `HEAD` `f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b` (manifest
  `source_revision` matches; 15 files, 29 sources). Formal matrix
  `20261206T153820Z-20b12e7f`, manifest SHA-256
  `42e1d6e15e22f782fc7274ba65debf567be465a374b099a553d4b83219ffc377`:
  24/24 PASS, 22 live QNX runs. C02 recovery median 190.375 ms
  [189.513, 190.556]; C01 valid output 0.201; D01 miss rate 0.101. Provenance
  verifier exit `0` (22 live rows, 74 manifest hashes, 0 problems). The
  VMware result is unchanged in scope; the QEMU caveat is no longer TCG
  flakiness: the earlier failures were the FIX-011 defect and are retained as
  pre-fix history.

### Added

- `LICENSE` (Apache License 2.0) and `NOTICE` (copyright 2026 FLmhp), on the owner's instruction. `rl.py release-check` now requires them instead of a pending-licence statement.

Changes after `baseline-p0-g3` (`a7c1aad`), grouped by kind.

### Added

- Public acceptance records: `docs/P1_ACCEPTANCE_REPORT.md` and
  `docs/P2_ACCEPTANCE_REPORT.md`, with PASS/HOST_VERIFIED/BLOCKED status per
  feature. Kernel tracing, HAM and the native resource manager are recorded as
  blocked; multi-target is single-node only; diagnostics are rule-based with no
  LLM. (superseded by the 2026-12-07 optional-feature entries below)
- An optional QEMU QNX target bring-up behind a host-key approval gate
  (`docs/QEMU_TARGET.md`). Image build, boot and sshd transport passed.
  Authenticated SSH is blocked on the owner's first host-key approval and
  deployment, smoke and C02 on QEMU are `NOT_RUN`. No QEMU result is used as
  live evidence.
- A clean-room dry run (`docs/CLEANROOM_REPORT.md`) and a source/configuration
  security review (`docs/SECURITY_REVIEW.md`). The clean tree used a fresh
  Python environment, ran the host and scripts suites, cross-built with SDK GCC
  12.2.0, and re-ran the release check. Its release check exited `2` on the
  README results, matrix manifest and ignored-local-docs checks because the
  local matrix bundle and the two local-only setup documents are absent in a
  public-only checkout; no result was fabricated.
- Evidence-cited fault causality graph over stored v1 events and reports
  (`host/resiliencelab/causality.py`), with `GET /api/v1/runs/{id}/causality`.
  Every node and edge cites real event ids. Verified with HOST_ONLY tests and
  REPLAY analysis over stored runs; it is not a live fault generator.
- Advisory run diagnosis (`host/resiliencelab/diagnostics.py`), with
  `GET /api/v1/runs/{id}/diagnosis`. The default provider is deterministic and
  rule-based; an external provider is only used when explicitly configured.
  The diagnosis cannot change a stored verdict. HOST_ONLY/REPLAY coverage.
- Serial regression batches (`host/resiliencelab/batch.py`), the strict suite
  format under `experiments/suites/`, threshold gates, `required`/`advisory`/
  `expected_negative` classes, baseline deltas and stable `batch-result`
  documents. The shipped suite is `experiments/suites/p0-regression.yaml`.
  HOST_ONLY coverage; batch results from a live backend are labelled `LIVE_QNX`
  only when `data_mode` is exactly `live`.
- Optional host target registry and portability notes
  (`host/resiliencelab/targets.py`, `docs/MULTI_TARGET.md`,
  `docs/HARDWARE_PORTABILITY.md`). This is a descriptor/validation boundary
  only. No second QNX VM, multi-node deployment or physical board was executed;
  the separate QEMU bring-up is recorded below.
- Bounded CPU-load and sensor-fault target scenarios
  (`experiments/cpu-load.yaml`, `experiments/sensor-fault.yaml`,
  `target/workloads/cpuload.cpp`, the extended fault program in
  `target/supervisor/main.cpp`), plus host verification and UI views.
  LIVE_QNX on build `20261206T074434Z-bbd23631`: all four P1 cases exited `0`
  after the fixes below. Protected CPU load: 0 deadline misses, latency p95
  1,243 us, jitter p99 1,506 us, recovery 19.7 ms. Protected sensor fault:
  0 misses, degraded rate 0.158, recovery 30.2 ms, 0 required drops.
  **Recorded finding:** a 50% duty-cycled `SCHED_OTHER` load produced no
  deadline misses in either mode, so the CPU-load scenario does not separate
  protected from unprotected behaviour; do not claim that it does.
- Dashboard analysis, capability and batch views (`ui/`), and a native-IPC
  fault-recovery codelab (`docs/CODELAB.md`, `codelab/`). The UI checks are
  HOST_ONLY (typecheck, Vitest, build). The codelab was run live: `ping` 5/5,
  `bench` 200 cycles with 0 misses, `stall` timed out and recovered, `kill`
  returned `EBADF` then `ENOENT`, all exit `0`.
- A bounded native 60-second watchdog diagnostic
  (`integration --case t02-watchdog`). LIVE_QNX: the default watchdog fired
  after 60.009870707 s of QNX monotonic time, emitted `RL_WATCHDOG_TIMEOUT`,
  and reaped all three registered children with no survivors.
- Public reference documentation: `docs/API_REFERENCE.md`,
  `docs/EXPERIMENT_DSL.md`, `docs/ARCHITECTURE.md`,
  `docs/QNX_TECHNOLOGIES.md`, `docs/REPRODUCIBILITY.md`, `SECURITY.md`,
  `CONTRIBUTING.md`, `THIRD_PARTY_NOTICES.md` and this changelog. These are
  documentation, not new live evidence.
- One atomic retained-read path for guest evidence and live-run reattachment
  (`events.raw.ndjson`, `run.json`, adoption helpers). The API process-restart
  path was implemented, but full API restart recovery remains listed as not
  fully verified in `docs/STATUS.md`.
- Kernel tracing (P1-03), `LIVE_QNX`, optional: a bounded 75 s capture by a
  uid-1000 child launched with only `PROCMGR_AID_TRACE` recorded 1,389,790
  parsed events with 0 dropped and 0 unparsed lines (session
  `20261206T172625Z-e86f15ec`). The runner account alone is still denied, and
  kernel trace stays separate from application event logs.
- Native resource manager (P2-02), `LIVE_QNX`, optional: real character-device
  nodes under `/dev/resiliencelab`, and 9/9 client checks (stat, read, devctl
  query, stale freeze, expiry, anomaly and out-of-range rejection) passed in
  the same session; `SIGTERM` and `SIGKILL` both removed the node with no
  survivor. It needs an operator-granted `PROCMGR_AID_PATHSPACE` launch and is
  not in the default build.
- HAM (P1-04), `LIVE_QNX`, optional: HAM (QNX add-on package 0.0.2) restarted
  its own fixed probe 604 us after death in one bounded root session (session
  `20261206T181053Z-8238f0b9`); the supervisor-owned C02 comparison restarted
  Fusion 103,738 us after exit including the 100 ms backoff. The two measure
  different things; no HAM-versus-supervisor benchmark is claimed.
- Opt-in DeepSeek diagnosis (P2-01b), `LIVE_LLM`: `deepseek-flash` on three
  real runs, 58 citations verified, 0 unknown. It is advisory, off by
  default and has no target or fault-injection access; rule-based diagnosis
  remains the default.
- Capability entries `kernel_trace`, `ham` and `resource_manager` now report
  `supported`, each with the operator-granted ability and the default-matrix
  exclusion in its reason.
- Demo v3 (`artifacts/media/out/v3/resiliencelab-demo-v3.mp4`, 176.967 s)
  published at `https://youtu.be/kdrzzoQC0I4`. It differs from v2 only in the end card (adds
  `release v1.0.1`) and the conclusion card (109-case shared contract fixture,
  73 v1 + 36 P1); narration audio, SRT cues and clips are unchanged.
- The release package now ships the new live receipts flat under `receipts/`:
  `p1-03-trace-live.json`, `p2-02-resmgr-live.json` (replacing the old BLOCKED
  receipt), `p1-04-ham-live.json`, `LLM_DIAGNOSTICS_RECEIPT.md` and
  `citation-check.json`.

### Changed

- Final live verification now cites the clean-tree matrix
  `20261206T160300Z-a3b00233` (build `20261206T095529Z-f60ac6a6`, source
  `050f6e3fb257d434736b09ed5fdef642c40db9b6`): 24/24 entries PASS, 22 live QNX
  runs, C02 recovery median 190.063 ms and D01 deadline-miss rate 0.101. The
  historical matrix `20261205T170231Z-b4ac436f` (source `UNBORN`) is unchanged.
- `README.md` now has an explicit status paragraph, a feature/status table with
  live, host-verified and blocked items, a QNX 8.0 build section, QEMU and
  VMware scope, and a `Known limitations` section.
- The host report/analysis surface now labels provenance consistently:
  `data_mode` is `live` or `replay`; only `live` may be `LIVE_QNX`. Report
  export bundles carry report, integrity, causality and diagnosis sections.
- The capability endpoint reports honest optional-feature status and reasons,
  including `kernel_trace` (blocked), `ham` (unsupported),
  `resource_manager` (disabled) and `multi_target` (disabled). Later superseded:
  kernel tracing, HAM and the resource manager report `supported` as optional,
  operator-granted features; `multi_target` remains `disabled`.
- SSE resume now treats `Last-Event-ID` as the last delivered event and resumes
  after it, while the dashboard's `last_event_id` query remains an inclusive
  cursor. The acknowledged event is not replayed.
- Archive downloads are isolated per run, and matrix retention accepts a fresh
  release without weakening the retention checks.
- Guest storage now records and pins the backing partition of a relocated
  project directory, with admission checks and rollback material retained.
- The public release checker scans new fixtures and the public file list; the
  public tree was sanitised and its file list refreshed.

### Fixed

- CPU-load telemetry emitted a service name the host rejected
  (`EVENT_PARSE`); the supervisor now emits the registered `cpuload` service.
- Sensor sample caching dropped the injected-fault status, so Control logged
  `no_sample` instead of the real reason. The upstream sensor status is now
  forwarded and named.
- The codelab's inverted system-message guard returned `ENOSYS` for every
  request; it was corrected and rerun live.
- A live-run download could interleave archive work across runs; downloads
  are now isolated.
- SSE resume could replay or lose the last acknowledged event; the resume path
  was corrected and host-tested.

### Tests and evidence

- `release-check` passes 11/11 automated checks in the developer tree, including
  the public file list, private-string and secret scans, the README results
  against the final matrix manifest, both dependency locks and the status gates.
  The single remaining human-required submission item (judging availability
  through 2027-01-29 17:00 EST) is listed separately and is not counted as
  PASS.
- P1 live failures and their verbatim fixture lines were retained; regressions
  were added without relaxing an assertion.
- The preserved native telemetry-overflow run was independently reverified
  `INVALID` with `ring_full` and 154 dropped Control records. This is
  `DERIVED_REPLAY_NOT_LIVE_FAULT`; a fresh controlled overflow remains
  `NOT_RUN`.
- Offline mutations of one preserved real QNX log (gap, duplicate, reorder,
  truncation, corrupt record, no terminal event) independently verified
  `INVALID`; the unmodified run remained PASS. `REPLAY`.
- Host tests, runner-script tests and UI checks are `HOST_ONLY`. They do not
  establish QNX acceptance.

### Known limitations and unverified work

The first four bullets record the state on 2026-12-06 and are historical: the
three optional features and the QEMU target were completed later (see the
2026-12-07 optional-feature entries above and `docs/QEMU_TARGET.md`).

- Historical (2026-12-06): kernel tracing was `BLOCKED`: the guest ships
  `tracelogger`, but `tracelogger -s 1` as the unprivileged runner failed with
  `tracelog_start: Operation not permitted` and wrote 0 bytes. A trace
  privilege is a guest-administrator action and was not attempted then.
- Historical (2026-12-06): HAM was `BLOCKED/unsupported`: no HAM binaries or
  libraries existed in the SDK target tree or guest `/system/bin` until the
  optional add-on package was installed.
- Historical (2026-12-06): the native resource manager (P2-02) was `BLOCKED`:
  the optional binary cross-compiled, but the unprivileged guest account could
  not register `/dev/resiliencelab` (`pathspace_denied`). No plain-file
  fallback exists.
- Historical (2026-12-06): QEMU was partially brought up: image build, boot and
  sshd transport passed, but authenticated SSH awaited the owner's first
  host-key approval, and deployment, smoke and C02 were `NOT_RUN`. It later
  passed on the rebuilt image, as recorded in `docs/QEMU_TARGET.md`. Physical
  hardware is `NOT_RUN`. The live matrix evidence is a VMware QNX 8.0.0 x86_64
  guest (2 vCPU / 2048 MiB) and is not a hardware real-time guarantee.
- Multi-target execution is single-node only; a second QNX VM and multi-node
  results are `NOT_RUN`.
- A fresh controlled telemetry overflow, API restart recovery, multi-client
  SSE, a real (non-simulated) unreachable-target 503, live comparisons with
  more than one round or two freshly executed sides, and a second live delay
  run are not fully verified.
- Responsive/mobile and light-theme dashboard variants were not verified.
- No functional-safety certification is claimed.

## Baseline

The local tag `baseline-p0-g3` records the committed P0 snapshot and the
historical G0-G3 evidence recheck. It is not a published release and does not
change the `UNBORN` source revision recorded by the original T10 matrix.

## Post-submission additions (2026-12-07)

- `LIVE_QNX`: kernel tracing (1,389,790 events, 0 dropped), native resource manager (9/9 checks, node cleanup) and HAM (one bounded root session) pass as optional features that need an operator-granted guest privilege. They are not part of the default matrix.
- `LIVE_LLM`: opt-in DeepSeek diagnosis with citation checking; 58 citations verified, 0 unknown, on three real runs. Rule-based diagnosis stays the default.
- Capability status `supported` added to the API and dashboard.
- Manual English captions uploaded to the YouTube demo.
