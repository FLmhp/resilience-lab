# Three-minute demo storyboard (v3 current cut)

This is the storyboard of the current recorded cut:

`artifacts/media/out/v3/resiliencelab-demo-v3.mp4` — **176.967 s (2:57.0)**,
1920x1080, H.264/AAC, burned English captions plus an SRT sidecar and an ASS
caption file. The media is git-ignored and the cut is published at
`https://youtu.be/kdrzzoQC0I4`. The source is public at
<https://github.com/FLmhp/resilience-lab> under Apache-2.0, release `v1.0.1` is
at <https://github.com/FLmhp/resilience-lab/releases/tag/v1.0.1>, and the
project is submitted to Devpost as `1334576-resiliencelab`.

v3 differs from v2 **only** in two cards: the end card adds `release v1.0.1`,
and the conclusion card says `109-case shared contract fixture (73 v1 + 36 P1)`
instead of `73-case`. Narration audio, SRT cues and every clip are unchanged.

The v2 cut (`artifacts/media/out/v2/resiliencelab-demo-v2.mp4`, 176.967 s) is
**superseded and Unlisted** at <https://youtu.be/8C4u0ioQIxo>; it remains the
source of v3's audio, captions and clips.

The v1 cut (`artifacts/media/out/resiliencelab-demo.mp4`, 173.567 s,
<https://youtu.be/5wkb4GwDWhM>) is **superseded, Unlisted and retained**. Its
capabilities cue said kernel tracing and HAM were unsupported and the resource
manager was disabled. Those statements were true for the default matrix but are
now understated: with owner approval, those features ran live on QNX as
optional, operator-granted capabilities. v2 replaced only that claim and its
visuals, plus the stale diagnosis wording that implied no model existed. Every
other v1 live claim and evidence number is retained.

Production details, exact run IDs, hashes, tool versions and the human review
checklist are in [DEMO_PRODUCTION.md](DEMO_PRODUCTION.md).

## Evidence labels used in the cut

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
- **STORED EVIDENCE** — a card rendered from retained receipts of real QNX
  sessions; it is labelled on screen and is never presented as a live run.

There is **no REPLAY segment** and no REPLAY label. No stored run was played
back as a new run. The optional-feature cards are stored evidence, not new runs.

## Storyboard and timing marks

| Time | Segment | On-screen label |
| --- | --- | --- |
| 00:00.0-00:13.0 | Problem: crash, late reply, undefined output; the protected path keeps a defined result | `STORED · CARD` |
| 00:13.0-00:26.0 | Architecture: four native QNX programs, `MsgSend`/`MsgReply` with timeout, generation handoff, host-only orchestration | `STORED · CARD` |
| 00:26.0-00:42.5 | Live C02 protected crash started from the dashboard: `fusion-crash`, protected; completed report, run `10607e8b-ba3d-4a9d-b39e-aaafba834413`, recovery 190.405 ms, verdict `PASS`, valid output 1 | `LIVE · QNX` |
| 00:42.5-00:53.6 | Live C01 unprotected contrast: same fault, no restart; valid output 0.2 and the protected-only assertion `FAIL` marked advisory; run `6b7dd51d-aba4-4375-b598-e10e19ec1c3d` | `LIVE · QNX` |
| 00:53.6-01:03.6 | Recovery and diagnostic timeline of the same C02 run: fault applied, fusion exited, generation 2, fallback, recovery stable | `LIVE · QNX` |
| 01:03.6-01:13.9 | Live CPU-load preset started from the dashboard: run `361264da-8f80-4c02-82a4-35047c003fd1`, `PASS`, 0 deadline misses, p95 1,497 µs, jitter p99 1,739 µs, recovery 29.968 ms | `LIVE · QNX` |
| 01:13.9-01:24.2 | Live sensor-fault preset: run `1447194b-4f6b-4140-8223-5d69be24e990`, `PASS`, degraded rate 0.159, recovery 30.504 ms | `LIVE · QNX` |
| 01:24.2-01:46.8 | QEMU TCG target: real `qemu-bringup`, real C02 `PASS` (run `2131f930-3d38-4d5d-9ecb-728e7401dae5`, recovery 230.411 ms), receipt with event hash, then `qemu-stop`. Caption and end card state 10 of 10 protected C02 runs on the fixed build and name the earlier heartbeat teardown race | `QEMU · TCG` |
| 01:46.8-02:03.8 | Final matrix 20261206T153820Z-20b12e7f: 3 rounds, 24/24 PASS, 22 live QNX runs; C02 median 190.375 ms [189.513, 190.556]; C01 valid output 0.201; D01 miss rate 0.101 | `STORED · MATRIX` |
| 02:03.8-02:28.4 | Optional features, live on QNX: kernel trace 1.39 million events / none dropped; native resource manager 9/9 checks and node removed on SIGTERM and SIGKILL; HAM 604 µs to restart its own probe, not a benchmark; opt-in DeepSeek diagnosis 58 citations verified, 0 unknown, advisory. Each needed an operator-granted ability and is outside the default matrix. Cards are rendered from receipts, not new footage | `STORED EVIDENCE` |
| 02:28.4-02:35.3 | Observability overhead: 40 runs, five configurations, every 95% bootstrap interval includes zero; no overhead claimed | `HOST-ONLY` |
| 02:35.3-02:41.8 | Dependency graph and diagnosis for the live C02 run, citing real event IDs; rules cite their evidence | `LIVE · ANALYSIS` |
| 02:41.8-02:57.0 | Reproducibility, limits, public-source/Apache-2.0 statement, final matrix/build/tested-tree IDs, QEMU 10-of-10 result and end card | `STORED · CARD` |

## Optional feature evidence shown (v3)

These are stored receipts from real, bounded QNX sessions. They are not new runs
in this video and are labelled `STORED EVIDENCE` on screen.

| Feature | Number shown | Receipt |
| --- | --- | --- |
| Kernel tracing (P1-03) | 1,389,790 parsed events; 0 dropped; 75.000 s capture during protected C02 run `473f2a27-a638-4aca-b265-b76b5a2fb449` | `artifacts/baseline/p0-g3/20261206T172625Z-e86f15ec/p1-03-trace-live.json` |
| Native resource manager (P2-02) | 9 / 9 client checks; `/dev/resiliencelab/sensor0`; node removed on SIGTERM and SIGKILL | `artifacts/baseline/p0-g3/20261206T172625Z-e86f15ec/p2-02-resmgr-live.json` |
| HAM (P1-04) | 604 µs from HAM-log probe death to restart; `rl-ham` measured 739 µs; supervisor-owned C02 exit-to-restart 103,738 µs including the 100 ms backoff. Different measurements; not a benchmark | `artifacts/baseline/p0-g3/20261206T181053Z-8238f0b9/p1-04-ham-live.json` |
| Opt-in DeepSeek diagnosis (P2-01b) | 58 citations verified across 3 real runs; 0 unknown; `deepseek-flash`; advisory, off by default | `artifacts/baseline/p0-g3/LLM_DIAGNOSTICS_RECEIPT.md`, `artifacts/baseline/p0-g3/llm-diagnostics/citation-check.json` |

The operator-granted sentence is repeated in the narration: each feature needs
an operator-granted ability and none is in the default matrix. The resource
manager and HAM are not default backends; the Supervisor remains the default
recovery backend. The LLM is opt-in and advisory; the rule-based result remains
the default.

## Live evidence shown (unchanged from v1)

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

- All live dashboard footage is the v1 footage at native 1920x1080, captured
  from a 1440x810 CSS viewport at device scale 1.3333. No clip is upscaled and
  no live clip was re-recorded for v2 or v3.
- The v3 narration is v2's, unchanged: local Kokoro **`af_sky`** voice at rate
  **1.00** rather than 0.94, with 0.32 s lead-in, 0.18 s between sentences and
  0.30 s scene tail. It keeps the soft voice while fitting the corrected
  optional-feature sentence inside 3:00.
- Slow/fast views are unchanged: C01 report 1.55×, CPU/sensor reports 1.35×,
  QEMU PASS line 0.5×, benchmarks 1.6×, diagnosis 1.45×. The old capability
  clip is not used.
- The four optional-feature cards are static `STORED EVIDENCE` cards built from
  the receipts, not dashboard footage and not a new run. The card footer and
  the burned caption track are separated so captions do not cover receipt
  paths.
- The timeline clip is a static hold; every rendered descendant stays inside
  `.timeline` (1,303 checked, 0 violations at ±0.5 px).
- Captions are burned ASS plus an SRT sidecar with the same 38 cues. The
  longest caption line is 64 characters; no line overflows the 1920 px frame.

## Not claimed

- No hardware real-time guarantee: the VMware guest is 2 vCPU / 2,048 MiB.
- QEMU is software emulation (TCG), 3 vCPU / 1 GiB; its timing is not hardware
  or VMware timing. The 10-of-10 series is a reliability result on one build,
  not a guarantee for other hosts.
- The C01 report shows a host `PASS` with a protected-only assertion `FAIL`
  marked advisory; it is not presented as protected acceptance.
- The optional features are not default capabilities. Kernel tracing, the
  resource manager and HAM each required an operator-granted ability; HAM used a
  root/operator launch and its own fixed probe, not Control/Fusion. No
  HAM-versus-supervisor speed claim is made.
- The opt-in DeepSeek diagnosis is advisory and off by default; the rule-based
  result remains authoritative. It had no tools, target access, run control or
  fault-injection ability. No API key or `.env.local` content is shown.
- The benchmark view is the stored P1-07 receipt from an earlier build, shown
  as stored evidence, not a new run.
- The v3 cut is public at `https://youtu.be/kdrzzoQC0I4`; release `v1.0.1` is published at
  <https://github.com/FLmhp/resilience-lab/releases/tag/v1.0.1>, and the
  project is submitted to Devpost as `1334576-resiliencelab`. Any further edit
  or re-upload is a human action.

## v2 history (superseded)

The v2 cut (<https://youtu.be/8C4u0ioQIxo>, 176.967 s) is Unlisted and
superseded by v3. It replaced the v1 capabilities cue with the optional-feature
scene above and the "No model, no network." diagnosis cue with "The rules cite
their evidence." Its files remain under `artifacts/media/out/v2/` and its
audio, SRT cues and clips are the ones v3 uses unchanged. The only v3 changes
are the end card (`release v1.0.1`) and the conclusion card (109-case fixture);
the v2 disk hashes are retained in the v2 production record.

## v1 history (superseded)

The v1 storyboard was the same live story with a capabilities segment at
02:12.0-02:20.2 labelled `HOST-ONLY`, saying "Kernel tracing and HAM are
unsupported. The resource manager is disabled. The dashboard says so." It was
accurate for the default matrix at the time but is obsolete as a statement of
what the project can do with an operator-granted ability. v1 also ended the
diagnosis cue with "No model, no network." v2 replaces both with the optional
features scene above and "The rules cite their evidence." v1 files remain under
`artifacts/media/out/` and are not used by this cut. The full v1 production
record is retained in the "v1 record (superseded)" section of
[DEMO_PRODUCTION.md](DEMO_PRODUCTION.md#v1-record-superseded).
