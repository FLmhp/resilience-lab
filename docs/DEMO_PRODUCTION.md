# Demo video production record

Local, English, 2:51 demo of ResilienceLab built from real runs on the
project-owned VMware QNX 8.0 guest. Nothing here was uploaded or published.

## Final outputs

| File | Value |
| --- | --- |
| Video | `artifacts/media/out/resiliencelab-demo.mp4` (git-ignored) |
| Captions (sidecar) | `artifacts/media/out/resiliencelab-demo.srt` (git-ignored) |
| Burned captions | `artifacts/media/out/resiliencelab-demo.ass` (build input, git-ignored) |
| Duration | **171.267 s** (2:51.3), within the 160-175 s target |
| Video | H.264 High, 1920x1080, 30 fps, yuv420p, x264 preset slow CRF 14 for scenes and the caption pass; dashboard sources are native 1920x1080 and are not rescaled |
| Audio | AAC, 48 kHz, mono, about 145 kbit/s; `loudnorm` to -16.3 LUFS integrated, loudness range 2.4 LU, true peak -1.4 dBFS |
| `sha256` MP4 | `329942367cebeb7ddc0d253bf346695833eb252b782a44543800002be74e670b` |
| `sha256` SRT | `59d290a8ddf369493508c3c18afc5431e0b9d0f0c15c0085bf5721e4aa5859de` |

The media directory is under `artifacts/`, which `.gitignore` excludes. Only
`scripts/rl_demo.py`, `scripts/rl_demo_capture.py`, `scripts/rl_demo_tts.py`
and the documentation are tracked from this work.

## Narration voice

The narration is a synthetic voice, not a recording or clone of a person. It is
generated locally and offline by Kokoro-82M v1.0 (Apache-2.0 model) through the
`kokoro-onnx` package (MIT) with the stock `af_heart` voice at speed 1.04. The
earlier cut used the Windows SAPI voice Microsoft David, which sounded
mechanical; it is no longer used.

| Component | Detail |
| --- | --- |
| Install location | `%LOCALAPPDATA%\ResilienceLab\tts` (own venv from the project CPython 3.12, outside the repository and never committed) |
| Packages | `kokoro-onnx 0.6.1`, `onnxruntime 1.32.0`, `soundfile 0.14.0`, `espeakng-loader 0.2.4`, `phonemizer 3.6.0` |
| Model files | official `model-files-v1.0` release assets of `thewh1teagle/kokoro-onnx`; the release publishes no digests, so the hashes below were computed after download |
| `kokoro-v1.0.onnx` | 325,532,387 bytes, `sha256` `7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5` |
| `voices-v1.0.bin` | 28,214,398 bytes, `sha256` `bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d` |
| Stage | `python scripts/rl_demo.py voice` runs `scripts/rl_demo_tts.py` in that venv, then resamples each unit to 48 kHz mono |

The narration text was shortened and re-paced for the new voice; "NDJSON" is
spoken as "event log". The model files and the venv are not redistributed.

## 2026-12-06 crisp 1080p re-capture (current source clips)

Re-recorded after commit `c4cca69` (Target Timeline marker fix) from the
already-built `ui/dist` (default API base `http://127.0.0.1:8000`, no rebuild
during capture). These clips replaced the dashboard and terminal clips of the
earlier 170.9 s cut, which showed a Target Timeline marker label sticking out
past the left edge. All clips are 1920x1080 at 30 fps, captured as exactly
1920x1080 physical pixels with no upscaling, and the final cut above is composed
from them.

