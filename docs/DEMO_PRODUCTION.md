# Demo video production record

Local, English, 2:53.6 demo of ResilienceLab built from real runs on the
project-owned VMware QNX 8.0 guest plus one real QEMU TCG segment. The source
repository is public at <https://github.com/FLmhp/resilience-lab> under
Apache-2.0; this video itself has not been uploaded and no release, YouTube
upload or Devpost submission exists yet.

## Final outputs

| File | Value |
| --- | --- |
| Video | `artifacts/media/out/resiliencelab-demo.mp4` (git-ignored) |
| Captions (sidecar) | `artifacts/media/out/resiliencelab-demo.srt` (git-ignored) |
| Burned captions | `artifacts/media/out/resiliencelab-demo.ass` (build input, git-ignored) |
| Duration | **173.567 s** (2:53.6), within the 160-175 s target and under the 180 s hard limit |
| Video | H.264 High, level 5.0, 1920x1080, 30 fps, yuv420p, 733 kbit/s; dashboard/terminal sources are native 1920x1080 and are **not** rescaled in compose |
| Audio | AAC-LC, 48 kHz, mono, 143 kbit/s; `loudnorm` to **-16.8 LUFS** integrated, LRA 2.3 LU, true peak -1.4 dBFS |
| Size | 19,209,856 bytes |
| `sha256` MP4 | `1165ab96340a55d5535203c97c9b8ef287c2e586847b3c9a2c9f540e1773f876` |
| `sha256` SRT | `7faba1f0096f04de3efcf1ed63d9931662690c35b26e35209c6a0dc52d9f4a91` |

The previous cut (matrix `20261206T134658Z-6b7c7edc`) is retained under
`artifacts/media/superseded-6b7c7edc/` (its `out/`, `cards/`, `captures_v3/`,
`voice.json` and `manifest.json`). It was not deleted and is not used by this
cut.

`artifacts/media/` is excluded by `.gitignore`. Only `scripts/rl_demo.py`,
`scripts/rl_demo_capture.py`, `scripts/rl_demo_tts.py` and the documentation are
tracked from this work.

## Narration voice

The narration is synthetic, generated locally and offline by Kokoro-82M v1.0
(Apache-2.0 model) through `kokoro-onnx` (MIT). It is not a recording or a clone
of a person. This cut keeps the softer, darker **`af_sky`** at **0.94**, with
0.32 s lead-in, 0.24 s between sentences and 0.40 s scene tail.

Voice choice was made from the five installed Kokoro English voices, not from
an external service. Measured over the stock sample text:

| Voice | Median F0 | Median spectral centroid | Median RMS |
| --- | --- | --- | --- |
| `af_sky` (used) | 152.9 Hz | 1,073 Hz | 0.0917 |
| `af_nicole` | 157.9 Hz | 2,004 Hz | 0.1085 |
| `af_heart` (older cut) | 198.3 Hz | 1,532 Hz | 0.1119 |
| `af_sarah` | 199.2 Hz | 1,869 Hz | 0.1309 |
| `af_bella` | 206.9 Hz | 1,552 Hz | 0.1298 |

`af_sky` has the lowest median pitch, lowest spectral centroid and lowest RMS of
the installed set, which matches the requested softer/warmer delivery. The text
was re-paced for this cut; "NDJSON" is spoken as "event log".

| Component | Detail |
| --- | --- |
| Install location | `%LOCALAPPDATA%\ResilienceLab\tts` (own venv from project CPython 3.12, outside the repository, never committed) |
| Packages | `kokoro-onnx 0.6.1`, `onnxruntime 1.32.0`, `soundfile 0.14.0`, `espeakng-loader 0.2.4`, `phonemizer 3.6.0` |
| Model | official `model-files-v1.0` assets of `thewh1teagle/kokoro-onnx`; no published digests, hashes computed after download |
| `kokoro-v1.0.onnx` | 325,532,387 bytes, `sha256` `7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5` |
| `voices-v1.0.bin` | 28,214,398 bytes, `sha256` `bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d` |
| Stage | `python scripts/rl_demo.py voice` runs `scripts/rl_demo_tts.py` in that venv, then resamples each unit to 48 kHz mono |

The model files and the venv are not redistributed. No untrusted software was
installed for this cut.

## Captured clips (current cut)

