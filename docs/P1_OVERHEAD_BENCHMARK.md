# P1-07 — Observability overhead benchmark

Scope: one project-owned VMware QNX 8.0.0 x86_64 guest (two vCPUs, 2047 MB
guest RAM), one deployed build, one host runner. The benchmark answers a narrow
question: while the same frozen 12 s baseline workload runs, does enabling each
observability path measurably change the Control loop's latency, jitter,
deadline-miss rate or completed-cycle count?

This is VM timing evidence. It is not a hard real-time guarantee, a
certification, or a production capacity claim.

## Configurations

All configurations use `experiments/baseline.yaml` (protected hash
`355121f63820a1b91006bc05b02daceb24498fb7208c3ac015d46cbb0620099b`):
12,000 ms duration, 2,000 ms warmup, 10,000 µs period, 10,000 µs deadline,
seed 42, no fault, protected mode. The measured window is the last 1,000
Control cycles (nearest-rank p50/p95/p99 over per-cycle finish − release).

| ID | Path | Observability state |
| --- | --- | --- |
| `local-telemetry-off` | `rl-supervisor --preset baseline` directly over SSH | Application telemetry inactive. This is the compiled T02 baseline path (`mode 0`), where telemetry and supervisor notices stay unused. |
| `local-telemetry-on` | `RL_EXPERIMENT_MODE=1 rl-supervisor --preset baseline-events --mode protected` directly over SSH | v1 telemetry collector and workload telemetry active; NDJSON written to guest disk; no stream consumer. |
| `gateway-stream` | `rl-gateway` over a pinned SSH local forward, one connected `GatewayEventStream` consumer polling `GET_EVENTS` to terminal | Telemetry active plus live gateway streaming. |
| `dashboard-0sse` | Host FastAPI/uvicorn API in front of the gateway, `/api/v1/runs` with no SSE subscriber | Dashboard path with zero subscribers. |
| `dashboard-3sse` | Same Host API, three real concurrent `GET /api/v1/runs/{id}/stream` SSE clients for the whole run | Dashboard path with three subscribers. |

The telemetry-off treatment is the only compiled-in telemetry-inactive path in
this build. It also leaves the protected-mode heartbeat/notice plumbing
inactive, so the telemetry comparison measures the shipped
observability-enabled path as a whole, not collector cost alone. That confound
is explicit in the receipt and in the conclusions.

Gateway and API runs map the same baseline bytes to the compiled
`baseline-events` preset. Direct telemetry-on, gateway and API runs therefore
share the same experiment/config hash; only transport and subscription differ.

## Protocol

- 8 rounds, one run of every configuration per round (40 measured runs).
- Even rounds run the configurations forward; odd rounds run them in reverse,
  interleaving configurations to reduce drift.
- A single Host API/uvicorn server was running during every configuration, so
  none of the comparisons has an "API process present vs absent" confound.
- Runs are serial; only one guest workload exists at a time. The runner checks
  the guest is idle before and after.
- Host API dashboard runs use the real `RunManager`/`LiveBackend`, real gateway,
  real supervisor and three real SSE connections. No replay or fixture data is
  used.
- Per-run evidence: independent `verify_run` on downloaded guest NDJSON for
  every event-producing run; the T02 stdout marker plus per-cycle rows for the
  telemetry-off runs. For direct and gateway event runs, the metrics derived
  from the supervisor's per-cycle stdout rows are compared field-by-field with
  the verifier metrics from the same run; a mismatch fails the case.
- Kernel tracing is **NOT_RUN**: it was not available for this benchmark.

## Environment

Recorded in the receipt: actual guest `uname -a`, build ID, source revision,
deployment receipt hash, host platform, host CPU count, free space before and
after, and the guest run-directory delta. The guest context is the documented
two-vCPU / 2047 MB VMware QNX 8.0.0 x86_64 VM.

## Evidence identity

Receipt: `artifacts/baseline/p0-g3/p1-07-overhead.json`. Session
`20261206T090724Z-b89da89a`; build `20261206T084503Z-ef972fb7`; source
revision `ab65400a226da8b14281b94eb234ecb18027f10f`. The integration command
`scripts/rl.py integration --case p1-07-overhead` exited `0` after 40 runs.
All twelve receipt checks passed: 40 planned runs recorded, 8 samples per
configuration, all runs PASS, all 32 event verifications PASS, all
stdout-vs-event cross-checks identical, all event config hashes equal
`355121f63820a1b91006bc05b02daceb24498fb7208c3ac015d46cbb0620099b`,
all API runs COMPLETED/PASS with no reasons, the guest run-directory delta was
exactly the 56 expected event artifacts, no guest evidence was removed, the
guest was idle after, and free space remained OK.

