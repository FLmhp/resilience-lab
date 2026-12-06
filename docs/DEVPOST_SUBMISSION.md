# Devpost submission copy (saved as a Devpost DRAFT, not submitted)

Nothing here has been entered into Devpost. URL fields stay empty until the real external actions happen. The results table and measured claims come from formal matrix `20261206T153820Z-20b12e7f` (build `20261206T153409Z-9498a1a7`) on a VMware QNX 8.0 guest. The build manifest records committed `source_revision` `f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b`, and all 29 hashed sources match that tree. These are VM timings, not hardware real-time results. The separate QEMU series ran the same build on a rebuilt 512.56 MiB data image: 10/10 protected C02 plus each core row once, all with independent verifier PASS; the earlier 1-of-3 result was the FIX-011 teardown defect and is pre-fix history.

## Project title

ResilienceLab

## Tagline

A crash-first QNX 8.0 testbed that proves, with raw evidence, whether a control loop survives a failing service.

## Category

Developer Tooling & Host Tools (one category only). The project has a QNX 8.0 target part and a host verification part; the description says so.

## Inspiration

A real-time control loop is only as good as its weakest input. "Restart it" is not a recovery story until something proves that the consumer switched to the new service generation and that output stayed defined the whole time. We wanted a tool that injects a real fault into a real QNX system and checks the raw event chain independently, instead of trusting a dashboard.

## What it does

- Runs project-owned simulated workloads (sensor, fusion, control) on a QNX 8.0 guest under a supervisor.
- Injects allowlisted faults: a process crash, a 30 ms IPC delay, bounded CPU load, and sensor faults (stale timestamp, invalid status, value anomaly, delayed update).
- Compares a protected policy (local fallback plus supervised restart with generation handoff) against an unprotected one.
- Records bounded telemetry from the target and re-verifies the raw log on the host. Missing or reordered records make a run `INVALID` instead of a pass.
- Offers a dashboard with Live and Replay clearly separated, a fault dependency graph with evidence references, serial batch regression, an overhead benchmark view, and exportable reports.
- Provides rule-based diagnostics that cite event IDs, plus an opt-in DeepSeek diagnosis shown beside them. Every event ID the model cites is checked against the run, and each result is labelled with its model and token use.

Results from the final matrix (3 rounds per core case, median [min, max]):

| Case | Mode | Deadline miss rate | Valid output rate | Recovery ms |
| --- | --- | --- | --- | --- |
| B01 baseline | protected | 0 | 1 | none |
| C01 Fusion crash | unprotected | 0 | 0.201 [0.2, 0.201] | none |
| C02 Fusion crash | protected | 0 | 1 | 190.375 [189.513, 190.556] |
| D01 30 ms IPC delay | unprotected | 0.101 | 0.916 [0.912, 0.92] | none |
| D02 30 ms IPC delay | protected | 0 | 1 | none (no frozen recovery assertion) |

All 24 matrix entries passed, 22 of them live runs. The unprotected rows are the naive comparison and are advisory, not protected acceptance.

## How we built it

- **Target (C++17, QNX 8.0 x86_64):** native message passing with `TimerTimeout` armed before each `MsgSend`, channels created with `ChannelCreate(_NTO_CHF_DISCONNECT)` and registered through `name_attach`, a supervisor using `posix_spawn` and `waitpid` with a heartbeat, a restart budget and a 60 s local watchdog, a pure-function local fallback, and a bounded lock-free telemetry ring with drop accounting.
- **Host (Python 3.12, FastAPI):** an independent verifier, a gateway client over a pinned SSH host key, a run store with restart recovery, SSE streaming, causality and diagnostics modules.
- **Dashboard (React, TypeScript, ECharts):** reads the frozen REST and SSE API and never computes a verdict.
- Cross-compiled with the QNX SDP toolchain (gcc 12.2.0, `gcc_ntox86_64`).

## QNX-specific technology evidence

- `target/common/ipc.hpp`: `TimerTimeout`, `MsgSend`, `MsgReply`, `ESRCH` on late replies.
- `target/supervisor/main.cpp`: process supervision, restart backoff, watchdog.
- `target/common/telemetry.hpp`: bounded telemetry with drop accounting.
- `codelab/`: a standalone native IPC tutorial run on the guest.
- Live runs on a QNX 8.0.0 x86_64 guest; the evidence chain from commit to raw log is checked by `scripts/rl_provenance.py`.