All clips are 1920x1080 at 30 fps, captured from a 1440x810 CSS viewport at
`--force-device-scale-factor=1.3333`, i.e. exactly 1920x1080 physical pixels.
The dashboard clips were recorded from the existing `ui/dist` build with the
default API base `http://127.0.0.1:8000`; no rebuild during capture.

| Clip | Duration (s) | Evidence |
| --- | --- | --- |
| `c02_start_v3_clean.mp4` | 4.800 | Scenarios selection for `fusion-crash`/protected; trimmed at 4.77 s **before** the `INCOMPLETE EVIDENCE` start snapshot |
| `c02_report_v3.mp4` | 15.567 | C02 report: PASS, recovery 190.405 ms, valid output 1, assertions PASS |
| `c02_timeline_v3.mp4` | 11.067 | Full Target Timeline, static hold, containment measured |
| `c02_diagnosis_v3.mp4` | 12.567 | Dependency graph and rule-based diagnosis for the same C02 run |
| `c01_start_v3_clean.mp4` | 4.800 | `fusion-crash`/unprotected, ends on the Start control |
| `c01_report_v3.mp4` | 15.567 | C01 advisory report: host PASS, valid output 0.2, protected-only assertion FAIL marked advisory |
| `cpu_load_start_v3_clean.mp4` | 4.567 | Scenarios selection for `cpu-load`/protected |
| `cpu_load_report_v3.mp4` | 16.100 | CPU-load report: PASS, recovery 29.968 ms, p95 1,497 µs, jitter p99 1,739 µs |
| `sensor_fault_start_v3_clean.mp4` | 4.567 | Scenarios selection for `sensor-fault`/protected |
| `sensor_fault_report_v3.mp4` | 16.067 | Sensor-fault report: PASS, degraded rate 0.159, recovery 30.504 ms |
| `capabilities_v3.mp4` | 17.567 | Real Capabilities view: trace/HAM unsupported, CPU/sensor enabled, resource manager disabled |
| `benchmarks_v3.mp4` | 18.567 | Real Benchmarks view: 40-run receipt, all 95% intervals include zero |
| `qemu_bringup_v3.mp4` | 38.133 | Real `.\scripts\rl.ps1 qemu-bringup`, TCG boot and PASS lines |
| `qemu_c02_v3.mp4` | 29.600 | Real `qemu-c02` attempt and PASS line |
| `qemu_receipt_v3.mp4` | 7.033 | Parsed real `artifacts/qemu/qemu-c02.json` receipt |
| `qemu_stop_v3.mp4` | 7.533 | Real `qemu-stop` |

Raw start clips without `_clean` are retained for traceability and are not used
in the cut. The four report clips were re-recorded once after the first compose:
the dashboard's sticky header hid section headings at the original scroll
offset, so `scroll_to_heading` now stops 84 CSS px below the top and the
`reports` capture action re-filmed the same four completed runs. Their run IDs
and values did not change.

## Live runs shown

| Use | Run ID | Result |
| --- | --- | --- |
| C02 protected crash | `10607e8b-ba3d-4a9d-b39e-aaafba834413` | `COMPLETED`, `PASS`, `LIVE`, recovery **190.405 ms**, 0 deadline misses, valid output 1, 2,644 events, events `sha256` `e335e474586c6dcd72b495b678037abc1e0916bf10a19a1bf6155a62b867a105` |
| C01 unprotected crash | `6b7dd51d-aba4-4375-b598-e10e19ec1c3d` | `COMPLETED`, host verdict `PASS`; protected-only `control.valid_output_rate >= 0.99` assertion `FAIL` marked `ADVISORY`; valid output 0.2, 2,489 events, events `sha256` `444e4d3b11d8da4f591d91018c7e740d94dbe1ef79d13b9966d3b62e1e9dcb38` |
| CPU-load preset | `361264da-8f80-4c02-82a4-35047c003fd1` | `COMPLETED`, `PASS`, 2,649 events, recovery 29.968 ms, p95 1,497 µs, jitter p99 1,739 µs, events `sha256` `7b90e9bec68428d2179e73c0a8715070aca1e723093b336713cff16e91d087d4` |
| Sensor-fault preset | `1447194b-4f6b-4140-8223-5d69be24e990` | `COMPLETED`, `PASS`, 2,645 events, degraded rate 0.159, recovery 30.504 ms, events `sha256` `06d13d4351f668833272c46cbed9279de4cfe4cc926ef0c5ba04393292ab362e` |

