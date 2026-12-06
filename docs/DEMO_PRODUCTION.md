# Demo video production record

Local, English, 2:46.6 demo of ResilienceLab built from real runs on the
project-owned VMware QNX 8.0 guest plus one real QEMU TCG segment. Nothing here
was uploaded, published or submitted.

## Final outputs

| File | Value |
| --- | --- |
| Video | `artifacts/media/out/resiliencelab-demo.mp4` (git-ignored) |
| Captions (sidecar) | `artifacts/media/out/resiliencelab-demo.srt` (git-ignored) |
| Burned captions | `artifacts/media/out/resiliencelab-demo.ass` (build input, git-ignored) |
| Duration | **166.600 s** (2:46.6), within the 160-175 s target and under the 180 s hard limit |
| Video | H.264 High, level 5.0, 1920x1080, 30 fps, yuv420p; dashboard/terminal sources are native 1920x1080 and are **not** rescaled in compose |
| Audio | AAC-LC, 48 kHz, mono, 143 kbit/s; `loudnorm` to **-16.7 LUFS** integrated, LRA 2.4 LU, true peak -1.4 dBFS |
| `sha256` MP4 | `8479ac625ea9df2c7bbd92610e441d17072f732c2ba9555212a7657317043cc3` |
| `sha256` SRT | `adc89303cde405389016045a576197ec4de5406b8975cdd3533b66240fb1359f` |

`artifacts/media/` is excluded by `.gitignore`. Only `scripts/rl_demo.py`,
`scripts/rl_demo_capture.py`, `scripts/rl_demo_tts.py` and the documentation are
tracked from this work.

## Narration voice

The narration is synthetic, generated locally and offline by Kokoro-82M v1.0
(Apache-2.0 model) through `kokoro-onnx` (MIT). It is not a recording or a clone
of a person. The earlier cut used `af_heart` at speed 1.04; this cut uses the
softer, darker **`af_sky`** at **0.94**, with 0.32 s lead-in, 0.24 s between
sentences and 0.40 s scene tail.

Voice choice was made from the five installed Kokoro English voices, not from
an external service. Measured over the stock sample text:

| Voice | Median F0 | Median spectral centroid | Median RMS |
| --- | --- | --- | --- |
| `af_sky` (used) | 152.9 Hz | 1,073 Hz | 0.0917 |
| `af_nicole` | 157.9 Hz | 2,004 Hz | 0.1085 |
| `af_heart` (previous) | 198.3 Hz | 1,532 Hz | 0.1119 |
| `af_sarah` | 199.2 Hz | 1,869 Hz | 0.1309 |
| `af_bella` | 206.9 Hz | 1,552 Hz | 0.1298 |

`af_sky` has the lowest median pitch, lowest spectral centroid and lowest RMS of
the installed set, which matches the requested softer/warmer delivery. The
0.94 rate and short pauses replace the earlier brisk 1.04 read. The text was
shortened and re-paced for the new timing; "NDJSON" is spoken as "event log".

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

## Captured clips (current source)

All clips are 1920x1080 at 30 fps, captured from a 1440x810 CSS viewport at
`--force-device-scale-factor=1.3333`, i.e. exactly 1920x1080 physical pixels.
The dashboard clips were recorded from the existing `ui/dist` build with the
default API base `http://127.0.0.1:8000`; no rebuild during capture.

