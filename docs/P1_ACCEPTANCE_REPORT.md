# P1 acceptance report (G3.2)

Status words: **PASS** = accepted with real evidence at the stated level, **BLOCKED** = environment cannot support it, **DEFERRED** = not implemented, with a reason. "LIVE_QNX" means a run on the project-owned VMware QNX 8.0 guest. "HOST_VERIFIED" means host unit/integration tests and stored real logs only; no live QNX run of that feature exists. Timings come from a VM and are not hard real-time results.

| ID | Feature | Status | Level | Evidence |
| --- | --- | --- | --- | --- |
| P1-01 | Bounded CPU load injection | PASS | LIVE_QNX | Build `20261206T153409Z-9498a1a7` (final committed tree, FIX-011). Host API/CLI path, protected cpu-load run `b153dd85-402a-4cc0-9671-eceb14305162`: `COMPLETED`/`PASS`/`LIVE`, 2,649 events, 0 deadline misses, 100% valid output, latency p95 1,151 us, jitter p99 1,311 us, recovery 30.021 ms, measured load 44.605%, 0 required drops. Receipt `artifacts/baseline/p0-g3/fix011-host-path.json`. The earlier build `20261206T134007Z-6ce91bd9` run `9d7c5a90-de1b-435b-a684-83f7c4f5553d` and the direct-Supervisor run `171403c1-bce2-4dec-90ae-e57dd1065c1f` are retained as history. |
| P1-02 | Sensor fault injection | PASS | LIVE_QNX | Same build. Host API/CLI path, protected sensor-fault run `321b7429-2220-40c3-bb27-691235ba6bc6`: `COMPLETED`/`PASS`/`LIVE`, 2,645 events, 0 misses, degraded rate 0.157, recovery 19.605 ms, latency p95 1,018 us, jitter p99 1,285 us, 0 required drops. Control reports `stale_timestamp`. The earlier build `20261206T134007Z-6ce91bd9` run `c9fd644b-4b7e-426b-9e60-127bec152c8b` and the direct-Supervisor run `c2054da4-62c5-4d61-a091-23781fc33dc7` are retained as history. |
| P1-03 | Kernel tracing | PASS (optional, advisory) | LIVE_QNX | Session `20261206T172625Z-e86f15ec`, 2026-12-07, build `20261206T153409Z-9498a1a7`: confirmed `/proc/boot/procnto-smp-instr` via root `pidin -p 1`; one approved, transient `PROCMGR_AID_TRACE` child (uid 1000) captured a 75 s trace during protected C02 run `473f2a27-a638-4aca-b265-b76b5a2fb449` (`COMPLETED`, 2,644 events, SHA-256 `b7263f3c…`). `.kev` 26,558,803 bytes, SHA-256 `f0ba1a5d…`; host SDK `traceprinter` plus `scripts/rl_trace.py`: 1,389,790 events, 582,133 scheduler, 182,346 IPC kernel calls, **0 dropped events**, 0 unparsed lines. A separate 60 s capture proved dropped detection (7 buffers / 4,850 events). Anchored app/kernel time base agrees within 15.7 ms; no user-event identity join claimed. Optional, not part of the frozen matrix or verdict. `docs/P1_KERNEL_TRACE_ASSESSMENT.md`, `artifacts/baseline/p0-g3/20261206T172625Z-e86f15ec/p1-03-trace-live.json`. |
| P1-04 | HAM integration | PASS (optional, privileged) | LIVE_QNX | HAM is an optional QNX add-on package (`com.qnx.qnx800.target.os_services.ham` 0.0.2) that was installed into the host SDP (23 files, exit 0, no new EULA) and deployed to the guest for one bounded session (session `20261206T181053Z-8238f0b9`, VMware snapshot `pre-ham-20261207`). HAM-owned crash of the fixed probe: HAM's own log shows death at 34.403950 s and restart at 34.404554 s (604 us); `rl-ham` measured 739 us death-to-restart signal. Supervisor-owned C02 run on the same guest: 103,738 us exit-to-restart (includes the frozen 100 ms backoff). The two numbers measure different things (HAM restarts a fixed probe, the supervisor restarts Fusion with a handoff) and are not a protected-vs-HAM benchmark. HAM needs root on the guest; one-owner guards refuse a run the supervisor already owns (exit 5) and refuse without explicit opt-in (exit 64). HAM is deprecated in QNX 8.0 documentation in favour of QPLMS. Receipt `artifacts/baseline/p0-g3/20261206T181053Z-8238f0b9/p1-04-ham-live.json`. `docs/P1_HAM_ASSESSMENT.md`. |
| P1-05 | Fault dependency graph | PASS | HOST_VERIFIED | `host/resiliencelab/causality.py`; edges carry evidence references and distinguish confirmed, rule-inferred and temporal-only relations. Host tests pass. No separate live-QNX run exists for the graph itself; it reads stored real logs. |
| P1-06 | Batch regression | PASS | HOST_VERIFIED | `host/resiliencelab/batch.py`: serial execution, thresholds, cancellation, aggregation. Host tests pass. A batch driven against the live guest is NOT_RUN. |
| P1-07 | Observability overhead | PASS | LIVE_QNX | Session `20261206T090724Z-b89da89a`, 40 serial runs, 8 per configuration. All 40 had 0 deadline misses and 100% valid output. Every 95% bootstrap interval includes zero, so no overhead and no improvement is claimed. Kernel tracing not measured. `docs/P1_OVERHEAD_BENCHMARK.md`. |
| P1-08 | Dashboard integration | PASS | Host UI against real stored data | Benchmark view with bootstrap intervals, capability panels, dependency graph, batches, integrity indicator and report export. Kernel trace, HAM and the resource manager appear as `supported` (optional, operator-granted) with their real reasons; they show Unsupported or Disabled only when the ability is missing, and no timeline is drawn for them. UI build and 26 tests pass; screenshots `artifacts/baseline/p0-g3/p1-08-*.png` (local). The screenshots were taken with the target offline; no live run was driven through the UI in this check. |
| P1-09 | QNX codelab | PASS | LIVE_QNX | `docs/CODELAB.md`. Guest run: `ping` 5/5, `bench` 200 cycles with 0 misses, `stall` gives `ETIMEDOUT` then recovers, `kill` gives `EBADF` then `ENOENT`. The first run failed on an inverted guard and was fixed and rerun. A fresh-checkout run by someone other than the author is NOT_RUN. |

