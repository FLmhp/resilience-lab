# P1 acceptance report (G3.2)

Status words: **PASS** = accepted with real evidence at the stated level, **BLOCKED** = environment cannot support it, **DEFERRED** = not implemented, with a reason. "LIVE_QNX" means a run on the project-owned VMware QNX 8.0 guest. "HOST_VERIFIED" means host unit/integration tests and stored real logs only; no live QNX run of that feature exists. Timings come from a VM and are not hard real-time results.

| ID | Feature | Status | Level | Evidence |
| --- | --- | --- | --- | --- |
| P1-01 | Bounded CPU load injection | PASS | LIVE_QNX | Build `20261206T074434Z-bbd23631`. Protected run: 0 deadline misses, latency p95 1,243 us, jitter p99 1,506 us, recovery 19.7 ms. Independent re-verification: `artifacts/baseline/p0-g3/p1-live-verification.json`. The first attempt failed on three code defects and is retained (`artifacts/env/20261206T110001Z-a3b00151/` to `...154/`). The accepted run used the direct Supervisor path; the Host API/CLI path is INVALID on the final-matrix build (see below). |
| P1-02 | Sensor fault injection | PASS | LIVE_QNX | Same build. Protected run: 0 misses, degraded rate 0.158, recovery 30.2 ms, 0 required drops. Control reports `stale_timestamp` after the cache fix (commit `5b3faa0`). The accepted run used the direct Supervisor path; the Host API/CLI path is INVALID on the final-matrix build (see below). |
| P1-03 | Kernel tracing | BLOCKED | Guest probe | `tracelogger` on the guest exits 255 with `tracelog_start: Operation not permitted`; `pidin -p 1` is also denied, so the booted kernel variant is unconfirmed. No trace was captured and no application event is presented as a kernel trace. `docs/P1_KERNEL_TRACE_ASSESSMENT.md`, `artifacts/baseline/p0-g3/p1-03-trace-guest-check.json`. |
| P1-04 | HAM integration | BLOCKED / DEFERRED | SDK inspection | The installed SDP has HAM documentation but no `ham`, `hamctrl`, `libham` or header. Supervisor stays the only recovery backend. `docs/P1_HAM_ASSESSMENT.md`. |
| P1-05 | Fault dependency graph | PASS | HOST_VERIFIED | `host/resiliencelab/causality.py`; edges carry evidence references and distinguish confirmed, rule-inferred and temporal-only relations. Host tests pass. No separate live-QNX run exists for the graph itself; it reads stored real logs. |
| P1-06 | Batch regression | PASS | HOST_VERIFIED | `host/resiliencelab/batch.py`: serial execution, thresholds, cancellation, aggregation. Host tests pass. A batch driven against the live guest is NOT_RUN. |
| P1-07 | Observability overhead | PASS | LIVE_QNX | Session `20261206T090724Z-b89da89a`, 40 serial runs, 8 per configuration. All 40 had 0 deadline misses and 100% valid output. Every 95% bootstrap interval includes zero, so no overhead and no improvement is claimed. Kernel tracing not measured. `docs/P1_OVERHEAD_BENCHMARK.md`. |
| P1-08 | Dashboard integration | PASS | Host UI against real stored data | Benchmark view with bootstrap intervals, capability panels, dependency graph, batches, integrity indicator and report export. Kernel trace, HAM and the resource manager appear as Unsupported or Disabled with their real reasons and no timeline. UI build and 26 tests pass; screenshots `artifacts/baseline/p0-g3/p1-08-*.png` (local). The screenshots were taken with the target offline; no live run was driven through the UI in this check. |
| P1-09 | QNX codelab | PASS | LIVE_QNX | `docs/CODELAB.md`. Guest run: `ping` 5/5, `bench` 200 cycles with 0 misses, `stall` gives `ETIMEDOUT` then recovers, `kill` gives `EBADF` then `ENOENT`. The first run failed on an inverted guard and was fixed and rerun. A fresh-checkout run by someone other than the author is NOT_RUN. |

