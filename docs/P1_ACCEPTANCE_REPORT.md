# P1 acceptance report (G3.2)

Status words: **PASS** = accepted with real evidence at the stated level, **BLOCKED** = environment cannot support it, **DEFERRED** = not implemented, with a reason. "LIVE_QNX" means a run on the project-owned VMware QNX 8.0 guest. "HOST_VERIFIED" means host unit/integration tests and stored real logs only; no live QNX run of that feature exists. Timings come from a VM and are not hard real-time results.

| ID | Feature | Status | Level | Evidence |
| --- | --- | --- | --- | --- |
| P1-01 | Bounded CPU load injection | PASS | LIVE_QNX | Build `20261206T074434Z-bbd23631`. Protected run: 0 deadline misses, latency p95 1,243 us, jitter p99 1,506 us, recovery 19.7 ms. Independent re-verification: `artifacts/baseline/p0-g3/p1-live-verification.json`. The first attempt failed on three code defects and is retained (`artifacts/env/20261206T110001Z-a3b00151/` to `...154/`). |
| P1-02 | Sensor fault injection | PASS | LIVE_QNX | Same build. Protected run: 0 misses, degraded rate 0.158, recovery 30.2 ms, 0 required drops. Control reports `stale_timestamp` after the cache fix (commit `5b3faa0`). |
| P1-03 | Kernel tracing | BLOCKED | Guest probe | `tracelogger` on the guest exits 255 with `tracelog_start: Operation not permitted`; `pidin -p 1` is also denied, so the booted kernel variant is unconfirmed. No trace was captured and no application event is presented as a kernel trace. `docs/P1_KERNEL_TRACE_ASSESSMENT.md`, `artifacts/baseline/p0-g3/p1-03-trace-guest-check.json`. |
| P1-04 | HAM integration | BLOCKED / DEFERRED | SDK inspection | The installed SDP has HAM documentation but no `ham`, `hamctrl`, `libham` or header. Supervisor stays the only recovery backend. `docs/P1_HAM_ASSESSMENT.md`. |
| P1-05 | Fault dependency graph | PASS | HOST_VERIFIED | `host/resiliencelab/causality.py`; edges carry evidence references and distinguish confirmed, rule-inferred and temporal-only relations. Host tests pass. No separate live-QNX run exists for the graph itself; it reads stored real logs. |
| P1-06 | Batch regression | PASS | HOST_VERIFIED | `host/resiliencelab/batch.py`: serial execution, thresholds, cancellation, aggregation. Host tests pass. A batch driven against the live guest is NOT_RUN. |
| P1-07 | Observability overhead | PASS | LIVE_QNX | Session `20261206T090724Z-b89da89a`, 40 serial runs, 8 per configuration. All 40 had 0 deadline misses and 100% valid output. Every 95% bootstrap interval includes zero, so no overhead and no improvement is claimed. Kernel tracing not measured. `docs/P1_OVERHEAD_BENCHMARK.md`. |
| P1-08 | Dashboard integration | PASS | Host UI against real stored data | Benchmark view with bootstrap intervals, capability panels, dependency graph, batches, integrity indicator and report export. Kernel trace, HAM and the resource manager appear as Unsupported or Disabled with their real reasons and no timeline. UI build and 26 tests pass; screenshots `artifacts/baseline/p0-g3/p1-08-*.png` (local). The screenshots were taken with the target offline; no live run was driven through the UI in this check. |
| P1-09 | QNX codelab | PASS | LIVE_QNX | `docs/CODELAB.md`. Guest run: `ping` 5/5, `bench` 200 cycles with 0 misses, `stall` gives `ETIMEDOUT` then recovers, `kill` gives `EBADF` then `ENOENT`. The first run failed on an inverted guard and was fixed and rerun. A fresh-checkout run by someone other than the author is NOT_RUN. |

## Entries for the public feature list

Allowed: P1-01, P1-02, P1-05, P1-06 (stating HOST_VERIFIED), P1-07 (stating "no distinguishable difference"), P1-09.
Not allowed: kernel tracing, HAM.

## Gate result

G3.2 holds. Blocked items have a risk decision: no effect on P0, features hidden or shown as Unsupported in the dashboard.