| Clip | Duration (s) | Resolution | fps | Evidence |
| --- | --- | --- | --- | --- |
| `artifacts/media/captures_v2/c02_start_v2_clean.mp4` | 4.800 | 1920x1080 | 30/1 | Recommended C02 start: Scenarios selection, `Start run` click, ends on `Starting...`; no run-page banner |
| `artifacts/media/captures_v2/c02_start_v2.mp4` | 9.533 | 1920x1080 | 30/1 | Raw C02 start with ~4.8 s extra tail; the tail shows the start-time `INCOMPLETE EVIDENCE` page, trim before 4.8 s |
| `artifacts/media/captures_v2/c02_report_v2.mp4` | 15.567 | 1920x1080 | 30/1 | C02 report: PASS, recovery 189.915 ms, 0 misses, valid output 1 |
| `artifacts/media/captures_v2/c02_timeline_v2.mp4` | 11.100 | 1920x1080 | 30/1 | Full Target Timeline, static hold; marker containment measured |
| `artifacts/media/captures_v2/c02_diagnosis_v2.mp4` | 12.533 | 1920x1080 | 30/1 | Dependency graph and rule-based Diagnosis for the same C02 run |
| `artifacts/media/captures_v2/c01_start_v2_clean.mp4` | 4.800 | 1920x1080 | 30/1 | Recommended C01 start: fusion-crash + unprotected selected, ends on `Starting...` |
| `artifacts/media/captures_v2/c01_start_v2.mp4` | 9.533 | 1920x1080 | 30/1 | Raw C01 start; same start-page tail caveat as C02 |
| `artifacts/media/captures_v2/c01_report_v2.mp4` | 15.600 | 1920x1080 | 30/1 | C01 advisory report: host PASS, valid output 0.2, protected-only assertion FAIL marked ADVISORY |
| `artifacts/media/captures_v2/capabilities_v2.mp4` | 17.600 | 1920x1080 | 30/1 | Real Capabilities view: CPU/sensor AVAILABLE, kernel trace/HAM UNSUPPORTED |
| `artifacts/media/captures_v2/benchmarks_v2.mp4` | 18.567 | 1920x1080 | 30/1 | Real Benchmarks view: 40-run receipt, all 95% intervals include zero |
| `artifacts/media/captures_v2/terminal_target_smoke_v2.mp4` | 15.600 | 1920x1080 | 30/1 | Real `target-smoke`, large console font, session `20261206T122531Z-be122778`, exit 0, P00-P07 PASS |

### New live runs

| Use | Run ID | Result |
| --- | --- | --- |
| C02 protected crash | `c6567db5-2e30-46c6-819c-d60e2e7fd000` | `COMPLETED`, `PASS`, `LIVE`, recovery **189.915 ms**, 0 deadline misses, valid output 1, 2,643 events |
| C01 unprotected crash | `accfa93e-fa55-44cf-b0b2-e64c8594e159` | `COMPLETED`, host verdict `PASS`; protected-only `control.valid_output_rate >= 0.99` assertion is `FAIL` and marked `ADVISORY`; valid output 0.2, 0 deadline misses, 2,489 events |

Both were started from the real Scenarios view through the real Host API on
`127.0.0.1:8000` during the recording. C02 report/timeline/diagnosis and C01
report are from these runs. No stored run was replayed as a new run.

### Timeline overflow measurement

Before recording the timeline-bearing pages, and again after, the page measured
`.timeline` and every rendered descendant:

- `c02_timeline_v2`: `.timeline` rect `[240.74, 24.15, 1396.29, 679.68]` CSS
  px; **1,303** descendants checked; **0** outside the box beyond the 0.5 px
  tolerance. Pass before and after recording.
- `c02_diagnosis_v2`: **1,303** descendants checked; **0** violations; pass
  before, after the scroll to the graph, and after recording.

Raw JSON (latest) and per-phase checks:
`artifacts/media/captures_v2/measurements/c02_timeline_v2.timeline.json` with
`.before.timeline.json`/`.after.timeline.json`, and
`.../c02_diagnosis_v2.timeline.json` with
`.before`/`.scrolled`/`.after.timeline.json`.

### Capture method (new clips)

- Chrome 158.0.8127.108 with a dedicated temporary profile
  (`%TEMP%\rl-demo-capture-v2`), `--app`, no browser chrome in frame.
- CSS viewport 1440x810 at `--force-device-scale-factor=1.3333`; measured
  `innerWidth=1440`, `innerHeight=809`, `devicePixelRatio=1.3333`. The Chrome
  render widget was positioned at (0,0) with an exact 1920x1080 physical
  content area; the window frame is off-screen. Capture region is exactly
  1920x1080 at (0,0).