## Challenges

- A sensor-loss test knob was first armed on a stream with almost no traffic, so nothing dropped. Moving it to the Control stream exposed that the verifier hid the drop notice behind a sequence-gap failure; both were fixed and the failed attempt is kept.
- The guest disk was only 63 MB and ran out four times. A new 8 GiB volume, pre-flight space checks and a read-only cleanup plan replaced ad hoc deletion.
- Gateway kills, API restarts and the 60 s watchdog each needed a real live run, not only unit tests.
- Kernel tracing and the resource manager were denied for the guest account, so they were first reported as blocked, and HAM was missing from the SDK. With an operator-granted, bounded ability both ran live, and HAM turned out to be an optional package that installs separately.

## Accomplishments

- A final matrix with an end-to-end chain: build ID, binary hashes, config hash, run ID, raw log, independent verdict, manifest. The build came from the committed tree `f41d9cf1`; its manifest `source_revision` is that commit and the provenance verifier found no program-code change. Only `rl-fusion` differs from the previous build (FIX-011).
- Every failure and INVALID run is retained, not replaced by a rerun.
- Overhead benchmark with 40 live runs. Every 95% interval includes zero, so the report says no difference was measured.

## What we learned

Recovery claims need generation-aware evidence. A time-ordered log is not a causal chain. Counting dropped records is part of the product, not a debugging aid.

## What's next

Make the trace, resource-manager and HAM launches a one-command operator step, extend QEMU to the full three-round matrix, and validate on physical hardware.

## Built with

QNX SDP 8.0, C++17, Python 3.12, FastAPI, React, TypeScript, ECharts, Vite, VMware Workstation, QEMU.

## Known limitations (state these on the page)

- Timings come from a VMware VM and are not a hard real-time guarantee.
- Kernel tracing, the native resource manager and HAM (an optional, deprecated QNX add-on) are optional. They work live on the guest only when an operator grants the trace or path-space ability for a bounded run, and they are not part of the default matrix. Kernel trace and application events are kept separate.
- HAM: not in the installed SDK.
- Multi-target: architecture only; no second QNX node was run.
- LLM diagnostics are opt-in, advisory and can be wrong. On three real runs every cited event ID verified, but the conclusions are not independently checked. A sanitised summary of one run goes to the provider only when enabled.
- No physical hardware was tested; no safety certification is claimed.
- QEMU: build instructions target QNX 8.0 x86_64 on VMware and QEMU. On the final committed build `20261206T153409Z-9498a1a7` and a rebuilt 512.56 MiB data image, the protected Fusion-crash case passed 10/10 consecutive attempts with independent verifier verdicts (recovery median 229.441 ms, limit 500), and B01/B02/C01/D01/D02 each passed once. The three earlier attempts on build `20261206T134007Z-6ce91bd9` gave one PASS and two `run-incomplete`; that was the FIX-011 Fusion teardown-heartbeat defect, not TCG flakiness, and those runs are retained as pre-fix history. The full formal three-round matrix was not run on QEMU, and QEMU timings are not hardware results.

## AI-use disclosure (owner must confirm the wording)

AI coding agents were used under the owner's direction to write and review code, tests and documentation, and to run build, test and QNX experiments. Every result in this submission comes from commands that were actually run, and the raw logs are kept. The default diagnostics are rule-based. The opt-in diagnosis calls the DeepSeek API with a sanitised run summary and is labelled as model output. The demo video narration is a synthetic voice made locally with the open Kokoro-82M text-to-speech model (Apache-2.0); it is not a recording or clone of a real person, and the narration script was written for this project.

## Links (fill only from real actions)

| Field | Value |
| --- | --- |
| GitHub | https://github.com/FLmhp/resilience-lab (public, Apache-2.0); release https://github.com/FLmhp/resilience-lab/releases/tag/v1.0.0 at commit `0b3dcff273742bedc369204cbf0d101c6509bbbd` |
| YouTube demo | https://youtu.be/8C4u0ioQIxo (public v2, 177.0 s, checked playable, manual English captions; the earlier cut https://youtu.be/5wkb4GwDWhM is Unlisted and superseded) |
| Tutorial | https://github.com/FLmhp/resilience-lab/blob/master/docs/CODELAB.md |
| Devpost project | draft `1334576-resiliencelab`, 4 of 5 steps done; the final Submit has not been pressed |