| Clip | Duration (s) | Evidence |
| --- | --- | --- |
| `artifacts/media/captures_v3/c02_start_v3_clean.mp4` | 4.567 | Scenarios selection for `fusion-crash`/protected; trimmed at 4.55 s **before** the `INCOMPLETE EVIDENCE` start snapshot |
| `artifacts/media/captures_v3/c02_report_v3.mp4` | 15.567 | C02 report: PASS, recovery 190.179 ms, valid output 1, assertions PASS |
| `artifacts/media/captures_v3/c02_timeline_v3.mp4` | 11.067 | Full Target Timeline, static hold, containment measured |
| `artifacts/media/captures_v3/c02_diagnosis_v3.mp4` | 12.567 | Dependency graph and rule-based diagnosis for the same C02 run |
| `artifacts/media/captures_v3/c01_start_v3_clean.mp4` | 4.800 | `fusion-crash`/unprotected, ends on `Starting...` |
| `artifacts/media/captures_v3/c01_report_v3.mp4` | 15.567 | C01 advisory report: host PASS, valid output 0.201, protected-only assertion FAIL marked advisory |
| `artifacts/media/captures_v3/cpu_load_start_v3_clean.mp4` | 4.567 | Scenarios selection for `cpu-load`/protected |
| `artifacts/media/captures_v3/cpu_load_report_v3.mp4` | 16.067 | CPU-load report: PASS, recovery 30.088 ms, p95 1,035 µs, jitter p99 1,320 µs |
| `artifacts/media/captures_v3/sensor_fault_start_v3_clean.mp4` | 4.567 | Scenarios selection for `sensor-fault`/protected |
| `artifacts/media/captures_v3/sensor_fault_report_v3.mp4` | 16.067 | Sensor-fault report: PASS, degraded 0.158, recovery 29.884 ms |
| `artifacts/media/captures_v3/capabilities_v3.mp4` | 17.567 | Real Capabilities view: trace/HAM unsupported, CPU/sensor enabled, resource manager disabled |
| `artifacts/media/captures_v3/benchmarks_v3.mp4` | 18.600 | Real Benchmarks view: 40-run receipt, all 95% intervals include zero |
| `artifacts/media/captures_v3/qemu_bringup_v3.mp4` | 43.133 | Real `.\scripts\rl.ps1 qemu-bringup`, TCG boot and PASS lines |
| `artifacts/media/captures_v3/qemu_c02_v3.mp4` | 29.133 | Real `qemu-c02` attempt and PASS line |
| `artifacts/media/captures_v3/qemu_receipt_v3.mp4` | 7.033 | Parsed real `artifacts/qemu/qemu-c02.json` receipt |
| `artifacts/media/captures_v3/qemu_stop_v3.mp4` | 7.533 | Real `qemu-stop` |

Raw start clips without `_clean` are retained for traceability and are not used
in the cut.

## Live runs shown

| Use | Run ID | Result |
| --- | --- | --- |
| C02 protected crash | `8c832b1d-c4a6-43e9-8de5-17099774a031` | `COMPLETED`, `PASS`, `LIVE`, recovery **190.179 ms**, 0 deadline misses, valid output 1, 2,643 events |
| C01 unprotected crash | `5952d333-280e-4398-9e16-8cc001e1f3a0` | `COMPLETED`, host verdict `PASS`; protected-only `control.valid_output_rate >= 0.99` assertion `FAIL` marked `ADVISORY`; valid output 0.201, 2,489 events |
| CPU-load preset | `e1e9707d-88a7-460d-94fe-142ea60ea440` | `COMPLETED`, `PASS`, 2,649 events, recovery 30.088 ms, p95 1,035 µs, jitter p99 1,320 µs |
| Sensor-fault preset | `a7b7d861-9347-4f20-9089-172ab5b9b9df` | `COMPLETED`, `PASS`, 2,645 events, degraded rate 0.158, recovery 29.884 ms |

All four were started from the real Scenarios view through the real Host API on
`127.0.0.1:8000` during this capture. The CPU-load and sensor-fault presets were
enabled and selectable in the dashboard; they were not run from the CLI.

## QEMU TCG segment

The QEMU target was brought up with `scripts/rl.py qemu-bringup` (module
`scripts/rl_qemu.py`), its C02 case was run, the receipt was displayed, and the
target was stopped with `qemu-stop`. QEMU is real software emulation:

- QEMU emulator version 11.1.0, accelerator `tcg`, 3 vCPU, 1,024 MiB.
- Filmed run: `ddda8a88-5332-4516-844f-2b3d9fcd3ef7`, `PASS`, recovery
  **229.651 ms**, 2,632 events, events sha256
  `924a88628dc144b9f37b4009b84d01cd853b9264a1d2e286cce489974ccbb149`,
  attempt 1 of 1.