- `ffmpeg -f lavfi -i ddagrab=output_idx=0:framerate=30:video_size=1920x1080`
  plus `hwdownload,format=bgra,format=yuv420p`; `libx264 -preset veryfast
  -crf 12 -pix_fmt yuv420p`. Intermediate is near-lossless and is **not**
  scaled in compose.
- Scrolls are animated over 1.2-1.8 s and followed by 2-5 s holds; the timeline
  clip is a static 7 s hold so the fault markers stay in frame.
- Terminal: classic `conhost.exe` console, 28 px Consolas, window content at
  (0,0), same 1920x1080 ddagrab capture. No terminal title bar or path is
  visible; the prompt is `PS>`.

### Compose notes for the lead

- Use the `*_clean.mp4` start clips, or trim the raw ones before 4.8 s. The raw
  tail shows the UI's start-time `INCOMPLETE EVIDENCE` snapshot; it is the live
  start state, not the final evidence.
- Do **not** apply `scale=1920:1080`/pad to these clips; they are already
  1920x1080. Skipping the scaler preserves the crisp text. Use the existing
  `-crf 18` or better for the final encode.
- The diagnosis clip contains the dependency graph first, then the diagnosis
  panel; the timeline clip holds the full timeline.
- Scene durations can change freely; the clips have extra head/tail except the
  clean start trims, which end on `Starting...`.

## Story and segment provenance

| Time (s) | Segment | Label on screen | Footage |
| --- | --- | --- | --- |
| 0.0-15.6 | Problem and positioning | none | Generated cards |
| 15.6-30.4 | Architecture and QNX technologies | `ARCHITECTURE` | Generated diagram from `README.md` / `target/` |
| 30.4-38.8 | Real guest probe | `LIVE QNX` | Real `.\scripts\rl.ps1 target-smoke` capture; session `20261206T122531Z-be122778`, exit 0, P00-P07 PASS |
| 38.8-61.6 | Live C02 protected crash | `LIVE QNX` | Real dashboard start of a live run, then the completed report of run `c6567db5-2e30-46c6-819c-d60e2e7fd000` at 0.86x; the cut is stated on screen |
| 61.6-76.0 | Live C01 unprotected contrast | `LIVE QNX` | Real dashboard start, then the completed advisory report of run `accfa93e-fa55-44cf-b0b2-e64c8594e159` |
| 76.0-93.7 | Recovery and diagnostic timeline | `LIVE QNX` | Same C02 run, Target Timeline held at 0.63x; marker containment measured |
| 93.7-116.7 | Final matrix results | `FINAL MATRIX · STORED REAL RUNS` | Chart generated from `artifacts/matrix/20261206T160300Z-a3b00233/matrix.json` |
| 116.7-129.3 | P1/P2 capability status | `HOST-ONLY VIEW` | P1 acceptance card (earlier accepted build) and the real Capabilities view |
| 129.3-140.8 | Observability overhead | `HOST-ONLY VIEW` | Real Benchmarks view of the P1-07 receipt |
| 140.8-153.0 | Dependency graph and rule-based diagnosis | `LIVE RUN ANALYSIS · RULE-BASED` | Real run analysis of the C02 run `c6567db5...` |
| 153.0-171.3 | Reproducibility and limits | `REPRODUCIBLE` | Generated cards with the final matrix, build and source IDs |

No segment is a replay. There is no `REPLAY` label because no stored run was
played back as a new run. The matrix and benchmark shots are explicitly
labelled stored/host-only evidence.

## Runs shown in the earlier 170.9 s cut (superseded)

These are the runs of the earlier cut, retained for traceability. The
current re-capture uses the new IDs in the section above.

| Use | Run ID | Result |
| --- | --- | --- |
| Protected crash (C02) | `fa131a2c-d44f-488d-95b0-e7b8c8f6be93` | `COMPLETED`, `PASS`, `LIVE`, recovery 190.203 ms, 0 deadline misses, valid output 1, 2,644 events |
| Unprotected crash (C01) | `49433c13-ffd3-4664-bc08-c8a5fa3d3c99` | `COMPLETED`, host verdict `PASS` with the protected-only valid-output assertion `FAIL` marked advisory; valid output 0.201, 0 deadline misses |

