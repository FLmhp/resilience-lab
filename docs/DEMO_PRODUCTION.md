# Demo video production record

Local, English, 2:50 demo of ResilienceLab built from real runs on the
project-owned VMware QNX 8.0 guest. Nothing here was uploaded or published.

## Final outputs

| File | Value |
| --- | --- |
| Video | `artifacts/media/out/resiliencelab-demo.mp4` (git-ignored) |
| Captions (sidecar) | `artifacts/media/out/resiliencelab-demo.srt` (git-ignored) |
| Burned captions | `artifacts/media/out/resiliencelab-demo.ass` (build input, git-ignored) |
| Duration | **170.900 s** (2:50.900), within the 160-175 s target |
| Video | H.264, 1920x1080, 30 fps, yuv420p |
| Audio | AAC, 48 kHz, mono, 124 kbit/s average (encoded at 192k, loudness-normalised to -16 LUFS; local System.Speech voice) |
| `sha256` MP4 | `96b90d134f300f7c270d54c66c451448d5f7273d498e1df7b6a0e585bbfb719b` |
| `sha256` SRT | `aeb0c08367fc86d09c02997c4bc560d157a818ad4cd87dfd16f6e9bb3563c8dd` |

The media directory is under `artifacts/`, which `.gitignore` excludes. Only
`scripts/rl_demo.py` and the documentation are tracked from this work.

## Story and segment provenance

| Time (s) | Segment | Label on screen | Footage |
| --- | --- | --- | --- |
| 0.0-13.9 | Problem and positioning | none | Generated card (no claims beyond the docs) |
| 13.9-26.7 | Architecture and QNX technologies | `ARCHITECTURE` | Generated diagram from `README.md` / `target/` |
| 26.7-34.8 | Real guest probe | `LIVE QNX` | Real `.\scripts\rl.ps1 target-smoke` console capture; session `20261206T113708Z-4d78d08b`, exit 0, P00-P07 PASS |
| 34.8-62.1 | Live C02 protected crash through the Host API and dashboard | `LIVE QNX` | Real dashboard recording; run `fa131a2c-d44f-488d-95b0-e7b8c8f6be93`; report scroll at 0.54x; cut to verified evidence stated in the caption |
| 62.1-76.6 | Live C01 unprotected contrast | `LIVE QNX` | Real dashboard recording; run `49433c13-ffd3-4664-bc08-c8a5fa3d3c99`; cut to the completed advisory report |
| 76.6-93.2 | Recovery and diagnostic timeline | `LIVE QNX` | Same C02 run, target timeline; 0.66x scroll |
| 93.2-115.7 | Final matrix results | `FINAL MATRIX · STORED REAL RUNS` | Chart generated from `artifacts/matrix/20261206T160300Z-a3b00233/matrix.json` |
| 115.7-129.3 | P1/P2 capability status | `HOST-ONLY VIEW` | P1 acceptance card (earlier accepted build) + real dashboard Capabilities view |
| 129.3-139.7 | Observability overhead | `HOST-ONLY VIEW` | Real dashboard Benchmarks view of the recorded P1-07 receipt; 0.77x scroll |
| 139.7-154.3 | Dependency graph and rule-based diagnosis | `LIVE RUN ANALYSIS · RULE-BASED` | Real dashboard run analysis of `fa131a2c...`; 0.69x scroll |
| 154.3-170.9 | Reproducibility and limits | `REPRODUCIBLE` | Generated cards with the final matrix, build and source IDs |

No segment is a replay. There is no `REPLAY` label because no stored run was
played back as a new run. The matrix and benchmark shots are explicitly
labelled stored/host-only evidence.

## Runs shown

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
  the Host API from the real `fa131a2c...` events. The on-screen diagnosis is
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
| Voice | `System.Speech` / `Microsoft David Desktop`, rate 3, 48 kHz 16-bit mono, local only |
| Screen capture | `ffmpeg -f lavfi -i ddagrab` (Desktop Duplication API), 1600x1000 at 30 fps, region 0,0 |
| Terminal capture | `ffmpeg -f gdigrab -i title=RL Demo Terminal`, classic console, 30 fps |