All four were started from the real Scenarios view through the real Host API on
`127.0.0.1:8000` during this capture. The CPU-load and sensor-fault presets were
enabled and selectable in the dashboard; they were not run from the CLI.

## QEMU TCG segment

The QEMU target was brought up with `scripts/rl.py qemu-bringup` (module
`scripts/rl_qemu.py`), its C02 case was run, the receipt was displayed, and the
target was stopped with `qemu-stop`. QEMU is real software emulation:

- QEMU emulator version 11.1.0, accelerator `tcg`, 3 vCPU, 1,024 MiB; the
  project image has a 512 MiB `/data`.
- Filmed run: `2131f930-3d38-4d5d-9ecb-728e7401dae5`, `PASS`, recovery
  **230.411 ms**, 2,632 events, events `sha256`
  `c1d2caa3f91cda8a8110ad1e314cda6616e4972cba4560d2d2ac2d59a72d7310`,
  attempt 1 of up to 3.
- Reliability series on the same build: 10 of 10 protected C02 runs passed
  (`artifacts/qemu/reliability/final-series-20261206T153409Z-9498a1a7-512mib/attempt-01..10.json`),
  recovery min **189.737**, median **229.441**, max **231.535** ms. That series
  is the source of the on-screen "10 of 10" claim; the filmed run above is a
  separate, later PASS and is not counted as a success rate.
- Earlier teardown race: the previous build's session passed 1 of 3 attempts
  (`qemu-c02-r1.json`/`qemu-c02-r2.json` `FAIL`, `qemu-c02-r3.json` PASS, run
  `73d28e6f-e735-4928-b1fb-3af4bb5c608b`, 190.624 ms
  on build `20261206T134007Z-6ce91bd9`). Root cause was the Fusion heartbeat
  teardown race (FIX-011): Fusion stopped its 50 ms heartbeat before telemetry
  stop, the supervisor saw three missed pulses and SIGKILLed generation 2 at the
  common close. It was fixed in the target; no threshold was changed to mask it.
  The current cut states **10 of 10 on the fixed build** and names that root
  cause in one phrase.

The final cut does not claim that QEMU timing is hardware or VMware timing.

## Final matrix and build provenance

Read from `artifacts/matrix/20261206T153820Z-20b12e7f/matrix.json`
(`MANIFEST.sha256` sha256
`42e1d6e15e22f782fc7274ba65debf567be465a374b099a553d4b83219ffc377`):

- Build `20261206T153409Z-9498a1a7`; manifest `source_revision`
  `f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b`; built from the committed tree
  (`git status --short` empty before `target-build`; only `rl-fusion` differs
  from the previous build, the FIX-011 heartbeat-teardown fix).
- 3 rounds, 24 entries, 24 `PASS`, 22 live QNX runs.
- C02 recovery median **190.375 ms** `[189.513, 190.556]`.
- C01 valid output **0.201** `[0.2, 0.201]`.
- D01 deadline miss rate **0.101**, valid output 0.916.
- B01/B02/C02/D02 valid output 1.

Because the build was made from the committed tree, the manifest's
`source_revision` is the tested tree; no parent-revision caveat is needed. The
matrix card, end card and this record name `f41d9cf1`.

## Timeline overflow measurement

Before and after recording the timeline-bearing pages, the page measured
`.timeline` and every rendered descendant:

- `c02_timeline_v3`: `.timeline` rect
  `[240.744, 24.153, 1396.289, 679.681]` CSS px inside a 1440x809 viewport;
  **1,303** descendants checked; **0** outside the box beyond 0.5 px. Pass
  before and after recording.
- `c02_diagnosis_v3`: **1,303** descendants checked; **0** violations; pass
  before, after the scroll to the graph, and after recording.

Raw JSON:
`artifacts/media/captures_v3/measurements/c02_timeline_v3.timeline.json`
(with `.before`/`.after` variants) and
`artifacts/media/captures_v3/measurements/c02_diagnosis_v3.timeline.json`
(with `.before`/`.scrolled`/`.after`). The capture script still treats this
check as required and aborts the recording if it fails.

## Capture and compose settings

- Chrome 158.0.8127.108 with a dedicated temporary profile
  (`%TEMP%\rl-demo-capture-v3`, cleared before this capture), `--app`, no
  browser chrome in frame.