Both runs were started from the dashboard's Scenarios view against the real
Host API on `127.0.0.1:8000`. The C02 report was reloaded once so the UI
refreshed its integrity snapshot to `INTEGRITY COMPLETE`; before that reload
the run page retained the start-time `INCOMPLETE EVIDENCE` snapshot even though
`GET /api/v1/runs/{id}/integrity` already returned `COMPLETE`. This is a UI
refresh limitation observed during recording, not a change to the evidence.
The report page itself showed `PASS` and the complete evidence hashes.

A rehearsal protected run `02c91920-d02a-499c-a3e2-48cc5a0ac29f` (recovery
189.924 ms) was used to validate the flow and is **not** in the final cut.

The terminal segment used the real allowlisted smoke probes:
`20261206T113708Z-4d78d08b`, exit code 0, P00-P07 PASS. The exact command on
screen is `.\scripts\rl.ps1 target-smoke`.

## P1/P2 evidence shown

- **CPU load and sensor fault (P1-01/P1-02, PASS, LIVE_QNX)**: the card quotes
  the accepted results in `docs/P1_ACCEPTANCE_REPORT.md` for build
  `20261206T074434Z-bbd23631` (0 deadline misses; CPU latency p95 1,243 us,
  jitter p99 1,506 us, recovery 19.7 ms; sensor degraded rate 0.158, recovery
  30.2 ms). It is labelled as an earlier accepted build, not as a run of this
  take.
- **Fresh P1 rerun caveat**: on the final-matrix build
  `20261206T095529Z-f60ac6a6` a fresh `cpu-load` run
  (`0dd1891a-15e6-4a6d-a2e3-792a5125b073`, then CLI `4dc899e1-55c6-445e-857f-b16d3f400c0e`)
  and a fresh `sensor-fault` run (`6f02cf18-71ac-4820-baab-3ab80be5289c`) each
  ended `ERROR`/`INVALID` before any event with `GATEWAY_ERROR:
  GatewayRemoteError`. They are retained locally and are **not** presented as
  passes. A plain baseline run on the same build/deployment passed, so this is
  specific to the optional fault presets on this build.
- **Overhead (P1-07, PASS, LIVE_QNX)**: dashboard view of receipt session
  `20261206T090724Z-b89da89a`, build `20261206T084503Z-ef972fb7`, 40 runs
  across five configurations. Every 95% bootstrap interval includes zero; the
  caption says overhead is not distinguishable and none is claimed.
- **Dependency graph (P1-05) and rule-based diagnosis (P2-01)**: computed by
  the Host API from the real C02 events. The new `c02_diagnosis_v2` clip uses
  run `c6567db5-2e30-46c6-819c-d60e2e7fd000`; the earlier cut used
  `fa131a2c...`. The on-screen diagnosis is
  labelled `RULE BASED` with provenance `rule_based`, provider configured
  `false`, external enabled `false`; no LLM or network call.
- **Blocked items**: kernel tracing, HAM and the native resource manager are
  shown in the real Capabilities view as unsupported/disabled with their
  reasons. The caption states they are blocked on this unprivileged guest.

## Final matrix numbers used by the chart

Read directly from
`artifacts/matrix/20261206T160300Z-a3b00233/matrix.json`:

- Build `20261206T095529Z-f60ac6a6`, source
  `050f6e3fb257d434736b09ed5fdef642c40db9b6`, 3 rounds, 24 entries, 24 PASS,
  22 live QNX runs.
- C02 recovery median 190.063 ms `[189.698, 190.220]`.
- C01 valid output 0.201 `[0.2, 0.201]`.
- D01 deadline miss rate 0.101.
- B01/B02/C02/D02 valid output 1.

## Tool versions and capture method