Actual guest identity: `QNX resiliencelab 8.0.0 2026/10/30-09:10:05EDT x86pc
x86_64`. Guest free space was 8,027,668 KiB before and 7,972,180 KiB after
(the 40 runs used about 54 MiB). The guest run directory went from 7 to 63
entries: every telemetry-on, gateway and API run created its run directory;
gateway and API runs also created one supervisor log each. The 8 telemetry-off
runs created no run directory at all; each still produced complete stdout
evidence, which is the expected T02 baseline behaviour. Event-producing runs
wrote 2,634–2,635 events; in every `dashboard-3sse` run all three SSE clients
received the complete run stream (2,634 or 2,635 events) and the terminal
`end` frame.

## Results

Each cell is `median / p95 / min–max` across the 8 measured runs. Per-run
values are nearest-rank percentiles over 1,000 Control cycles. At n = 8 the
across-run nearest-rank p95 equals the observed maximum, so the p95 value and
the upper end of the min–max range are intentionally the same for the raw
metrics.

| Metric | `local-telemetry-off` | `local-telemetry-on` | `gateway-stream` | `dashboard-0sse` | `dashboard-3sse` |
| --- | ---: | ---: | ---: | ---: | ---: |
| Latency p50 (µs) | 960 / 1433 / 510–1433 | 1205 / 1364 / 680–1364 | 1016 / 1445 / 442–1445 | 967 / 1388 / 660–1388 | 673.5 / 1291 / 397–1291 |
| Latency p95 (µs) | 1300 / 1724 / 868–1724 | 1639 / 1793 / 1110–1793 | 1476.5 / 1856 / 782–1856 | 1444 / 1846 / 1102–1846 | 1069.5 / 1758 / 718–1758 |
| Latency p99 (µs) | 1444.5 / 1971 / 1057–1971 | 1873 / 2049 / 1293–2049 | 1714.5 / 2083 / 1014–2083 | 1664.5 / 2078 / 1265–2078 | 1304.5 / 2015 / 1046–2015 |
| Latency max (µs) | 1633.5 / 2502 / 1330–2502 | 2269 / 2671 / 1491–2671 | 2023 / 2459 / 1561–2459 | 2164 / 3170 / 1694–3170 | 1682 / 2352 / 1384–2352 |
| Jitter p50 (µs) | 937.5 / 1404 / 489–1404 | 1189.5 / 1344 / 661–1344 | 998 / 1426 / 424–1426 | 951 / 1366 / 644–1366 | 654 / 1272 / 385–1272 |
| Jitter p95 (µs) | 1275.5 / 1674 / 846–1674 | 1625 / 1773 / 1090–1773 | 1454.5 / 1845 / 759–1845 | 1425 / 1837 / 1084–1837 | 1053 / 1746 / 704–1746 |
| Jitter p99 (µs) | 1417 / 1957 / 1040–1957 | 1853 / 2001 / 1273–2001 | 1669.5 / 2062 / 984–2062 | 1650.5 / 2058 / 1249–2058 | 1284.5 / 1996 / 1038–1996 |
| Deadline miss rate | 0.00% / 0.00% / 0.00%–0.00% | 0.00% / 0.00% / 0.00%–0.00% | 0.00% / 0.00% / 0.00%–0.00% | 0.00% / 0.00% / 0.00%–0.00% | 0.00% / 0.00% / 0.00%–0.00% |
| Valid output rate | 100.00% / 100.00% / 100.00%–100.00% | 100.00% / 100.00% / 100.00%–100.00% | 100.00% / 100.00% / 100.00%–100.00% | 100.00% / 100.00% / 100.00%–100.00% | 100.00% / 100.00% / 100.00%–100.00% |
| Completed Control cycles | 1000 / 1000 / 1000–1000 | 1000 / 1000 / 1000–1000 | 1000 / 1000 / 1000–1000 | 1000 / 1000 / 1000–1000 | 1000 / 1000 / 1000–1000 |
| Expected window cycles | 1000 / 1000 / 1000–1000 | 1000 / 1000 / 1000–1000 | 1000 / 1000 / 1000–1000 | 1000 / 1000 / 1000–1000 | 1000 / 1000 / 1000–1000 |
| Required telemetry dropped | — | 0 / 0 / 0–0 | 0 / 0 / 0–0 | 0 / 0 / 0–0 | 0 / 0 / 0–0 |

Wall time per run differs by path because it includes setup and evidence
collection, not only the 12 s workload: direct runs ~14.3 s, gateway ~14.3 s,
API runs ~21.8 s. It is not used to compare workload cost.

### Bootstrap comparison

Delta is treatment median minus baseline median. The 95% interval is a
2,000-iteration bootstrap over run-level medians; a difference is reported
only when the interval excludes zero. Positive latency deltas mean the
treatment was slower.