- Earlier session: attempt 1 `FAIL` (`C02 supervisor exited with status 2`),
  attempt 2 `FAIL` (same), attempt 3 `PASS`, run
  `73d28e6f-e735-4928-b1fb-3af4bb5c608b`, recovery 190.624 ms. That earlier
  session is **1 PASS of 3 attempts** and is stated in the narration and final
  card.

Two further production attempts were also made while fixing terminal
legibility: `dc8cd5a0-ca6f-456b-a8cb-083f33b7e51e` (PASS, 229.802 ms, attempt
2 of 2) and `ac1af44b-9bab-42c7-8dcb-e2bf2c76cd54` (PASS, 189.410 ms, attempt 1
of 1). Their clips were superseded by the final `ddda8a88` take; their logs are
retained under `artifacts/env/` and the `dc8cd5a0` receipt remains in
`artifacts/qemu/`. The final cut does not claim that
QEMU timing is hardware or VMware timing.

## Final matrix and build provenance

Read from `artifacts/matrix/20261206T134658Z-6b7c7edc/matrix.json`
(`MANIFEST.sha256` sha256 `3622e5a066416ef220ab885689eb4bf84828732ff77d2b543b07d288be5739f2`):

- Build `20261206T134007Z-6ce91bd9`, 3 rounds, 24 entries, 24 `PASS`, 22 live
  QNX runs.
- C02 recovery median **189.956 ms** `[189.360, 190.306]`.
- C01 valid output **0.201** `[0.201, 0.201]`.
- D01 deadline miss rate **0.101**, valid output 0.915.
- B01/B02/C02/D02 valid output 1.

The build manifest records `source_revision`
`7457a45c91da5b7833070e17037cfa8904ba03cb` (the parent) because FIX-010 was
uncommitted at build time. The lead verified that all 29 hashed sources in the
manifest sha256 equal the files in commit
`2e5876b683fd00e4a885fa168c83ace6d6c7327c` (LF or CRLF form). The tested code is
therefore commit **2e5876b6**, which is what the matrix card, end card and this
record name. The manifest source field is retained above for traceability and is
not presented as the tested tree.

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
  (`%TEMP%\rl-demo-capture-v3`), `--app`, no browser chrome in frame.
- `ffmpeg -f lavfi -i ddagrab=output_idx=0:framerate=30:video_size=1920x1080`
  plus `hwdownload,format=bgra,format=yuv420p`; `libx264 -preset veryfast
  -crf 12` intermediate. The Chrome render widget is aligned to (0,0) and its
  content size is checked to be exactly 1920x1080.
- Terminal: classic `conhost.exe`, Consolas 23-28 px, window content exactly
  1920x1080, no title bar or private path.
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