| Component | Version / method |
| --- | --- |
| OS | Windows 11 x64 (10.0.26300) |
| ffmpeg / ffprobe | 9.1-full_build (gyan.dev) |
| Chrome | 158.0.8127.108, official installed build, dedicated temporary profile outside the repo |
| Dashboard | Vite 7.3.8 production build served on `127.0.0.1:5173`; React 19.3.1 |
| Host API | project CPython 3.12.13, `scripts/rl.py serve --port 8000` |
| Voice | Kokoro-82M v1.0 `af_heart` via `kokoro-onnx`, local ONNX, speed 1.04; see Narration voice |
| Screen capture | `ffmpeg -f lavfi -i ddagrab` (Desktop Duplication API), **1920x1080 at 30 fps, region 0,0**; x264 CRF 12 intermediate; no upscaling |
| Terminal capture | `conhost.exe` classic console, 28 px Consolas, 1920x1080 ddagrab region, 30 fps |
| Capture driver | `scripts/rl_demo_capture.py` (CDP-driven real dashboard, ffmpeg, timeline measurement JSON) |

The browser was driven through the real dashboard with a dedicated
temporary Chrome profile (`%TEMP%\rl-demo-capture-v2`), loopback API only. No
cookies or personal profile were used. The old 1600x1000 clips are superseded by
`artifacts/media/captures_v2/`; the terminal segment there is a real classic
console running the same `target-smoke` command a human would run.

## Exact production commands

```powershell
# 1. Host API + the existing fixed ui/dist build (do not rebuild it with a
#    different VITE_API_BASE; the default http://127.0.0.1:8000 is required)
.\.venv\Scripts\python.exe scripts\rl.py serve --port 8000
.\.venv\Scripts\python.exe -m http.server 5173 --bind 127.0.0.1 --directory ui/dist

# 2. Crisp 1080p dashboard + terminal re-capture (new live C02/C01 runs,
#    timeline measurement JSON; see docs/DEMO_PRODUCTION.md section above)
.\.venv\Scripts\python.exe scripts\rl_demo_capture.py all

# 3. Voice (Kokoro), cards, composition and checks:
.\.venv\Scripts\python.exe scripts\rl_demo.py voice
.\.venv\Scripts\python.exe scripts\rl_demo.py cards
.\.venv\Scripts\python.exe scripts\rl_demo.py compose
.\.venv\Scripts\python.exe scripts\rl_demo.py verify

# 4. Compose and verify (lead; use the new captures_v2 clips)
.\.venv\Scripts\python.exe scripts\rl_demo.py compose
.\.venv\Scripts\python.exe scripts\rl_demo.py verify
```

Dashboard recording procedure (repeated per scene, real UI only):

1. Start the API and static dashboard; verify `/api/v1/health` shows
   `data_mode=live`, target `CONNECTED`.
2. Open `http://127.0.0.1:5173/#/scenarios` in the dedicated Chrome profile,
   select `fusion-crash`, choose `protected` or `unprotected`, then start the
   run. A release build of the dashboard is used (no Vite dev overlay).
3. Capture the 1920x1080 physical content region with
   `ddagrab=output_idx=0:framerate=30:video_size=1920x1080:offset_x=0:offset_y=0`
   piped through `hwdownload,format=bgra,format=yuv420p`, H.264 CRF 12.
   `scripts/rl_demo_capture.py` aligns the Chrome render widget to (0,0) and
   verifies the content is exactly 1920x1080 before recording.
4. After the run reaches COMPLETED, load `#/reports/<run_id>` fresh; the new
   captures show the completed report without a manual reload. Record the
   report, timeline, graph and diagnosis. The timeline measurement must pass
   with 0 violations before and after the clip.
5. Never record the desktop: verify each clip's first/last frames. A screen
   capture of the full desktop was deliberately discarded during production
   because it contained unrelated windows; it is not used.

## Verification actually run

Final cut:

```
python scripts/rl_demo.py verify
# duration: 171.267 s; video: h264 1920x1080 @ 30/1; audio: aac 48000 Hz 1 ch
# CHECK PASS: duration, resolution, codecs
```