| Toggle | Metric | baseline median | treatment median | delta | 95% CI | distinguishable |
| --- | --- | ---: | ---: | ---: | --- | --- |
| telemetry | latency p50 (µs) | 960 | 1205 | +245.0 | [−116.0, +676.5] | no |
| telemetry | latency p95 (µs) | 1300 | 1639 | +339.0 | [−29.5, +765.0] | no |
| telemetry | latency p99 (µs) | 1444.5 | 1873 | +428.5 | [−10.0, +774.5] | no |
| telemetry | jitter p99 (µs) | 1417 | 1853 | +436.0 | [−6.0, +782.0] | no |
| telemetry | deadline miss rate | 0.00% | 0.00% | 0.00% | [0, 0] | no |
| telemetry | completed cycles | 1000 | 1000 | 0 | [0, 0] | no |
| gateway streaming | latency p50 (µs) | 1205 | 1016 | −189.0 | [−376.0, +73.0] | no |
| gateway streaming | latency p95 (µs) | 1639 | 1476.5 | −162.5 | [−380.0, +76.0] | no |
| gateway streaming | latency p99 (µs) | 1873 | 1714.5 | −158.5 | [−419.0, +62.5] | no |
| gateway streaming | jitter p99 (µs) | 1853 | 1669.5 | −183.5 | [−437.0, +28.5] | no |
| gateway streaming | deadline miss rate | 0.00% | 0.00% | 0.00% | [0, 0] | no |
| gateway streaming | completed cycles | 1000 | 1000 | 0 | [0, 0] | no |
| dashboard 0 → 3 SSE | latency p50 (µs) | 967 | 673.5 | −293.5 | [−732.0, +25.5] | no |
| dashboard 0 → 3 SSE | latency p95 (µs) | 1444 | 1069.5 | −374.5 | [−717.0, +77.0] | no |
| dashboard 0 → 3 SSE | latency p99 (µs) | 1664.5 | 1304.5 | −360.0 | [−696.5, +94.0] | no |
| dashboard 0 → 3 SSE | jitter p99 (µs) | 1650.5 | 1284.5 | −366.0 | [−696.5, +86.0] | no |
| dashboard 0 → 3 SSE | deadline miss rate | 0.00% | 0.00% | 0.00% | [0, 0] | no |
| dashboard 0 → 3 SSE | completed cycles | 1000 | 1000 | 0 | [0, 0] | no |

## Conclusions

- **No observability path produced a distinguishable Control-loop change at
  this sample size.** Every latency, jitter, deadline-miss and cycle-count
  comparison has a 95% bootstrap interval that includes zero. The point
  estimates are not evidence of a regression or of an improvement.
- The telemetry comparison's point estimate is higher on the observability
  side (+245 µs p50, +429 µs p99), but its interval includes zero
  ([−116, +677] µs p50). The run-level ranges overlap almost completely
  (off 510–1433 µs, on 680–1364 µs). This is reported as **not
  distinguishable**, not as telemetry overhead and not as an improvement.
- Gateway streaming's point estimate is lower (−189 µs p50), but its interval
  also includes zero. Three SSE subscribers show a lower point estimate
  (−294 µs p50), again with an interval that includes zero. Neither is a
  supportable claim.
- Correctness was unchanged: every one of the 40 runs completed 1,000/1,000
  window cycles with a 0% deadline-miss rate and 100% valid output. All 32
  event runs had zero required telemetry drops and independently verified
  PASS evidence.
- The experiment cannot resolve effects smaller than roughly the interval
  width (about 0.7–0.8 ms for p50 at n = 8). A claim of a smaller overhead
  requires more runs on a quieter, controlled host, and still would not be a
  hard real-time guarantee.
- A secondary, not pre-registered within-round paired bootstrap (resampling
  the 8 rounds) gives the same verdict: telemetry p50 median +102 µs (95% CI
  −246..+709), gateway −152 µs (−376..+187), three SSE −456 µs (−626..+80).
  None of the paired intervals excludes zero.

## Limits

- VMware guest timing is not a hard real-time guarantee. Differences whose 95%
  bootstrap confidence interval includes zero are reported as not
  distinguishable, never as an improvement.
- The telemetry-off path is the T02 baseline preset; it also disables the
  protected-mode heartbeat/notice plumbing. The measured difference bounds the
  combined observability-enabled path.
- Eight runs per configuration cannot resolve very small effects reliably; the
  across-run p95 is the observed maximum at this sample size.
- SSE subscribers and the gateway run on the same host as the measurement
  runner. The metrics are guest Control-loop metrics; host CPU/RSS was not
  instrumented.
- Only one guest boot and one build were measured. No kernel trace, scheduler
  trace or cross-clock correlation is claimed.