The browser was driven through the real dashboard with a dedicated temporary
Chrome profile (`%TEMP%\rl-demo-profile`), loopback API only. No cookies or
personal profile were used. The terminal segment is a real PowerShell session
running the same command a human would run.

## Exact production commands

```powershell
# 1. Host API and dashboard (loopback only)
.\.venv\Scripts\python.exe scripts\rl.py serve --port 8000
cd ui; npm.cmd run build
cd ..; .\.venv\Scripts\python.exe -m http.server 5173 --bind 127.0.0.1 --directory ui/dist

# 2. Narration, SRT, cards, matrix chart
.\.venv\Scripts\python.exe scripts\rl_demo.py voice
.\.venv\Scripts\python.exe scripts\rl_demo.py cards

# 3. Terminal segment (real target-smoke; creates artifacts/media/captures/terminal_target_smoke.mp4)
.\.venv\Scripts\python.exe scripts\rl_demo.py terminal

# 4. Dashboard clips were captured with ddagrab while the UI was driven in Chrome.
#    Each scene's trim/speed is recorded in artifacts/media/manifest.json.

# 5. Compose and verify
.\.venv\Scripts\python.exe scripts\rl_demo.py compose
.\.venv\Scripts\python.exe scripts\rl_demo.py verify
```

Dashboard recording procedure (repeated per scene, real UI only):

1. Start the API and static dashboard; verify `/api/v1/health` shows
   `data_mode=live`, target `CONNECTED`.
2. Open `http://127.0.0.1:5173/#/scenarios` in the dedicated Chrome profile,
   select `fusion-crash`, choose `protected` or `unprotected`, then start the
   run. A release build of the dashboard is used (no Vite dev overlay).
3. Capture the window region with
   `ddagrab=output_idx=0:framerate=30:video_size=1600x1000:offset_x=0:offset_y=0`
   piped through `hwdownload,format=bgra`, H.264 CRF 16.
4. After the run, open `#/reports/<run_id>`, click Reload once on the run page
   if it still shows the start-time integrity snapshot, then record the report,
   timeline, graph and diagnosis.
5. Never record the desktop: verify each clip's first/last frames. A screen
   capture of the full desktop was deliberately discarded during production
   because it contained unrelated windows; it is not used.

## Verification actually run

```
ffprobe -v error -show_entries format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels -of json artifacts/media/out/resiliencelab-demo.mp4
# duration=170.900, h264 1920x1080 30/1, aac 48000 Hz 1 ch
```

Ten stills were extracted at 5%-95% of the timeline and inspected for labels,
captions and private data. Additional stills at 42, 50, 60, 80, 100, 116, 132,
148, 160 and 168 s were inspected. The final video has no window-title bars
from other applications, no username, no guest IP, no token and no personal
path. The Chrome address bar shows only `127.0.0.1:5173` and public run IDs.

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
- [ ] Re-check the frame at 0:42 (terminal) and every dashboard clip for a
      leaked username, IP, token or unrelated window.
- [ ] Decide whether the P1 card's "earlier accepted build" note is acceptable
      for the target audience, or replace it after a working P1 rerun.
- [ ] Choose the repository licence and complete the publication approval
      before uploading anywhere. Nothing in this directory is published.

## Known limitations of this recording

- The dashboard run page needed a manual Reload to replace a stale
  start-time `INCOMPLETE EVIDENCE` snapshot with `INTEGRITY COMPLETE`. The video
  shows the reloaded state; the underlying API integrity was already complete.
- A fresh `cpu-load` and `sensor-fault` rerun on the final-matrix build failed
  with `GATEWAY_ERROR` before any event. The P1 card therefore quotes the
  earlier accepted live build and says so.
- The C01 report shows host verdict `PASS` with a `FAIL` on the protected-only
  valid-output assertion and an explicit advisory banner; the narration says
  "advisory comparison, not protected acceptance".
- The recording is a VMware guest; the video repeats that it is not a hardware
  real-time guarantee.