## Host API/CLI path for the P1 presets on build `20261206T095529Z-f60ac6a6`

The accepted P1-01/P1-02 runs above were produced by the direct Supervisor
integration path (`rl.py integration --case t12-*`), which starts
`rl-supervisor` over SSH and does not send `START_RUN` through the Gateway.
The Host API, CLI and dashboard do use `START_RUN`.

On the final-matrix build that path rejects both P1 presets before any
workload starts. The Gateway answers
`VALIDATION_ERROR: experiment.fault: unknown key 'duration_ms'` because the
shared frozen v1 experiment validator in `target/common/contracts.cpp` allows
only the `process_crash`/`ipc_delay` fault shape. The Gateway's preset table
and the Supervisor already support the P1 presets; the validator was never
extended for the additive P1 fault fields.

Observed evidence:

- `0dd1891a-15e6-4a6d-a2e3-792a5125b073` (dashboard) and
  `4dc899e1-55c6-445e-857f-b16d3f400c0e` (CLI), cpu-load: `ERROR`/`INVALID`,
  0 events, `GATEWAY_ERROR: GatewayRemoteError`.
- `6f02cf18-71ac-4820-baab-3ab80be5289c` (dashboard), sensor-fault:
  `ERROR`/`INVALID`, 0 events.
- `ec991a67-81ec-43e3-9dd0-174202fff99b` (CLI, cpu-load) and
  `5808b653-affd-4596-85c0-da05296b4c6f` (CLI, sensor-fault), reproduced with
  the host reason detail: `GATEWAY_ERROR: GatewayRemoteError:
  VALIDATION_ERROR: experiment.fault: unknown key 'duration_ms'`.
- Guest storage inventory (`20261206T132342Z-e03dd242`) contains none of the
  rejected run IDs: `START_RUN` failed before a Supervisor was spawned, so no
  guest run directory or stale process was involved.
- The deployment is the expected build: `target-smoke` session
  `20261206T131957Z-32f5956d`, exit 0, 14/14 hashes matched, P00-P07 PASS.
- The same build still runs the P1 workloads through the direct Supervisor
  path: `171403c1-bce2-4dec-90ae-e57dd1065c1f` (cpu-load, 0 misses, p95
  1,874 us, jitter p99 2,043 us, recovery 20.019 ms, 2,648 events) and
  `c2054da4-62c5-4d61-a091-23781fc33dc7` (sensor-fault, 0 misses, degraded
  0.160, recovery 39.828 ms, 0 required drops, 2,645 events), both PASS.
- Protected C02 on the same deployment after the host diagnostic change:
  `c21b10c2-a227-4d87-b9db-1523bea2986d`, `COMPLETED`/`PASS`/`LIVE`,
  2,643 events, recovery 190.402 ms, 0 misses.

Impact: the final-matrix build supports the P1 workloads at the target layer
but not through the product's live API/CLI/dashboard start path. The fix is a
target source change (additive fault validation plus canonical hash emission
in `target/common/contracts.cpp`), so it needs a new build, deploy and matrix;
the decision is tracked as `FIX-010` in `docs/DEFECT_REGISTER.md`. Until then
P1-01/P1-02 must not be presented as a Host API pass on this build.

## Entries for the public feature list

Allowed: P1-01, P1-02, P1-05, P1-06 (stating HOST_VERIFIED), P1-07 (stating "no distinguishable difference"), P1-09.
Not allowed: kernel tracing, HAM.

## Gate result

G3.2 holds for the direct Supervisor path. Blocked items have a risk decision: no effect on P0, features hidden or shown as Unsupported in the dashboard. The Host API/CLI path for P1-01/P1-02 is currently INVALID on build `20261206T095529Z-f60ac6a6` (target Gateway validator defect `FIX-010`); do not call those presets through the Host API until a fixed build is deployed and re-accepted.
