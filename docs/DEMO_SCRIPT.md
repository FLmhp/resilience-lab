# Three-minute demo storyboard (final cut)

This is the storyboard of the local recorded cut:
`artifacts/media/out/resiliencelab-demo.mp4` (173.567 s, 2:53.6, 1920x1080,
H.264/AAC, burned English captions plus an SRT sidecar). The media is
git-ignored and has not been uploaded. The source is public at
<https://github.com/FLmhp/resilience-lab> under Apache-2.0; no YouTube upload,
Devpost submission or release exists yet. Production details, exact run IDs,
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
| 00:00.0-00:13.9 | Problem: crash, late reply, undefined output; the protected path keeps a defined result | `STORED · CARD` |
| 00:13.9-00:28.2 | Architecture: four native QNX programs, `MsgSend`/`MsgReply` with timeout, generation handoff, host-only orchestration | `STORED · CARD` |
| 00:28.2-00:46.0 | Live C02 protected crash started from the dashboard: `fusion-crash`, protected; completed report, run `10607e8b-ba3d-4a9d-b39e-aaafba834413`, recovery 190.405 ms, verdict `PASS`, valid output 1 | `LIVE · QNX` |
| 00:46.0-00:58.3 | Live C01 unprotected contrast: same fault, no restart; valid output 0.2 and the protected-only assertion `FAIL` marked advisory; run `6b7dd51d-aba4-4375-b598-e10e19ec1c3d` | `LIVE · QNX` |
| 00:58.3-01:08.8 | Recovery and diagnostic timeline of the same C02 run: fault applied, fusion exited, generation 2, fallback, recovery stable | `LIVE · QNX` |
| 01:08.8-01:19.7 | Live CPU-load preset started from the dashboard: run `361264da-8f80-4c02-82a4-35047c003fd1`, `PASS`, 0 deadline misses, p95 1,497 µs, jitter p99 1,739 µs, recovery 29.968 ms | `LIVE · QNX` |
| 01:19.7-01:30.5 | Live sensor-fault preset: run `1447194b-4f6b-4140-8223-5d69be24e990`, `PASS`, degraded rate 0.159, recovery 30.504 ms | `LIVE · QNX` |
| 01:30.5-01:54.2 | QEMU TCG target: real `qemu-bringup`, real C02 `PASS` (run `2131f930-3d38-4d5d-9ecb-728e7401dae5`, recovery 230.411 ms), receipt with event hash, then `qemu-stop`. Caption and end card state 10 of 10 protected C02 runs on the fixed build and name the earlier heartbeat teardown race | `QEMU · TCG` |
| 01:54.2-02:12.0 | Final matrix 20261206T153820Z-20b12e7f: 3 rounds, 24/24 PASS, 22 live QNX runs; C02 median 190.375 ms [189.513, 190.556]; C01 valid output 0.201; D01 miss rate 0.101 | `STORED · MATRIX` |
| 02:12.0-02:20.2 | Capability status: kernel tracing and HAM unsupported; CPU-load and sensor-fault experiments enabled; resource manager disabled | `HOST-ONLY` |
| 02:20.2-02:27.5 | Observability overhead: 40 runs, five configurations, every 95% bootstrap interval includes zero; no overhead claimed | `HOST-ONLY` |
| 02:27.5-02:36.0 | Dependency graph and rule-based diagnosis for the live C02 run, citing real event IDs | `LIVE · ANALYSIS` |
| 02:36.0-02:53.6 | Reproducibility, limits, public-source/Apache-2.0 statement, final matrix/build/tested-tree IDs, QEMU 10-of-10 result and end card | `STORED · CARD` |

## Live evidence shown

