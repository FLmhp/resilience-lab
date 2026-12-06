# Three-minute demo storyboard

This is the storyboard of the **local recorded cut**:
`artifacts/media/out/resiliencelab-demo.mp4` (170.900 s, 1920x1080, H.264/AAC,
burned English captions plus an SRT sidecar). The media is git-ignored and has
not been uploaded. Production commands, exact run IDs, hashes, tool versions
and the human review checklist are in
[DEMO_PRODUCTION.md](DEMO_PRODUCTION.md).

Label rules used in the cut:

- **LIVE QNX** means footage of the real dashboard/Host API or a real terminal
  command against the project-owned VMware QNX 8.0 guest.
- **HOST-ONLY VIEW** means a dashboard view of host-side data (benchmark
  receipt or capability status), not a new QNX run.
- **FINAL MATRIX · STORED REAL RUNS** means a chart generated from the frozen
  final matrix; the numbers are real runs, but this is not a new run.
- **RULE-BASED** means the deterministic host diagnosis; no model or network.
- There is **no REPLAY segment** in this cut, so no REPLAY label appears.

## Storyboard and timing marks

| Time | Segment | On-screen label |
| --- | --- | --- |
| 00:00-00:14 | Problem: the naive loop blocks or publishes stale data; the protected path keeps a defined output | none |
| 00:14-00:27 | Architecture and QNX technologies: four native programs, `MsgSend`/`MsgReply` with `TimerTimeout`, `posix_spawn`/`waitpid`, generation handoff, bounded telemetry, pinned SSH | `ARCHITECTURE` |
| 00:27-00:35 | Real guest probe: `.\scripts\rl.ps1 target-smoke`, session `20261206T113708Z-4d78d08b`, exit 0, P00-P07 PASS | `LIVE QNX` |
| 00:35-01:02 | Live C02 protected crash started from the dashboard: `fusion-crash`, protected, real `process_crash` at +4 s; report shows `PASS`, recovery 190.203 ms, valid output 1 | `LIVE QNX` |
| 01:02-01:17 | Live C01 unprotected contrast: same fault, no restart; report shows valid output 0.201 and the protected-only assertion `FAIL` marked advisory | `LIVE QNX` |
| 01:17-01:33 | Recovery and diagnostic timeline: fault applied, fusion exited, generation 2, fallback, recovery stable, cycle response times | `LIVE QNX` |
| 01:33-01:56 | Final matrix: 3 rounds, 24/24 PASS, 22 live QNX runs; C02 recovery 190.063 ms `[189.698, 190.220]`, C01 valid output 0.201, D01 miss rate 0.101 | `FINAL MATRIX · STORED REAL RUNS` |
| 01:56-02:09 | P1/P2: CPU-load and sensor-fault accepted live results (earlier build), current capability statuses, blocked kernel tracing/HAM/resource manager | `HOST-ONLY VIEW` |
| 02:09-02:20 | Observability overhead: 40 runs, five configurations, every 95% bootstrap interval includes zero, no distinguishable overhead claimed | `HOST-ONLY VIEW` |
| 02:20-02:34 | Dependency graph built from real events and the rule-based diagnosis with cited event IDs | `LIVE RUN ANALYSIS · RULE-BASED` |
| 02:34-02:51 | Reproducibility, limits, final matrix/build/source IDs and licence-pending end card | `REPRODUCIBLE` |

## Live evidence shown

| Item | Value |
| --- | --- |
| C02 protected run | `fa131a2c-d44f-488d-95b0-e7b8c8f6be93` · `COMPLETED`/`PASS`/`LIVE` · recovery 190.203 ms · 2,644 events |
| C01 unprotected run | `49433c13-ffd3-4664-bc08-c8a5fa3d3c99` · host verdict `PASS` with advisory `FAIL` on valid output · valid output 0.201 |
| Terminal smoke | `20261206T113708Z-4d78d08b` · exit 0 · P00-P07 PASS |
| Final matrix | `20261206T160300Z-a3b00233` · build `20261206T095529Z-f60ac6a6` · source `050f6e3fb257d434736b09ed5fdef642c40db9b6` |
| P1 accepted live build | `20261206T074434Z-bbd23631` (CPU load/sensor fault card; earlier accepted build, labelled) |
| P1-07 overhead receipt | session `20261206T090724Z-b89da89a` · build `20261206T084503Z-ef972fb7` |

## Timing and cuts actually used

- The live dashboard clips are real-time except the stated slow views:
  C02 report 0.54x, timeline 0.66x, benchmark 0.77x, diagnosis 0.69x. Each
  scene's speed or cut is printed as part of its first caption.
- Cuts: after starting C02 the video cuts to verified evidence; after starting
  C01 it cuts to the completed advisory report. The captions say so.
- The terminal clip is a real `target-smoke` run; the window shows only the
  project-relative command, session ID and PASS lines.

## Not claimed

- No hardware real-time guarantee: the guest is VMware, 2 vCPU / 2048 MiB.
- No fresh CPU-load or sensor-fault pass on the final-matrix build: both
  optional presets ended `ERROR`/`INVALID` with `GATEWAY_ERROR` before any
  event. The P1 card quotes the earlier accepted live build and is labelled.
- Kernel tracing, HAM and the native resource manager remain blocked on this
  unprivileged guest and are shown that way.
- Nothing was published. The repository licence is pending.

## Human review before upload

Follow the checklist in
[DEMO_PRODUCTION.md](DEMO_PRODUCTION.md#human-review-checklist-before-any-upload).
At minimum: watch with sound, verify every number against `SUMMARY.md` and the
acceptance reports, inspect the terminal/dashboard frames for private data, and
complete the licence/publication approval. Uploading is a human action.
