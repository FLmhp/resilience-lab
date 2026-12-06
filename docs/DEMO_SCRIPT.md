# Three-minute demo storyboard (final cut)

This is the storyboard of the local recorded cut:
`artifacts/media/out/resiliencelab-demo.mp4` (166.600 s, 2:46.6, 1920x1080,
H.264/AAC, burned English captions plus an SRT sidecar). The media is
git-ignored and has not been uploaded. Production details, exact run IDs,
hashes, tool versions and the human review checklist are in
[DEMO_PRODUCTION.md](DEMO_PRODUCTION.md).

Evidence labels used in the cut:

- **LIVE · QNX** — footage of the real dashboard/Host API, or a real terminal
  action, against the project-owned VMware QNX 8.0 guest.
- **LIVE · ANALYSIS** — a dashboard analysis computed by the Host API from the
  events of a live run; the rules are deterministic and local.
- **QEMU · TCG** — real terminal footage of the project QEMU target running
  under software emulation (TCG), 3 vCPU / 1 GiB.
- **HOST-ONLY** — a dashboard view of host-side capability or benchmark data;
  not a new QNX run.
- **STORED · MATRIX** — a chart generated from the frozen final matrix; the
  numbers are real runs, but this is not a new run.
- **STORED · CARD** — a generated explanatory card with repository/build
  material; not live footage.

There is **no REPLAY segment** and no REPLAY label. No stored run was played
back as a new run.

## Storyboard and timing marks

| Time | Segment | On-screen label |
| --- | --- | --- |
| 00:00-00:14 | Problem: crash, late reply, undefined output; the protected path keeps a defined result | `STORED · CARD` |
| 00:14-00:28 | Architecture: four native QNX programs, `MsgSend`/`MsgReply` with timeout, generation handoff, host-only orchestration | `STORED · CARD` |
| 00:28-00:46 | Live C02 protected crash started from the dashboard: `fusion-crash`, protected; completed report, run `8c832b1d-c4a6-43e9-8de5-17099774a031`, recovery 190.179 ms, verdict `PASS`, valid output 1 | `LIVE · QNX` |
| 00:46-00:58 | Live C01 unprotected contrast: same fault, no restart; valid output 0.201 and the protected-only assertion `FAIL` marked advisory; run `5952d333-280e-4398-9e16-8cc001e1f3a0` | `LIVE · QNX` |
| 00:58-01:09 | Recovery and diagnostic timeline of the same C02 run: fault applied, fusion exited, generation 2, fallback, recovery stable | `LIVE · QNX` |
| 01:09-01:20 | Live CPU-load preset started from the dashboard: run `e1e9707d-88a7-460d-94fe-142ea60ea440`, `PASS`, 0 deadline misses, p95 1,035 µs, jitter p99 1,320 µs, recovery 30.088 ms | `LIVE · QNX` |
| 01:20-01:30 | Live sensor-fault preset: run `a7b7d861-9347-4f20-9089-172ab5b9b9df`, `PASS`, degraded rate 0.158, recovery 29.884 ms | `LIVE · QNX` |
| 01:30-01:49 | QEMU TCG target: real `qemu-bringup`, real C02 `PASS` (run `ddda8a88-5332-4516-844f-2b3d9fcd3ef7`, recovery 229.651 ms), receipt with event hash, then `qemu-stop`. Caption and final card state the earlier session result: 1 PASS of 3 attempts | `QEMU · TCG` |
| 01:49-02:07 | Final matrix 20261206T134658Z-6b7c7edc: 3 rounds, 24/24 PASS, 22 live QNX runs; C02 median 189.956 ms [189.36, 190.306]; C01 valid output 0.201; D01 miss rate 0.101 | `STORED · MATRIX` |
| 02:07-02:14 | Capability status: kernel tracing and HAM unsupported; CPU-load and sensor-fault experiments enabled; resource manager disabled/blocked | `HOST-ONLY` |
| 02:14-02:22 | Observability overhead: 40 runs, five configurations, every 95% bootstrap interval includes zero; no overhead claimed | `HOST-ONLY` |
| 02:22-02:30 | Dependency graph and rule-based diagnosis for the live C02 run, citing real event IDs | `LIVE · ANALYSIS` |
| 02:30-02:46 | Reproducibility, limits, final matrix/build/tested-tree IDs, QEMU attempt result and licence-pending end card | `STORED · CARD` |

## Live evidence shown

