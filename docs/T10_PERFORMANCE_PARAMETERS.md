# T10 performance parameters (frozen before the formal matrix)

Status: frozen on 2026-12-06, before the first formal matrix round. No
threshold, run parameter or acceptance rule in this document may change after
results are seen. The matrix runner records this file's SHA-256 in the
matrix environment record before round 1.

This is a pre-registered measurement plan, not a certification. VMware/QNX
timing is not a hardware real-time guarantee.

## Frozen workload and contract parameters

| Parameter | Value |
| --- | --- |
| Workload | `virtual_sdv` |
| Seed | 42 |
| Duration | 12,000 ms |
| Warmup | 2,000 ms |
| Control/Sensor period | 10,000 µs |
| Control deadline | 10,000 µs |
| Fusion period | 20,000 µs |
| Protected RPC timeout | 3,000 µs |
| Unprotected RPC timeout | 30,000 µs |
| Max sample age | 60,000 µs |
| Crash fault | `process_crash` at 4,000 ms, target `fusion`, id `crash-1` |
| Delay fault | `ipc_delay` 30 ms for 1,000 ms at 4,000 ms, target `fusion`, id `delay-1` |
| Restart policy | protected: restart, max 3, 100 ms backoff, 3 stable cycles |
| E04 | fixed `fusion-restart-exhaust` preset: generation 1 dies at 4,000 ms; each of the 3 protected restart attempts is killed 250 ms after it reports Running; no fifth generation |

## Frozen assertions

| Metric | Operator | Frozen value |
| --- | --- | --- |
| `control.deadline_miss_rate` | `<=` | 0.01 |
| `control.valid_output_rate` | `>=` | 0.99 |
| `recovery.duration_ms` (crash protected) | `<=` | 500 |
| `telemetry.required_dropped` | `==` | 0 |

A strict `>` finish time counts as a deadline miss; finishing exactly at the
deadline does not. Percentiles are never averaged. An assertion is evaluated
at full precision and only rounded for display.

Unprotected comparison rows keep the applicable assertions as advisory, as
fixed by the v1 comparison contract; they are never presented as protected
acceptance.

## Frozen matrix

- Core cases, fixed alternating order, repeated for each round:
  `B01` (none/protected), `B02` (none/unprotected), `C01` (crash/unprotected),
  `C02` (crash/protected), `D01` (delay/unprotected), `D02` (delay/protected).
- Formal rounds: **3** (minimum). Each core case therefore must produce at
  least 3 raw runs.
- Single cases per matrix: `N01`, `E01`, `E02`, `E03`, `E04`, `E05`.
- Rest interval between rounds: 5 s.
- Between runs: one fixed guest cleanup command that first reads the QNX
  process table and refuses if any `rl-sensor`, `rl-fusion`, `rl-control`,
  `rl-supervisor` or `rl-gateway` process is present, then removes only the
  current release's `runs/*`. No other guest path is deleted.
- Disk guard: at least 8,192 KiB free on `/data` before each run; otherwise
  the matrix is BLOCKED (no fake run).
- Host rule: formal rounds run only after the operator's explicit QUIET
  signal; the observed host CPU samples are recorded in the environment
  record. No threshold changes after seeing load or results.

## Reporting rules

- Every run retains raw per-round values, the run ID, events SHA-256, build ID,
  source revision, scheduling facts, verdict and evidence path.
- Each core case reports the cross-round median and [min, max] per metric with
  `n` and missing counts. Failures and INVALIDs stay in the table and are not
  replaced by a rerun.
- `recovery.duration_ms` is null when there is no stable recovery; it is never
  filled with 0.
- A PILOT matrix is labelled PILOT and excluded from G3 statistics.
- `E04` PASS means the pre-registered fail-safe chain happened (three failed
  restart attempts, `RECOVERY_FAILED`/budget exhausted, latched Fusion, safe
  Control degradation, complete cleanup). It does not claim a healthy run.
- `E05` and `N01` record the host collection gap honestly; the guest NDJSON is
  authoritative and is downloaded over the pinned SCP path after the run.
- `E03` is HOST_ONLY: crafted replays of a real log must be INVALID and are
  never presented as live QNX runs.
- `G3` is not marked PASS by the runner or this document; the parent review
  decides it.