- `ffmpeg -f lavfi -i ddagrab=output_idx=0:framerate=30:video_size=1920x1080`
  plus `hwdownload,format=bgra,format=yuv420p`; `libx264 -preset veryfast
  -crf 12` intermediate. The Chrome render widget is aligned to (0,0) and its
  content size is checked to be exactly 1920x1080.
- Terminal: classic `conhost.exe`, Consolas 23 px for the QEMU scene, window
  content exactly 1920x1080, no title bar or private path.
- Compose: native 1920x1080 clips skip the scale/pad filter entirely; cards
  are rendered at 1920x1080 and are not rescaled; intermediate and caption
  passes use `libx264 -preset slow -crf 12`; final audio AAC 160 kbit/s.
- Captions: ASS, Segoe UI Semibold 42 px, white fill, 2.8 px black outline,
  no background box and no shadow (outline-only). The SRT sidecar carries the
  same narration text without the label chips.
- Labels: top-centre chips `LIVE · QNX`, `LIVE · ANALYSIS`, `QEMU · TCG`,
  `HOST-ONLY`, `STORED · MATRIX`, `STORED · CARD`. There is no REPLAY label.

## Exact production commands

```powershell
# 1. Host API and the existing fixed ui/dist build (default API base 8000)
.\.venv\Scripts\python.exe scripts\rl.py serve --port 8000
.\.venv\Scripts\python.exe -m http.server 5173 --bind 127.0.0.1 --directory ui/dist

# 2. Live dashboard clips, P1 presets, QEMU TCG segment, timeline checks
.\.venv\Scripts\python.exe scripts\rl_demo_capture.py all

# 2b. Optional: re-record only the four report clips for the stored run IDs
.\.venv\Scripts\python.exe scripts\rl_demo_capture.py reports

# 3. Voice, cards, composition and verification
.\.venv\Scripts\python.exe scripts\rl_demo.py voice
.\.venv\Scripts\python.exe scripts\rl_demo.py cards
.\.venv\Scripts\python.exe scripts\rl_demo.py compose
.\.venv\Scripts\python.exe scripts\rl_demo.py verify
```

`qemu` can also be captured alone with
`python scripts/rl_demo_capture.py qemu`; the method always calls `qemu-stop`
in a `finally` block, even if capture fails. QEMU and the Host API/dashboard
were stopped after the capture.

## Verification actually run

```
python scripts/rl_demo.py verify
# duration: 173.567 s
# video: h264 1920x1080 @ 30/1
# audio: aac 48000 Hz 1 ch
# CHECK PASS: duration, resolution, codecs
```

`ffprobe` stream details: H.264 High/5.0, yuv420p, 30/1, 733 kbit/s video;
AAC-LC 48 kHz mono 143 kbit/s. Loudness from
`ffmpeg -af ebur128=peak=true`: **-16.8 LUFS** integrated, 2.3 LU range, true
peak **-1.4 dBFS**.

Frame inspection: 18 stills were extracted from the final MP4 (each scene,
both timeline views, the C02/C01 reports, the CPU and sensor reports, QEMU
bring-up/PASS/receipt/stop, capabilities, benchmarks, diagnosis, conclusion and
end card); 18 were inspected at 1920x1080. Defects found and fixed during this
cut:

1. The first compose failed because `qemu_bringup_v3.mp4` is 38.133 s and the
   stored manifest started its segment at 38.5 s, producing an empty segment.
   The manifest was retimed to start at 32.8 s, which shows the command and the
   full PASS block.
2. The first report clips put the `Metrics` heading under the dashboard's
   sticky header (clipped at the top). `scroll_to_heading` now uses an 84 px
   offset, and the four report clips were re-recorded.
3. The capability narration said the resource manager was "unsupported"; the
   dashboard shows it as `DISABLED`. The narration now says kernel tracing and
   HAM are unsupported and the resource manager is disabled.
4. The QEMU narration/end card were updated from "1 PASS of 3" to 10 of 10 on
   the fixed build, naming the heartbeat teardown race and keeping the
   TCG-not-hardware caveat. Every licence/publication placeholder line was
   replaced with the public repository and Apache-2.0 statement.

Final frames show no timeline overflow, no clipped terminal text, no browser
chrome, no window title bar, no username, no guest IP, no token and no
unrelated window. The QEMU receipt on screen shows run
`2131f930-3d38-4d5d-9ecb-728e7401dae5`, recovery `230.411`, `PASS`, 2,632
events and its event hash. The end card states the public source, Apache-2.0,
10 of 10 protected QEMU C02 runs on this build and the tested tree.