## FIX-010 closure: Host API/CLI path for the P1 presets (historical build)

Historical failure (retained, now superseded). On build `20261206T095529Z-f60ac6a6` the Host
API/CLI path rejected both P1 presets at `START_RUN`. The same path passes on
build `20261206T134007Z-6ce91bd9` (receipt
`artifacts/baseline/p0-g3/fix010-host-path.json`). The Gateway answered
`VALIDATION_ERROR: experiment.fault: unknown key 'duration_ms'` because the
shared v1 experiment validator in `target/common/contracts.cpp` allowed only
the `process_crash`/`ipc_delay` fault shape. Observed runs:

- `0dd1891a-15e6-4a6d-a2e3-792a5125b073` (dashboard) and
  `4dc899e1-55c6-445e-857f-b16d3f400c0e` (CLI), cpu-load: `ERROR`/`INVALID`,
  0 events.
- `6f02cf18-71ac-4820-baab-3ab80be5289c` (dashboard), sensor-fault:
  `ERROR`/`INVALID`, 0 events.
- `ec991a67-81ec-43e3-9dd0-174202fff99b` (CPU load) and
  `5808b653-affd-4596-85c0-da05296b4c6f` (sensor fault), both `ERROR`/`INVALID`,
  0 events, reason `GATEWAY_ERROR: GatewayRemoteError:
  VALIDATION_ERROR: experiment.fault: unknown key 'duration_ms'`.
- Guest inventory `20261206T132342Z-e03dd242` contains none of those IDs: no
  Supervisor was spawned.

Fix (additive, build `20261206T134007Z-6ce91bd9`):

- `target/common/contracts.cpp` `validate_experiment` now accepts `cpu_load`
  (`at_ms`, `intensity_percent` 1-100, `duration_ms` 1-30000) and
  `sensor_fault` (`at_ms`, `duration_ms` 1-5000, 1-4 unique registered modes,
  at least a 50 ms sub-window per mode) with the second-level cross-field
  rules from the Host model. `emit_canonical` emits the fields in sorted order,
  so the recomputed SHA-256 equals the Host `config_hash`
  `4017693101e6f3e5f2da239f674f29a8df4a9b02272c79d9200d3d4859a14a4c`
  (cpu-load) and
  `1fed6fb7b9074d6f779e84f728fbf2b6bd570668c6bff31baccb1570d6ec0acd`
  (sensor-fault). The v1 crash/delay branches and their canonical bytes are
  unchanged, and `tests/fixtures/contract/v1.ndjson` is byte-identical
  (SHA-256 `b212f28ca8b73af0b3da323b4c8ae185ba987d0efca1333329d6cb60fc2d0779`).
