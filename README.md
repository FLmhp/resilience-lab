# ResilienceLab

ResilienceLab is a crash-first testbed for QNX 8.0 that measures what happens to a
periodic control loop when its data source dies or its IPC slows down. It runs
project-owned simulated workloads on a real QNX guest, injects an allowlisted
fault, and verifies the raw event chain on the host. The protected policy keeps a
valid, degraded output by falling back locally and restarting the failed service;
the unprotected comparison does neither.

**Status: submitted to Devpost on 2026-12-07. The repository is public at
<https://github.com/FLmhp/resilience-lab> under Apache-2.0, release `v1.0.1`,
and the current demo is `https://youtu.be/kdrzzoQC0I4`.** The final verified tree is formal matrix
`20261206T153820Z-20b12e7f` (build `20261206T153409Z-9498a1a7`; the manifest
records `source_revision` `f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b` and all 29
hashed sources match that committed tree, including the FIX-011 Fusion teardown
fix): all 24
entries PASS, 22 of them live QNX runs. G0–G3 passed earlier on the same
project-owned VMware QNX 8.0.0 x86_64 guest. See
[current status](docs/STATUS.md), the
[P1](docs/P1_ACCEPTANCE_REPORT.md) and [P2](docs/P2_ACCEPTANCE_REPORT.md)
acceptance reports, and [known limitations](#known-limitations).

## Problem

A real-time control loop is only as good as its weakest input. When the process
that publishes sensor data crashes, or its reply arrives after the deadline, a
naive loop either blocks, publishes stale data, or silently misses deadlines.
"Restart it" is not enough: the supervisor must own the process, detect the real
exit, restart it with a new generation, prove that the consumer switched to that
generation, and keep the output defined throughout.

This repository implements that path end to end and records enough raw evidence
to tell a real recovery from a plausible-looking story.

## Features and status

Status words are used exactly as in the acceptance reports: **PASS** means
accepted with real evidence at the stated level, **HOST_VERIFIED** means host
tests and stored real logs only, and **BLOCKED/DEFERRED** means the environment
cannot support it or it was not implemented. Timings are VM measurements, not
hardware real-time results.

| Feature | Status | Evidence and scope |
| --- | --- | --- |
| Crash/delay recovery core (P0) | **PASS, LIVE_QNX** | Final matrix `20261206T153820Z-20b12e7f`; protected crash and delay cases recover locally. |
| Bounded CPU load (P1-01) | **PASS, LIVE_QNX** | Host API/CLI path, protected run `b153dd85-402a-4cc0-9671-eceb14305162`: 0 deadline misses, latency p95 1,151 us, jitter p99 1,311 us, recovery 30.021 ms, 2,649 events, measured load 44.605%. The 50% duty-cycled `SCHED_OTHER` load did not separate protected from unprotected behaviour; no separation is claimed. |
| Sensor fault injection (P1-02) | **PASS, LIVE_QNX** | Host API/CLI path, protected run `321b7429-2220-40c3-bb27-691235ba6bc6`: 0 misses, degraded rate 0.157, recovery 19.605 ms, 0 required drops, 2,645 events; Control reports `stale_timestamp`. |
| Fault causality graph (P1-05) | **PASS, HOST_VERIFIED** | Rule-assisted graph over stored v1 events and reports; every node and edge cites event IDs. No separate live-QNX run of the graph exists. |
| Batch regression (P1-06) | **PASS, HOST_VERIFIED** | Serial batches, thresholds and aggregation are host-tested. A batch driven against the live guest is `NOT_RUN`. |
| Observability overhead (P1-07) | **PASS, LIVE_QNX** | 40 runs, 8 per configuration; all 40 had 0 misses and 100% valid output, and every 95% bootstrap interval includes zero. No overhead or improvement is claimed. |
| Dashboard (P1-08) | **PASS** | Host UI against the real REST/SSE API and real stored data. Screenshots used an offline target; no live run was driven through the UI in that check. |
| QNX codelab (P1-09) | **PASS, LIVE_QNX** | `ping` 5/5, `bench` 200 cycles with 0 misses, `stall` timed out and recovered, `kill` returned `EBADF` then `ENOENT`. A fresh-checkout run by a different person is `NOT_RUN`. |
| Rule-based diagnostics (P2-01) | **PASS, HOST_VERIFIED** | Deterministic rule-based output citing raw evidence. It is the default and sends nothing to an external service. |
| LLM diagnostics (P2-01b) | **PASS, LIVE_LLM (opt-in)** | Optional real DeepSeek integration, off by default (needs `RL_LLM_DIAGNOSTICS=1` and a key). Output is labelled `llm` with model, tokens and prompt hash, shown beside the rule-based result, and every cited event ID is checked against the run: on three real runs (C02 protected, C01 unprotected, D01) 58 citations verified and 0 unknown. Advisory only; it has no control or fault-injection access. The rule-based result stays the default. Details: [docs/DIAGNOSTICS.md](docs/DIAGNOSTICS.md). |
| Multi-target architecture (P2-03) | **PASS, HOST_VERIFIED** | Registry and per-target state; single node only. A second QNX VM and multi-node results are `NOT_RUN`. |
| Hardware portability (P2-04) | **PASS, preparation only** | Abstracted transport/sensor seams and recorded prerequisites. No physical hardware was tested. |
| Kernel tracing (P1-03) | **PASS, LIVE_QNX (optional)** | Live on the guest (session `20261206T172625Z-e86f15ec`, build `20261206T153409Z-9498a1a7`, 2026-12-07) with an operator-granted trace ability: 75 s capture of the instrumented kernel during a protected C02 run, 1,389,790 events (582,133 scheduler, 182,346 IPC kernel calls), 0 dropped, parsed on the host with the SDK `traceprinter`. A separate 60 s capture proves dropped-event detection (4,850 dropped). Optional, advisory, not part of the default matrix; kernel trace and application events stay separate and no clock-identity join is claimed. |
| HAM integration (P1-04) | **PASS, LIVE_QNX (optional, root)** | HAM (optional QNX add-on package 0.0.2) was installed into the host SDP and run on the guest in one bounded root session: HAM restarted its own fixed probe 604 us after death (HAM log) and `rl-ham` measured 739 us; the supervisor-owned C02 run restarted Fusion 103,738 us after exit including a 100 ms backoff. These measure different things and are not a benchmark. One-owner guards keep HAM and the supervisor from restarting the same process. Receipt `artifacts/baseline/p0-g3/20261206T181053Z-8238f0b9/p1-04-ham-live.json`. |
| Native resource manager (P2-02) | **PASS, LIVE_QNX (optional)** | Live on the guest with an operator-granted path-space ability: real `resmgr_attach`/`iofunc` server, character nodes `/dev/resiliencelab/sensor0` (0644) and `sensor0.ctl` (0600); stat, read, devctl, stale freeze, expiry, anomaly and out-of-range rejection 9/9 PASS; SIGTERM and SIGKILL both remove the node. Optional; without the grant it still exits 20 `pathspace_denied`. |
| QEMU target (QA-06) | **PASS (3 vCPU TCG, 512 MiB data)** | The same final build was deployed to the 3-vCPU, 1 GiB QEMU guest after rebuilding `/data` to 512.56 MiB: deploy (15 files) and smoke (P00-P07) passed; 10/10 consecutive protected C02 attempts passed with independent verifier verdicts (recovery median 229.441 ms against the 500 ms limit); B01/B02/C01/D01/D02 each passed once. The earlier 1-of-3 result was the FIX-011 Fusion teardown-heartbeat defect, not TCG nondeterminism, and is retained as pre-fix history. QEMU timings are neither matrix evidence nor hardware results. See [docs/QEMU_TARGET.md](docs/QEMU_TARGET.md). |

### What the core implements

The following mechanisms are exercised by the live P0 path above.

- **Native message passing with timeouts.** `target/common/ipc.hpp` arms
  `TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY, ...)`
  immediately before each `MsgSend`, requires the full fixed-width reply, and
  distinguishes `ETIMEDOUT` from a late `MsgReply` that returns `ESRCH`.
- **Explicit channel ownership.** Business channels are created with
  `ChannelCreate(_NTO_CHF_DISCONNECT)` and intentionally without
  `_NTO_CHF_UNBLOCK`, registered with `name_attach`/`dispatch_create_channel`,
  and destroyed through the matching `name_detach`/`dispatch_destroy` ownership
  path.
- **A supervisor that owns only its own children.** `target/supervisor/main.cpp`
  uses `posix_spawn` + `waitpid` on registered PIDs, a 50 ms heartbeat, a 100 ms
  restart backoff, a three-restart budget, and a 60 s local watchdog. There is
  no arbitrary PID, command or shell interface.
- **Local fallback with an explicit state.** `target/workloads/fallback.hpp` is a
  pure function returning `speed_mm_s = 0`, `DEGRADED`, `output_valid = true`.
  Control emits `NORMAL` only for a structurally valid, current-generation
  sample within the 60 ms age bound; otherwise the period ends in `DEGRADED`
  (protected) or `UNAVAILABLE` (unprotected).
- **Generation handoff.** After a restart the supervisor registers the new
  Fusion PID/generation with Sensor and Control; the non-critical discovery
  thread opens the new endpoint, validates `ConnectServerInfo` against the
  registered PID, and only then swaps the bounded SPSC handoff consumed by the
  critical loop.
- **Bounded telemetry.** `target/common/telemetry.hpp` gives each source a
  fixed 8192-record SPSC ring, encodes fixed-width records to v1 NDJSON on a
  non-critical thread, caps a run at 50 MiB, and records drops instead of
  blocking a cycle.
- **Independent host verification.** `host/resiliencelab/evidence.py` re-checks
  sequences, required sources, ordering, fault timing and recovery, and returns
  `INVALID` instead of inventing missing events.
- **A contract-first interface.** Frozen v1 JSON Schemas, Pydantic models and a
  native validator share a 73-case v1 fixture, a 36-case P1 fixture and one canonical config hash
  (`schemas/`, `host/resiliencelab/contracts.py`, `target/common/contracts.cpp`).

## Architecture

```mermaid
flowchart LR
  subgraph HOST["Windows host (native)"]
    CLI["rl.ps1 / rl.py<br/>allowlisted runner"]
    API["FastAPI REST + SSE<br/>127.0.0.1:8000"]
    WEB["React dashboard<br/>127.0.0.1:5173"]
    EVID["Evidence verifier<br/>events.ndjson -> verdict"]
  end

  subgraph GUEST["QNX 8.0 x86_64 guest<br/>2 vCPU / 2048 MiB VMware VM"]
    GW["rl-gateway<br/>127.0.0.1:8765"]
    SUP["rl-supervisor<br/>spawn + waitpid + watchdog"]
    SEN["rl-sensor<br/>10 ms"]
    FUS["rl-fusion<br/>20 ms"]
    CTL["rl-control<br/>10 ms deadline"]
  end

  CLI -->|"pinned SSH / SFTP<br/>build + deploy"| SUP
  CLI -->|"SSH tunnel"| GW
  GW -->|"fixed 6 operations<br/>token on stdin"| SUP
  SUP -->|"posix_spawn + generation"| SEN
  SUP --> FUS
  SUP --> CTL
  CTL <-->|"MsgSend/MsgReply<br/>3 ms SEND/REPLY timeout"| FUS
  SEN -->|"publication"| FUS
  FUS -->|"bounded SPSC + NDJSON"| SUP
  SUP -.->|"pinned SCP download"| EVID
  EVID --> API
  API --> WEB
```

The gateway, supervisor and workloads are native QNX processes. The host only
orchestrates over the pinned SSH/SFTP path and verifies downloaded evidence; it
is never in the control loop, so a host or dashboard failure cannot change the
local recovery.

## Build for QNX 8.0

The verified target is QNX 8.0.0 x86_64 (`gcc_ntox86_64`), cross-built with the
QNX Software Development Platform 8.0 toolchain. The recorded builds used SDK
GCC 12.2.0, and SDK acceptance linked both C and C++17 programs successfully.
`.\scripts\rl.ps1 target-build` writes the fixed binary set and build manifest
under `artifacts/build/<build-id>/`; `target-deploy` rechecks the manifest and
remote SHA-256 values over the pinned SFTP path and refuses an unverified build.

The live evidence in this README comes from the project-owned VMware
Workstation QNX 8.0.0 x86_64 guest (2 vCPU, 2048 MiB). A separate QEMU (TCG) target
ran the same final build at 3 vCPU / 1 GiB on a rebuilt 512.56 MiB `/data`:
deploy, smoke, 10/10 protected C02 attempts and each core row once. The earlier
one-in-three C02 result was the FIX-011 Fusion teardown-heartbeat defect, not
TCG flakiness; it and the earlier 64 MiB image series are retained as
history. QEMU results are cross-validation only and are not part of the
matrix. See [docs/QEMU_TARGET.md](docs/QEMU_TARGET.md). The QNX SDP, guest images, VMware
products and local QEMU artifacts are not redistributed.

## Quickstart (Windows)

Requirements are listed below. Commands are PowerShell from the repository
root and were verified on native Windows 11 with the project `.venv`. First
create `.env.local` from `.env.example` and set `QNX_SDP_PATH`,
`QNX_ENV_SCRIPT` and `QNX_VM_DIR`; leave `QNX_SSH_USER` empty until the guest
console confirms the account. See [docs/quickstart.md](docs/quickstart.md) for
the SDK initialization and pinned SSH trust boundary.

```powershell
# 1. Host + SDK discovery (creates artifacts/env/<session>/doctor.json)
.\scripts\rl.ps1 doctor

# 2. Cross-build the allowlisted QNX programs, then deploy with hash checks
.\scripts\rl.ps1 target-build
.\scripts\rl.ps1 target-deploy

# 3. Run the fixed acceptance cases (each re-checks the pinned guest and hashes)
.\scripts\rl.ps1 integration --case t02-baseline
.\scripts\rl.ps1 integration --case t03-contract
.\scripts\rl.ps1 integration --case t04-crash-protected
.\scripts\rl.ps1 integration --case t04-delay-protected
.\scripts\rl.ps1 integration --case t06-gateway
.\scripts\rl.ps1 integration --case t08-e2e

# 4. Re-run the T10 matrix (B01/B02/C01/C02/D01/D02 x 3, then N01/E01-E05)
.\scripts\rl.ps1 matrix --rounds 3

# 5. Host REST/SSE API and local checks
.\scripts\rl.ps1 serve
.\scripts\rl.ps1 host-test
.\scripts\rl.ps1 ui-test
.\scripts\rl.ps1 release-check
```

`release-check` is read-only: it audits the public tree, the README result table,
the formal matrix manifest and the dependency locks, and lists human-only
submission items separately. It never publishes anything.

Exit codes: `0` PASS/completed, `1` verdict FAIL, `2` INVALID/ERROR/ABORTED or a
failed check, `3` BLOCKED (missing SDK, target unavailable, low guest disk),
`64` invalid arguments.

Host-only experiments can also be driven directly:

```powershell
.\scripts\rl.ps1 run --config experiments/fusion-crash.yaml --mode protected
.\scripts\rl.ps1 compare --config experiments/fusion-delay.yaml --rounds 3
.\scripts\rl.ps1 report --run-id <uuid> --format html
.\scripts\rl.ps1 replay --run-id <uuid>
```

A replay is labelled `data_mode=replay` and never contacts QNX. The dashboard
shows that label persistently, along with OFFLINE/FAIL/INVALID states.

## Measured results

Formal T10 matrix `20261206T153820Z-20b12e7f`, build
`20261206T153409Z-9498a1a7`. The manifest records `source_revision`
`f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b`; all 29 hashed sources match that
committed tree, which includes the FIX-011 Fusion teardown fix (see
`docs/STATUS.md`). Three rounds per core case. Environment: VMware QNX 8.0.0 guest, 2 vCPU / 2048 MiB, no
nested virtualization, SCHED_FIFO priority 10, Windows 11 AMD64 host, host CPU
median 4.990% (min 0%, max 14.445%, n=253 2 s samples). Values are median
`[min, max]`; `null` means no stable recovery was observed and is never filled
with `0`. "Dropped" is the frozen `telemetry.required_dropped` metric. All 24
matrix entries passed: 18 core runs, N01, and E01 to E05. 22 are live QNX runs;
E01 and E03 are host-side checks with no run of their own.

<!-- release-check:results:start -->
| Case | Mode | Deadline miss rate | Valid output rate | Recovery ms | Dropped |
| --- | --- | --- | --- | --- | --- |
| B01 | protected | 0 [0, 0] | 1 [1, 1] | null | 0 [0, 0] |
| B02 | unprotected (advisory) | 0 [0, 0] | 1 [1, 1] | null | 0 [0, 0] |
| C01 | unprotected (advisory) | 0 [0, 0] | 0.201 [0.2, 0.201] | null | 0 [0, 0] |
| C02 | protected | 0 [0, 0] | 1 [1, 1] | 190.375 [189.513, 190.556] | 0 [0, 0] |
| D01 | unprotected (advisory) | 0.101 [0.101, 0.101] | 0.916 [0.912, 0.92] | null | 0 [0, 0] |
| D02 | protected | 0 [0, 0] | 1 [1, 1] | null | 0 [0, 0] |
<!-- release-check:results:end -->

How to read this table:

- **B01/B02** are fault-free baseline runs. Both modes meet every applicable
  deadline; there is nothing to recover, so recovery is `null`.
- **C01/C02** apply a real `process_crash` to the registered Fusion process at
  +4.0 s. C02 (protected) restarts Fusion, hands off generation 2 and returns to
  normal output with a 190.375 ms median recovery against the frozen 500 ms
  target. C01 (unprotected) never restarts and its valid-output rate is about 0.2.
- **D01/D02** apply a real 30 ms `ipc_delay` for 1000 ms. D02 (protected)
  degrades to the fallback and returns to valid output. D01 (unprotected) has a
  10.1% deadline-miss rate because the 30 ms delay exceeds the 10 ms period and
  it neither times out early nor degrades.
- **Unprotected rows are advisory.** C01, D01 and the unprotected part of B02
  are the frozen naive comparison. Their protected-only assertions are reported
  as advisory by the v1 contract; these rows are not protected acceptance and
  their numbers are not averaged into the protected results.
- **D02 recovery is `null`** because the frozen delay preset has no
  `recovery.duration_ms` assertion. A separately derived value of
  1028.66-1029.99 ms is reported in `docs/STATUS.md`, not as a substituted
  measurement.
- **This is a VMware guest, not physical hardware.** The numbers are not a
  hardware real-time guarantee. Host load is recorded; a loaded-host baseline
  rerun reached 1193/1200 cycles with 7 misses, still within the 1% target.

Raw evidence for every row is local under
`artifacts/matrix/20261206T153820Z-20b12e7f/` (`SUMMARY.md`, `matrix.json`,
`MANIFEST.sha256`, `runs/*/events.ndjson`) and is intentionally not committed.
The previous final matrix `20261206T134658Z-6b7c7edc` (build
`20261206T134007Z-6ce91bd9`, tested tree `2e5876b6`; C02 median 189.956 ms) is
superseded history and kept unchanged. The earlier matrix
`20261206T160300Z-a3b00233` (build `20261206T095529Z-f60ac6a6`, source
`050f6e3fb257d434736b09ed5fdef642c40db9b6`; C02 median 190.063 ms) and
`20261205T170231Z-b4ac436f` (build `20261205T163017Z-994fa6c8`, source revision
`UNBORN`; C02 median 190.144 ms) are also unchanged history.
`release-check` verifies the manifest hashes and the README table against
`SUMMARY.md` when that bundle is present. Failures and INVALIDs are retained;
no row was replaced by a rerun. See [docs/STATUS.md](docs/STATUS.md) for run
IDs, commands and the parent gate reviews.

## Safety boundaries

- Only project-owned simulated workloads (`virtual_sdv`) run on the guest.
  There is no physical actuator or production system.
- Faults are allowlisted and default off: `null`, `process_crash` (Fusion only)
  and `ipc_delay` (Fusion only, bounded to 30 ms and a short window). Injection
  requires an explicit experiment mode and a matching run/generation.
- There is no arbitrary PID, command, path or endpoint interface. The
  supervisor signals only children it spawned; the gateway exposes six fixed
  operations over a loopback tunnel.
- Recovery is local. The UI, host API and host connectivity are outside the
  recovery path; killing the gateway or tunnel does not stop the local
  supervisor and Control loop.
- The runner refuses to reuse an unverified build, rechecks remote SHA-256, and
  never deletes guest files without explicit approval.
- Packaging is allowlisted: fixed build inputs, fixed deploy file set, no
  global installs, no host security changes, no administrator execution.

## Known limitations

- **Privileged optional features:** kernel tracing, the native resource
  manager and HAM are supported optional features that work only when an
  operator grants the trace or path-space ability (HAM needs a privileged
  launch) to the project binary for a bounded run. Without it they report
  Unsupported or Disabled with the real reason. None of them is part of the
  default matrix.
- **QEMU:** on a 3-vCPU TCG guest with a rebuilt 512.56 MiB `/data`, the final
  build passed deploy, smoke, 10/10 consecutive protected C02 attempts and each
  core row once (B01/B02/C01/D01/D02), all with independent verifier verdicts.
  The earlier one-PASS-in-three C02 result was the FIX-011 Fusion
  teardown-heartbeat defect, not TCG flakiness; those runs are retained as
  pre-fix history. No QEMU result is claimed for the 2-vCPU configuration, and
  the full three-round matrix was not repeated on QEMU.
- **Targets:** the multi-target architecture is single-node only; a second QNX
  VM and multi-node runs are `NOT_RUN`. No physical hardware was tested.
- **Diagnostics:** rule-based by default, nothing leaves the machine. The
  optional DeepSeek mode sends a sanitised, size-capped summary of one run to
  the provider only when explicitly enabled. Its output is advisory and can be
  wrong; citations are machine-checked, conclusions are not.
- VMware/QNX virtual timing is not a hardware real-time guarantee. Percentiles
  are never averaged; the tables use median and range.
- Unverified or partially verified, as recorded in `docs/STATUS.md`:
  multi-client SSE and rate limiting; API process restart recovery; a real
  (non-simulated) unreachable-target 503; comparisons with more than one round
  or two freshly executed sides; replay after guest run files are removed;
  `rl.ps1 serve` POST/SSE against live QNX (the e2e path uses the same server
  in-process); early-stop cancellation of the delay window; `DELAY_OVERFLOW`;
  delay windows longer than the frozen 1 s; and the native
  `TELEMETRY_DROPPED` path under real ring pressure.
- The React dashboard is verified against the real Host REST/SSE API using
  replay data and one live QNX crash run. The browser checks themselves are
  HOST_ONLY; the live run is real QNX evidence. Responsive/mobile and
  light-theme variants, multi-client SSE, API restart while streaming and a
  second live delay run were not verified. See the T09 section of
  `docs/STATUS.md`.
- Historical E05 proved local completion after gateway loss. Its stream did not
  resume; the remaining events came from the verified guest file. The historical
  receipt did not record the fresh gateway's successful status responses.
- The UI mock server (`ui/test-support/mock-host.mjs`) is HOST_ONLY test
  support. Its data is synthetic, is labelled as mock, and is never evidence.

## Requirements

| Component | Requirement |
| --- | --- |
| Host OS | Native Windows 11 x64 (no administrator rights needed) |
| QNX | Legally obtained QNX Software Development Platform 8.0, x86_64 target, `gcc_ntox86_64` |
| Virtualization | VMware Workstation with a project-owned QNX 8.0 guest (2 vCPU, 2048 MiB) |
| Python | CPython 3.12 (project `.venv`; dependencies hash-locked in `host/requirements.lock`) |
| Node.js | 20.19+ (developed on Node 26) with npm |
| Git | Git for Windows (read-only Git commands are used for audits) |

The QNX SDP, the QNX guest image and VMware products are **not** redistributed.
Obtain them under their own licences. Nothing here grants a licence to them.

## Repository layout

| Path | Contents |
| --- | --- |
| `target/` | QNX native workloads, supervisor, gateway, probes, vendored nlohmann/json |
| `host/resiliencelab/` | Host contracts, verifier, metrics, reports, orchestrator, REST/SSE API |
| `host/tests/` | Host-only pytest suite and hand-computed golden metrics |
| `schemas/` | Frozen v1 JSON Schemas (event, experiment, protocol, report) |
| `experiments/` | Frozen v1 experiment configs |
| `tests/fixtures/contract/` | Shared 73-case v1 and 36-case P1 host/native contract fixtures |
| `scripts/` | Windows runner, build/deploy/verification, matrix and release checks |
| `ui/` | Vite + React + TypeScript dashboard (host-only checks) |
| `docs/` | Status, environment, quickstart, tutorial, demo and submission docs |

## Licence

ResilienceLab is licensed under the **Apache License, Version 2.0**; see
[LICENSE](LICENSE) and [NOTICE](NOTICE). Copyright 2026 FLmhp.

The licence covers this repository only. It does not cover the QNX Software
Development Platform, QNX headers or libraries, guest images, VMware or QEMU,
which you must obtain under their own terms. Third-party components keep their
own licences; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Third-party components

| Component | Version | Licence | Source |
| --- | --- | --- | --- |
| nlohmann/json (vendored single header) | 3.11.3 | MIT | `target/vendor/nlohmann/json.hpp`, `LICENSE.MIT` |
| Python dependencies | see `host/requirements.lock` | permissive (see below) | PyPI, hash-pinned |
| npm dependencies | see `ui/package-lock.json` | permissive (see below) | npm registry, lockfile-pinned |

Python runtime dependencies: pydantic (MIT), PyYAML (MIT), pytest (MIT),
jsonschema (MIT), FastAPI (MIT), Starlette (BSD-3-Clause), uvicorn
(BSD-3-Clause), httpx (BSD-3-Clause), httpcore (BSD-3-Clause), h11 (MIT),
anyio (MIT), click (BSD-3-Clause), idna (BSD-3-Clause), certifi (MPL-2.0),
opentelemetry-api (Apache-2.0), attrs (MIT), referencing (MIT), rpds-py (MIT),
typing-extensions (PSF-2.0), packaging (Apache-2.0 or BSD-2-Clause),
Pygments (BSD-2-Clause), pluggy (MIT), iniconfig (MIT), colorama (BSD-3-Clause).
The lock file contains the full transitive set with wheel SHA-256 values.

npm top-level dependencies: react, react-dom, @testing-library/*, jsdom, vite,
vitest, @vitejs/plugin-react (MIT); yaml (ISC); typescript (Apache-2.0);
@types/react and @types/react-dom (MIT). Transitive licences are recorded in
`ui/package-lock.json` and the installed package metadata.

## Documentation

- [docs/TUTORIAL.md](docs/TUTORIAL.md) - build the QNX IPC, supervisor and
  generation-handoff path step by step.
- [docs/CODELAB.md](docs/CODELAB.md) - the self-contained native-IPC codelab
  (`ping`, `bench`, `stall`, `kill`) that was run live on the guest.
- [docs/P1_OVERHEAD_BENCHMARK.md](docs/P1_OVERHEAD_BENCHMARK.md) - the P1-07
  observability overhead benchmark, protocol and bootstrap comparison.
- [docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md) - the QA-05 source and
  configuration security review and its accepted residual risks.
- [Known limitations](#known-limitations) - what is optional, VM-only or not
  yet verified.
- [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) - the published three-minute demo
  storyboard with exact commands and live/replay labels, plus its
  [production record](docs/DEMO_PRODUCTION.md).
- [docs/SUBMISSION_CHECKLIST.md](docs/SUBMISSION_CHECKLIST.md) - Devpost and
  rules checklist with human-required items and the internal deadline.
- [docs/PUBLIC_FILE_LIST.md](docs/PUBLIC_FILE_LIST.md) - what ships and what
  stays local, and why.
- [docs/STATUS.md](docs/STATUS.md) - per-task status, commands, exit codes and
  evidence paths.