Loudness from `ffmpeg -af ebur128=peak=true`: -16.3 LUFS integrated, 2.4 LU range,
true peak -1.4 dBFS. Eleven frames across the timeline were viewed after
composition; the Target Timeline markers sit inside the timeline box.

Note: with this ffmpeg build (9.1), AAC at `-b:a 192k` on this 48 kHz mono
source hung indefinitely while 160k, 128k and the default bit rate finished in
under a second, so the final audio is encoded at 160k and every ffmpeg call in
`rl_demo.py` now passes `-nostdin`.

New re-capture clips (all passes):

```
ffprobe -v error -show_entries format=duration:stream=width,height,r_frame_rate,codec_name -of json <clip>
# every clip: h264 1920x1080 30/1, no scaling, durations in the table above
```

Timeline measurement JSON reports 1,303 descendants checked and 0 violations
at ±0.5 px for both `c02_timeline_v2` and `c02_diagnosis_v2`. Stills were
extracted and inspected at 2-3 s, the report top/metrics/assertions, the full
timeline, the diagnosis, capabilities, benchmarks, the terminal prompt and
PASS block, and the clean start last frames. They show no browser chrome, no
window title bar, no username, no guest IP, no token and no unrelated window.
The clean start clips end on `Starting...` with the correct policy
(`protected` for C02, `unprotected` for C01).

## Human review checklist before any upload

- [ ] Watch the whole file once with sound; confirm the synthesized voice and
      captions are intelligible on a normal laptop.
- [ ] Confirm the on-screen numbers match `docs/STATUS.md`, the matrix
      `SUMMARY.md`, and `docs/P1_ACCEPTANCE_REPORT.md`.
- [ ] Confirm `LIVE QNX`, `HOST-ONLY VIEW`, `FINAL MATRIX · STORED REAL RUNS`
      and `RULE-BASED` labels are visible and accurate.
- [ ] Confirm the C01 advisory row is described as advisory, never as
      protected acceptance.
- [ ] Confirm kernel tracing, HAM and the resource manager are described as
      blocked/unsupported.
- [ ] Use the `*_clean.mp4` start clips (or trim the raw start clips before
      4.8 s); confirm they end on `Starting...` and never show the start-time
      `INCOMPLETE EVIDENCE` page as if it were the result.
- [ ] Re-check the terminal clip and every dashboard clip for a leaked
      username, IP, token, browser chrome or unrelated window.
- [ ] Confirm the text is crisp at 1080p and the new clips were not scaled in
      compose; inspect the timeline and report tables at full size.
- [ ] Confirm the timeline measurement JSON still shows 0 violations for the
      clip actually used.
- [ ] Decide whether the P1 card's "earlier accepted build" note is acceptable
      for the target audience, or replace it after a working P1 rerun.
- [ ] Choose the repository licence and complete the publication approval
      before uploading anywhere. Nothing in this directory is published.

## Known limitations of this recording

- The raw start clips (`c02_start_v2.mp4`, `c01_start_v2.mp4`) include about
  4.8 s of the live start-time `INCOMPLETE EVIDENCE` run page. That is the real
  state immediately after Start, not the completed evidence. Use the
  `*_clean.mp4` variants, or trim the raw clips before 4.8 s. The clean variants
  end on `Starting...`; hold the last frame or cut to the report.
- The earlier 170.9 s cut needed a manual Reload to replace a stale
  start-time `INCOMPLETE EVIDENCE` snapshot. The new report clips load after
  completion and show the completed verdict; no reload was needed for them.
- A fresh `cpu-load` and `sensor-fault` rerun on the final-matrix build failed
  with `GATEWAY_ERROR` before any event. The P1 card therefore quotes the
  earlier accepted live build and says so.
- The C01 report shows host verdict `PASS` with a `FAIL` on the protected-only
  valid-output assertion and an explicit advisory banner; the narration says
  "advisory comparison, not protected acceptance".
- The recording is a VMware guest; the video repeats that it is not a hardware
  real-time guarantee.
- The new clips are 1920x1080; applying `scale=1920:1080` again in compose will
  soften them. Skip that filter for these inputs.