# 3. Voice, cards, composition and verification
.\.venv\Scripts\python.exe scripts\rl_demo.py voice
.\.venv\Scripts\python.exe scripts\rl_demo.py cards
.\.venv\Scripts\python.exe scripts\rl_demo.py compose
.\.venv\Scripts\python.exe scripts\rl_demo.py verify
```

`qemu` can also be captured alone with
`python scripts/rl_demo_capture.py qemu`; the method always calls `qemu-stop`
in a `finally` block, even if capture fails.

## Verification actually run

```
python scripts/rl_demo.py verify
# duration: 166.600 s
# video: h264 1920x1080 @ 30/1
# audio: aac 48000 Hz 1 ch
# CHECK PASS: duration, resolution, codecs
```

`ffprobe` stream details: H.264 High/5.0, yuv420p, 30/1, 785 kbit/s video;
AAC-LC 48 kHz mono 143 kbit/s. Loudness from
`ffmpeg -af ebur128=peak=true`: **-16.7 LUFS** integrated, 2.4 LU range, true
peak **-1.4 dBFS**.

Frame inspection: 17 stills were extracted from the final MP4 (each scene,
both timeline views, the C02/C01 reports, the CPU and sensor reports, QEMU
bring-up/PASS/receipt, capabilities, benchmarks, diagnosis and the end card); at
least 12 were inspected in detail at 1920x1080. The first pass found three defects
that were fixed and re-rendered:

1. The C02 start clip showed the run page's start-time `INCOMPLETE EVIDENCE`
   banner; it was re-trimmed at 4.55 s before that snapshot.
2. Captions overlapped card footer lines and carried cut/speed notes; card
   footers were removed and captions now carry narration only.
3. The QEMU terminal line was clipped at 26 px; it was re-recorded at 23 px and
   the complete PASS line/receipt are visible.

Final frames show no timeline overflow, no clipped terminal text, no browser
chrome, no window title bar, no username, no guest IP, no token and no
unrelated window. The QEMU receipt on screen shows run
`ddda8a88-5332-4516-844f-2b3d9fcd3ef7`, recovery `229.651`, `PASS`, 2,632
events and its event hash. The end card states the earlier QEMU session's
**1 PASS of 3 attempts** and the tested tree.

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
| Terminal capture | `conhost.exe` classic console, 23 px for QEMU and 28 px for the old smoke clip, 1920x1080 ddagrab |
| Capture driver | `scripts/rl_demo_capture.py` (CDP-driven real dashboard, ffmpeg, timeline measurement JSON) |
| QEMU | QEMU emulator 11.1.0, accelerator `tcg`, 3 vCPU, 1,024 MiB |
| VMware guest | QNX 8.0.0 x86_64, 2 vCPU, 2,048 MiB |

The browser was driven through the real dashboard with a dedicated temporary
Chrome profile (`%TEMP%\rl-demo-capture-v3`), loopback API only. No cookies or
personal profile were used.

## Human review checklist before any upload

- [ ] Watch the whole file once with sound; confirm the synthetic `af_sky`
      voice and outline-only captions are intelligible on a normal laptop.
- [ ] Confirm the on-screen numbers match this record, the matrix `SUMMARY.md`
      and the acceptance reports: C02 190.179 ms (live) / 189.956 ms (matrix),
      C01 0.201, CPU recovery 30.088 ms, sensor degraded 0.158, QEMU 229.651 ms
      and the earlier 1-of-3 QEMU session.
- [ ] Confirm every segment carries `LIVE · QNX`, `LIVE · ANALYSIS`,
      `QEMU · TCG`, `HOST-ONLY`, `STORED · MATRIX` or `STORED · CARD`, and that
      no REPLAY label appears.
- [ ] Confirm the C01 advisory row is described as advisory, never as
      protected acceptance.
- [ ] Confirm kernel tracing, HAM and the resource manager are described as
      blocked/unsupported.
- [ ] Confirm the C02 start clip has no `INCOMPLETE EVIDENCE` banner and the
      report shown is the completed evidence for run `8c832b1d...`.
- [ ] Re-check every dashboard and terminal frame for a leaked username, IP,
      token, browser chrome or unrelated window.
- [ ] Confirm the timeline measurement JSON still shows 1,303 descendants and
      0 violations for the clips actually used.
- [ ] Confirm the QEMU receipt and end card both state the earlier session's
      **1 PASS of 3 attempts**, and that the filmed run's own attempt count is
      not presented as a success rate.
- [ ] Confirm the tested tree is shown as `2e5876b6`, with the manifest's
      parent `7457a45` explained honestly.
- [ ] Choose the repository licence and complete the publication approval
      before uploading anywhere. Nothing in this directory is published.

## Known limitations of this recording

- The QEMU target is TCG software emulation, not hardware or VMware timing.
  Its filmed C02 passed on the first attempt, while the earlier session passed
  1 of 3 attempts; both facts are on screen.
- The C02 start clip shows the scenario selection immediately before Start; it
  is trimmed before the start-time `INCOMPLETE EVIDENCE` snapshot. The
  completed report supplies the live evidence. The C01 start clip ends on
  `Starting...`.
- The CPU-load and sensor-fault values in this cut are from the new live runs
  on build `20261206T134007Z-6ce91bd9`, not from the earlier P1 acceptance
  build. Their recovery values (30.088 ms and 29.884 ms) differ from the older
  quoted 19.7 ms/30.2 ms and are not mixed with them.
- The VMware guest is 2 vCPU / 2,048 MiB; no hardware real-time guarantee is
  made.
- Raw start clips still contain the start-time `INCOMPLETE EVIDENCE` tail; they
  are retained but not used. Only the `_clean` variants are composed.