## Tool versions

| Component | Version / method |
| --- | --- |
| OS | Windows 11 x64 (10.0.26300) |
| ffmpeg / ffprobe | 9.1-full_build (gyan.dev) |
| Chrome | 158.0.8127.108, official installed build, dedicated temporary profile outside the repo |
| Dashboard | Vite production build served on `127.0.0.1:5173`; React 19.3.1 |
| Host API | project CPython 3.12.13, `scripts/rl.py serve --port 8000` |
| Voice | Kokoro-82M v1.0 `af_sky` via `kokoro-onnx`, local ONNX, speed 0.94 |
| Screen capture | `ffmpeg -f lavfi -i ddagrab` (Desktop Duplication API), 1920x1080 at 30 fps, region 0,0; x264 CRF 12 intermediate; no upscaling |
| Terminal capture | `conhost.exe` classic console, 23 px for QEMU, 1920x1080 ddagrab |
| Capture driver | `scripts/rl_demo_capture.py` (CDP-driven real dashboard, ffmpeg, timeline measurement JSON) |
| QEMU | QEMU emulator 11.1.0, accelerator `tcg`, 3 vCPU, 1,024 MiB, 512 MiB `/data` |
| VMware guest | QNX 8.0.0 x86_64, 2 vCPU, 2,048 MiB |

The browser was driven through the real dashboard with a dedicated temporary
Chrome profile (`%TEMP%\rl-demo-capture-v3`), loopback API only. No cookies or
personal profile were used.

## Human review checklist before any upload

- [ ] Watch the whole file once with sound; confirm the synthetic `af_sky`
      voice and outline-only captions are intelligible on a normal laptop.
- [ ] Confirm the on-screen numbers match this record, the matrix `SUMMARY.md`
      and the acceptance reports: C02 190.405 ms live / 190.375 ms matrix,
      C01 0.2, CPU recovery 29.968 ms (p95 1,497 µs), sensor degraded 0.159,
      QEMU filmed run 230.411 ms and the 10-of-10 series.
- [ ] Confirm every segment carries `LIVE · QNX`, `LIVE · ANALYSIS`,
      `QEMU · TCG`, `HOST-ONLY`, `STORED · MATRIX` or `STORED · CARD`, and that
      no REPLAY label appears.
- [ ] Confirm the C01 advisory row is described as advisory, never as
      protected acceptance, and the protected-only assertion is visibly marked
      `FAIL`/`ADVISORY`.
- [ ] Confirm kernel tracing and HAM are described as unsupported and the
      resource manager as disabled.
- [ ] Confirm no `INCOMPLETE EVIDENCE` banner appears in the start clips and
      the reports shown belong to runs `10607e8b...`, `6b7dd51d...`,
      `361264da...` and `1447194b...`.
- [ ] Re-check every dashboard and terminal frame for a leaked username, IP,
      token, browser chrome or unrelated window.
- [ ] Confirm the timeline measurement JSON still shows 1,303 descendants and
      0 violations for the clips actually used.
- [ ] Confirm the QEMU receipt and narration state only the 10-of-10 series
      plus the separately filmed PASS, name the heartbeat teardown race, and
      keep the TCG-not-hardware caveat.
- [ ] Confirm the end card shows the public repository, Apache-2.0 and tested
      tree `f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b`, with no placeholder
      licence text or "nothing published" sentence.
- [ ] Confirm the upload account, title, description, thumbnail and licence
      wording before publishing. Uploading is a human action.

## Known limitations of this recording

- The QEMU target is TCG software emulation, not hardware or VMware timing.
  The 10-of-10 series and the filmed 230.411 ms PASS are real TCG results on
  this build, not a guarantee for other hosts or future runs.
- The VMware guest is 2 vCPU / 2,048 MiB; no hardware real-time guarantee is
  made.
- The C02/C01 start clips show the scenario selection immediately before Start
  and are trimmed before the run page's start-time `INCOMPLETE EVIDENCE`
  snapshot; the completed reports supply the live evidence.
- The benchmark view is the stored P1-07 receipt from build
  `20261206T084503Z-ef972fb7` (source `ab65400a`); the dashboard labels it as
  stored evidence, and this cut does not present it as a new run.
- The timeline clip is a static hold; its containment check passed before and
  after recording.
- The four report clips were re-filmed after the runs completed; they are live
  Host API report views for the same run IDs, not new runs.