- The same validator now accepts the P1 event surface the Gateway relays:
  `CPU_LOAD`/`SENSOR_FAULT` with `schema_version: 2`, the `cpuload` source and
  service, and `cpu_load`/`sensor_fault` fault types with `sensor`/`cpuload`
  targets. A new 36-case fixture (`tests/fixtures/contract/p1.ndjson`) adds
  4 positive presets (canonical bytes and Host SHA-256 checked in the guest),
  17 negative experiment cases and 15 event cases. `t03-contract` runs
  109 cases (73 unchanged v1 + 36 P1) and PASSed in the guest:
  `artifacts/env/20261206T134138Z-fff579eb/integration-t03-contract.json`.
- The first live attempt still ended `INVALID`: the Host's own stored-event
  re-encoding wrote `CPU_LOAD.data.measured_percent` as a JSON string, so the
  independent verifier rejected its own output. Run
  `b1c4fd61-458a-4e7a-a097-2cada6e46a41` is retained unchanged as that
  observed failure. `host/resiliencelab/orchestrator.py` now keeps that field
  numeric; a host regression test covers the round trip.

New live evidence (Host CLI/API, same `RunManager` path as the dashboard):

- cpu-load `9d7c5a90-de1b-435b-a684-83f7c4f5553d`: `COMPLETED`/`PASS`/`LIVE`,
  2,648 events, 0 deadline misses, 100% valid output, latency p95 1,466 us,
  jitter p99 1,653 us, recovery 20.156 ms, 0 required drops.
- sensor-fault `c9fd644b-4b7e-426b-9e60-127bec152c8b`: `COMPLETED`/`PASS`/`LIVE`,
  2,644 events, 0 misses, degraded rate 0.159, recovery 29.529 ms, 0 required
  drops.

Both reports are under `artifacts/runs/<run_id>/`; the combined receipt is
`artifacts/baseline/p0-g3/fix010-host-path.json`. The build changes only
`rl-gateway` and `rl-contract-check`; Supervisor, sensor, fusion, control and
`rl-cpuload` hashes are identical to the previous build, and `target-smoke`
hash-matched all 15 deployed files with P00-P07 PASS.

## Final build re-run (FIX-011)

The final build `20261206T153409Z-9498a1a7` was produced from committed
`HEAD` `f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b`. `target-deploy`
`20261206T153442Z-5ae5befe` PASS (15 files, download hash verify),
`target-smoke` `20261206T153455Z-da2c3c2c` PASS (P00-P07),
`t03-contract` `20261206T153507Z-db05e166` PASS (109 cases) and
`t06-gateway` `20261206T153511Z-e9cfb0a4` PASS. The same build was used for
matrix `20261206T153820Z-20b12e7f` (24/24 PASS) and for the Host API/CLI
presets:

- cpu-load `b153dd85-402a-4cc0-9671-eceb14305162`: `COMPLETED`/`PASS`/`LIVE`,
  2,649 events, 0 deadline misses, 100% valid output, latency p95 1,151 us,
  jitter p99 1,311 us, recovery 30.021 ms, measured load 44.605%, 0 required
  drops.
- sensor-fault `321b7429-2220-40c3-bb27-691235ba6bc6`: `COMPLETED`/`PASS`/`LIVE`,
  2,645 events, 0 misses, degraded rate 0.157, latency p95 1,018 us, jitter
  p99 1,285 us, recovery 19.605 ms, 0 required drops.

Both reports are under `artifacts/runs/<run_id>/`; the combined receipt is
`artifacts/baseline/p0-g3/fix011-host-path.json`. Build
`20261206T153409Z-9498a1a7` differs from `20261206T134007Z-6ce91bd9` only in
`rl-fusion` (FIX-011); the contract, gateway and P1 preset bytes are unchanged,
and `t03-contract` still reports 109 cases (34 accepted, 75 rejected).

## Entries for the public feature list

Allowed: P1-01, P1-02, P1-05, P1-06 (stating HOST_VERIFIED), P1-07 (stating "no distinguishable difference"), P1-09, and as optional features that need an operator-granted guest privilege: P1-03 kernel tracing and P1-04 HAM.
Not allowed: any claim that HAM or tracing is part of the default matrix, or a HAM-versus-supervisor performance claim.

## Gate result

G3.2 holds for the Host API/CLI path on the final build `20261206T153409Z-9498a1a7`: FIX-010 and FIX-011 are fixed, both P1 presets complete `PASS`/`LIVE`, and the v1 fixture is unchanged. The earlier `20261206T134007Z-6ce91bd9` result is retained as superseded history. Historical note (2026-12-06): blocked items had a risk decision - no effect on P0, features hidden or shown as Unsupported in the dashboard. Kernel tracing, HAM and the resource manager later ran live as optional, operator-granted features (P1-03/P1-04 rows above and `docs/STATUS.md` "Post-submission additions").