| Item | Value |
| --- | --- |
| C02 protected run | `10607e8b-ba3d-4a9d-b39e-aaafba834413` · `COMPLETED`/`PASS`/`LIVE` · recovery **190.405 ms** · 2,644 events · valid output 1 · events sha256 `e335e474586c6dcd72b495b678037abc1e0916bf10a19a1bf6155a62b867a105` |
| C01 unprotected run | `6b7dd51d-aba4-4375-b598-e10e19ec1c3d` · `COMPLETED`, host verdict `PASS`; protected-only valid-output assertion `FAIL` and marked `ADVISORY` · valid output 0.2 · 2,489 events |
| CPU-load preset | `361264da-8f80-4c02-82a4-35047c003fd1` · `COMPLETED`/`PASS` · 2,649 events · recovery 29.968 ms · p95 1,497 µs · jitter p99 1,739 µs |
| Sensor-fault preset | `1447194b-4f6b-4140-8223-5d69be24e990` · `COMPLETED`/`PASS` · 2,645 events · degraded rate 0.159 · recovery 30.504 ms |
| QEMU C02 (filmed) | `2131f930-3d38-4d5d-9ecb-728e7401dae5` · `PASS` · recovery **230.411 ms** · 2,632 events · events sha256 `c1d2caa3f91cda8a8110ad1e314cda6616e4972cba4560d2d2ac2d59a72d7310` · attempt 1 of up to 3 |
| QEMU reliability series | 10 of 10 protected C02 runs `PASS` on build `20261206T153409Z-9498a1a7` (512 MiB `/data` image), recovery min 189.737 / median 229.441 / max 231.535 ms; receipts under `artifacts/qemu/reliability/final-series-20261206T153409Z-9498a1a7-512mib/` |
| Earlier QEMU session | the previous build passed 1 of 3 attempts (`73d28e6f-e735-4928-b1fb-3af4bb5c608b`, 190.624 ms) because of the Fusion heartbeat teardown race; FIX-011 fixed it in the target, and the current cut states 10 of 10 on the fixed build |
| Final matrix | `20261206T153820Z-20b12e7f` · manifest SHA-256 `42e1d6e15e22f782fc7274ba65debf567be465a374b099a553d4b83219ffc377` · build `20261206T153409Z-9498a1a7` · tested tree `f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b` |

The final build was made from the committed tree, so the manifest's
`source_revision` `f41d9cf1` is the tested tree; no parent-revision caveat is
needed.

## Final matrix numbers used by the chart

Read from
`artifacts/matrix/20261206T153820Z-20b12e7f/matrix.json`:

- 3 rounds, 24 entries, 24 `PASS`, 22 live QNX runs.
- C02 recovery median 190.375 ms `[189.513, 190.556]`.
- C01 valid output 0.201 `[0.2, 0.201]`.
- D01 deadline miss rate 0.101; D01 valid output 0.916.
- B01/B02/C02/D02 valid output 1.

## Timing and cuts actually used

- All dashboard footage is the real UI at native 1920x1080, captured from a
  1440x810 CSS viewport at device scale 1.3333 and recorded as exactly
  1920x1080 physical pixels. No clip is upscaled.
- The C02/C01 start clips are trimmed at 4.77 s, before the run page's
  start-time `INCOMPLETE EVIDENCE` snapshot; the completed report follows. The
  C01 start clip ends on the Start control.
- Slow/fast views are stated in `DEMO_PRODUCTION.md`: C01 report 1.55×,
  CPU/sensor reports 1.35×, QEMU PASS line 0.5×, capabilities 1.2×, benchmarks
  1.6×, diagnosis 1.45×. Captions carry narration only.
- The QEMU PASS line is held at 0.5× so the run ID, verdict and recovery value
  stay readable; the receipt is held at 1×.
- The timeline clip is a static hold; every rendered descendant stays inside
  `.timeline` (1,303 checked, 0 violations at ±0.5 px).
- The four report clips were re-recorded once with the corrected scroll offset
  so section headings are not hidden under the sticky header; they show the
  same completed runs.

## Not claimed

- No hardware real-time guarantee: the VMware guest is 2 vCPU / 2,048 MiB.
- QEMU is software emulation (TCG), 3 vCPU / 1 GiB; its timing is not hardware
  or VMware timing. The 10-of-10 series is a reliability result on one build,
  not a guarantee for other hosts.
- The C01 report shows a host `PASS` with a protected-only assertion `FAIL`
  marked advisory; it is not presented as protected acceptance.
- Kernel tracing and HAM are described as unsupported and the resource manager
  as disabled; no synthetic capability is claimed.
- The benchmark view is the stored P1-07 receipt from an earlier build, shown
  as stored evidence, not a new run.
- This video has not been uploaded, and no release, YouTube URL or Devpost
  submission exists yet. Uploading is a human action.

## Human review before upload

Follow the checklist in
[DEMO_PRODUCTION.md](DEMO_PRODUCTION.md#human-review-checklist-before-any-upload).
At minimum: watch with sound, verify every number against `SUMMARY.md` and the
acceptance reports, inspect the dashboard/terminal frames for private data, and
confirm the public-source/Apache-2.0 wording before publishing.