| Item | Value |
| --- | --- |
| C02 protected run | `8c832b1d-c4a6-43e9-8de5-17099774a031` · `COMPLETED`/`PASS`/`LIVE` · recovery **190.179 ms** · 2,643 events · valid output 1 |
| C01 unprotected run | `5952d333-280e-4398-9e16-8cc001e1f3a0` · `COMPLETED`, host verdict `PASS`; protected-only valid-output assertion `FAIL` and marked `ADVISORY` · valid output 0.201 · 2,489 events |
| CPU-load preset | `e1e9707d-88a7-460d-94fe-142ea60ea440` · `COMPLETED`/`PASS` · 2,649 events · recovery 30.088 ms · p95 1,035 µs · jitter p99 1,320 µs |
| Sensor-fault preset | `a7b7d861-9347-4f20-9089-172ab5b9b9df` · `COMPLETED`/`PASS` · 2,645 events · degraded rate 0.158 · recovery 29.884 ms |
| QEMU C02 (filmed) | `ddda8a88-5332-4516-844f-2b3d9fcd3ef7` · `PASS` · recovery **229.651 ms** · 2,632 events · events sha256 `924a88628dc144b9f37b4009b84d01cd853b9264a1d2e286cce489974ccbb149` · attempt 1 of 1 |
| QEMU earlier session | run `73d28e6f-e735-4928-b1fb-3af4bb5c608b` passed on attempt 3 of 3 (recovery 190.624 ms); attempts 1 and 2 ended with `C02 supervisor exited with status 2` (run-incomplete under TCG timing). The final card and narration say **1 PASS of 3 attempts** |
| Final matrix | `20261206T134658Z-6b7c7edc` · manifest SHA-256 `3622e5a066416ef220ab885689eb4bf84828732ff77d2b543b07d288be5739f2` · build `20261206T134007Z-6ce91bd9` · tested tree `2e5876b683fd00e4a885fa168c83ace6d6c7327c` |

The final build manifest records `source_revision` `7457a45c91da5b7833070e17037cfa8904ba03cb` (the parent) because the FIX-010 change was uncommitted at build time. The lead verified that all 29 hashed sources in the manifest equal the files in commit `2e5876b6` (LF/CRLF aside); the video and this storyboard name that tested tree, not a different source.

## Final matrix numbers used by the chart

Read from
`artifacts/matrix/20261206T134658Z-6b7c7edc/matrix.json`:

- 3 rounds, 24 entries, 24 `PASS`, 22 live QNX runs.
- C02 recovery median 189.956 ms `[189.36, 190.306]`.
- C01 valid output 0.201 `[0.201, 0.201]`.
- D01 deadline miss rate 0.101; D01 valid output 0.915.
- B01/B02/C02/D02 valid output 1.

## Timing and cuts actually used

- All dashboard footage is the real UI at native 1920x1080, captured from a
  1440x810 CSS viewport at device scale 1.3333 and recorded as exactly
  1920x1080 physical pixels. No clip is upscaled.
- The C02 start clip is trimmed at 4.55 s, before the run page's start-time
  `INCOMPLETE EVIDENCE` snapshot; the completed report follows. The C01 start
  clip ends on `Starting...`.
- Slow/fast views are stated in `DEMO_PRODUCTION.md`: C01 report 1.55×,
  CPU/sensor reports 1.35×, QEMU PASS line 0.5×, capabilities 1.2×, benchmarks
  1.6×, diagnosis 1.45×. Captions carry narration only.
- The QEMU PASS line is held at 0.5× so the run ID, verdict and recovery value
  stay readable; the receipt is held at 1×.
- The timeline clip is a static hold; every rendered descendant stays inside
  `.timeline` (1,303 checked, 0 violations at ±0.5 px).

## Not claimed

- No hardware real-time guarantee: the VMware guest is 2 vCPU / 2,048 MiB.
- QEMU is software emulation (TCG), 3 vCPU / 1 GiB; its timing is not hardware
  or VMware timing. The earlier QEMU session passed 1 of 3 attempts, and that
  is stated on screen.
- The C01 report shows a host `PASS` with a protected-only assertion `FAIL`
  marked advisory; it is not presented as protected acceptance.
- Kernel tracing, HAM and the native resource manager are described as
  blocked/unsupported.
- Nothing was published or uploaded. The repository licence is pending.

## Human review before upload

Follow the checklist in
[DEMO_PRODUCTION.md](DEMO_PRODUCTION.md#human-review-checklist-before-any-upload).
At minimum: watch with sound, verify every number against `SUMMARY.md` and the
acceptance reports, inspect the dashboard/terminal frames for private data, and
complete the licence/publication approval. Uploading is a human action.
