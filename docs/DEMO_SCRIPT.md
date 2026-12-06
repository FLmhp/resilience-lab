# Three-minute demo storyboard

Follows the official demo structure (QNX Hackathon guide section 9). Total
target: **2:50**, hard limit 3:00. Nothing in this document has been recorded
or uploaded; a human must record, narrate, review and publish it.

Label rules:

- **LIVE QNX** means the shot shows commands running against the real VMware
  QNX guest and real guest evidence. Show the VMware console or the pinned SSH
  session.
- **REPLAY** means host-only playback of stored evidence. Say "replay" on
  screen and in the narration; never present it as a new live run.
- **HOST-ONLY** means a local build/check that does not touch QNX.

## Pre-record checklist (human)

- [ ] Quiet host: close unrelated CPU-heavy programs; do not edit the frozen
      matrix or experiment files.
- [ ] Guest clean: confirm no `rl-*` process is running and `/data` has at
      least 16 MiB free. Cleanup of guest files needs explicit approval.
- [ ] One successful dry run of each live command immediately before recording;
      keep the exit codes.
- [ ] Terminal font readable at 1080p; no personal paths, usernames, IP
      addresses, keys or tokens visible in the recording.
- [ ] Do not show `.env.local`, `docs/RESILIENCELAB_AGENT_PLAN_WINDOWS.md`,
      `docs/RESILIENCELAB_ENV_SETUP_PROMPT.md`, SDK licence screens or VM
      images.
- [ ] Record the exact commands and exit codes used in the final take.
- [ ] No copyrighted music, third-party logos or unlicensed footage.

## Storyboard

### 00:00-00:20 - Problem and positioning (20 s)

**Visual:** title card, then `README.md` "Problem" and the architecture diagram.
**Narration:** "A control loop is only as good as its input. When the process
that feeds it crashes, or its reply is late, the naive loop either blocks or
publishes stale data. ResilienceLab measures the real deadline cost and proves
the protected path on QNX."

**Evidence to show:** `README.md` measured-results caption and the two build
IDs. No claim of physical hard real-time.

### 00:20-00:42 - Platform and architecture (22 s)

**Visual:** LIVE QNX. VMware console in one window, PowerShell in another.

```powershell
.\scripts\rl.ps1 doctor
```

Then show the source tree filters:

```powershell
Get-Content target/common/ipc.hpp -TotalCount 40
Select-String -Path target/common/ipc.hpp -Pattern "TimerTimeout|_NTO_TIMEOUT_SEND|_NTO_TIMEOUT_REPLY"
Select-String -Path target/supervisor/main.cpp -Pattern "waitpid|kCrashBackoffNs|kCrashMaxRestarts"
```

**Narration:** "Four native QNX programs: Sensor at 10 ms, Fusion at 20 ms,
Control with a 10 ms deadline, and a supervisor that spawns and reaps only its
own children. The wire format is fixed-width, and every RPC arms a combined
send/reply timeout immediately before `MsgSend`."

**Must be visible:** QNX prompt/`uname` or the pinned SSH host, and the real
source lines. Exit code for `doctor` should be `0`.

### 00:42-01:15 - Unprotected comparison (33 s)

**Visual:** LIVE QNX.

```powershell
.\scripts\rl.ps1 integration --case t04-crash-unprotected
```

**Narration:** "First the naive policy: a real `process_crash` kills the
registered Fusion process at four seconds. Nobody restarts it. Control keeps
waiting on the old endpoint, so its output becomes UNAVAILABLE and only about
20 percent of the run has a valid output."

**Show in the log:** `FAULT_APPLIED`, `PROCESS_EXITED` with signal 9,
`IPC_RESULT` failures/`UNAVAILABLE`, and the final host verifier result. Say that
the protected-only assertions on this comparison are advisory, not a hidden
failure.

**Do not** call the advisory assertions a PASS. The row is a measured
comparison.

### 01:15-01:55 - Protected recovery (40 s)

**Visual:** LIVE QNX.

```powershell
.\scripts\rl.ps1 integration --case t04-crash-protected
```

**Narration:** "Same fault, protected policy. The supervisor sees the real exit,
waits 100 milliseconds, spawns generation 2 and registers the new PID with
Sensor and Control. Control falls back to a defined zero-speed DEGRADED output
while the handoff happens, then requires three valid cycles from the new
generation before RECOVERY_STABLE. Recovery is local: the host is only
collecting."

**Show in the log, in time order:** `FAULT_APPLIED` -> `PROCESS_EXITED`
(generation 1) -> `FALLBACK_ENTER` -> `PROCESS_STARTED`/`RECOVERY_STARTED`
(generation 2) -> `FALLBACK_EXIT` -> `RECOVERY_STABLE`.

**Quote only real numbers** from the completed run; the formal median is
190.144 ms `[170.167, 190.427]`, n=3.

### 01:55-02:25 - Diagnostics, contract and replay (30 s)

**Visual:** HOST-ONLY / REPLAY. Open the formal bundle and replay a stored run.

```powershell
Get-Content artifacts\matrix\20261205T170231Z-b4ac436f\SUMMARY.md
.\scripts\rl.ps1 replay --run-id a937d167-7e31-4b15-ba37-014db749d5ac
```

**On-screen label:** "REPLAY - stored evidence, no QNX connection".

**Narration:** "The host verifier re-derives the verdict from raw NDJSON and
returns INVALID for missing telemetry, wrong order or a truncated file. The
formal matrix kept every failure and every invalid run; the manifest hashes are
re-checked. Replay is clearly labelled and never contacts QNX."

**Optional additional HOST-ONLY shot:**

```powershell
.\scripts\rl.ps1 release-check
```

If shown, say it is a local audit, not a QNX run.

### 02:25-02:50 - Engineering value and reproduction (25 s)

**Visual:** `README.md` quickstart, `docs/TUTORIAL.md`, limitations, and the
public file list.

**Narration:** "The repository ships the source, frozen contracts, a 73-case
shared fixture and the exact Windows commands. The limits are documented: this
is a VMware guest, not physical hardware; raw logs stay local until reviewed;
licensing and publication are pending. A new team can rebuild, inject the same
fault and compare its own numbers."

## What the human must record

- [ ] Screen recording at 1080p or higher, 30 fps, narration audible.
- [ ] One continuous take preferred; if cut, keep the command, exit code and
      result visible across the cut and do not imply a continuous run.
- [ ] If any clip is accelerated, mark the speed on screen and keep the real
      elapsed time in the narration.
- [ ] Show at least one real QNX kernel/guest identity shot (console `uname -a`
      or the VMware tab title) so the live segments are verifiable.
- [ ] Capture the final `RL_RESULT` line with run id, state and verdict.
- [ ] Blur or avoid local paths, usernames, IP addresses, tokens, host keys and
      SDK licence data.
- [ ] Export at under 3:00, verify duration, then upload to YouTube and paste
      the URL into the Devpost form.
- [ ] Keep the master file and the command/exit-code list with the submission
      evidence for at least the judging period.
- [ ] Final review: every metric on screen matches `SUMMARY.md` or
      `docs/STATUS.md`; every replay is labelled replay.

## Timing marks

| Mark | Segment | Mode |
| --- | --- | --- |
| 00:00 | Problem | card / README |
| 00:20 | Platform and architecture | LIVE QNX |
| 00:42 | Unprotected crash comparison | LIVE QNX |
| 01:15 | Protected crash recovery | LIVE QNX |
| 01:55 | Verifier, manifest and replay | HOST-ONLY / REPLAY |
| 02:25 | Value, reproduction, limits | docs |
| 02:50 | End card (repo, tutorial, licence pending) | card |
