# Reproducibility

This page starts from a clean public checkout and ends with independently
verified evidence. It separates what runs on Windows alone from what requires
a licensed QNX SDP and a QNX 8.0 x86_64 guest.

Placeholders:

- `<SDP>`: the local QNX SDP 8.0 installation directory;
- `<guest-ip>`: the isolated QNX guest address;
- `<session>`: the evidence session id printed by the runner.

Never commit `.env.local`, the SDK, VM images, credentials, raw logs or local
receipts.

## 0. Requirements

| Component | Requirement |
| --- | --- |
| Host OS | Native Windows 11 x64; no administrator rights required |
| Python | CPython 3.12 in the project `.venv`; dependencies are hash-locked for CPython 3.12 Windows x86-64 |
| Node.js | 20.19+ with npm (the recorded development host used Node 26) |
| Git | Git for Windows for read-only audits |
| QNX SDK | Legally obtained QNX SDP 8.0 with the x86_64 target and `gcc_ntox86_64` |
| Virtualization | VMware Workstation with an isolated, project-owned QNX 8.0 x86_64 guest |

The lock file is platform-specific. `host/requirements.lock` pins wheels and
SHA-256 hashes for CPython 3.12 on Windows x86-64; a different Python or
platform is not covered by that lock.

## 1. Clean checkout and local configuration

Start from the public file set. It is enumerated in
[`docs/PUBLIC_FILE_LIST.md`](PUBLIC_FILE_LIST.md); `artifacts/`, `.venv/`,
`ui/node_modules/`, SDKs and VM images are not public.

Create the local environment file from the template:

```powershell
Copy-Item .env.example .env.local
```

Set these values locally:

| Variable | Meaning |
| --- | --- |
| `QNX_SDP_PATH` | `<SDP>` |
| `QNX_ENV_SCRIPT` | The SDK initialization batch file inside `<SDP>` |
| `QNX_VM_DIR` | Directory containing the project-owned VMware guest |
| `QNX_SSH_HOST` | Local SSH alias, default `qnx-target` |
| `QNX_SSH_USER` | The non-root guest account confirmed in the VM console |
| `QNX_TARGET_WORKDIR` | Project work directory on the guest, default `resiliencelab` |

Leave `QNX_SSH_USER` empty until the VM console confirms the account. The
first SSH trust decision is a human action: compare the fingerprint shown by
the guest console with the first SSH prompt, then pin it locally. The
repository does not contain a host key, a private key or a target receipt.

Create the virtual environment and install the exact lock:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: -r host/requirements.lock
```

Do not replace an existing working `.venv`; do not install unpinned versions
to work around a failure.

## 2. Host tests only (no VM, HOST_ONLY)

The host suite exercises contracts, metrics, reports, the verifier, the
orchestrator, the API, batches, causality and diagnostics. It uses synthetic
fixtures and does not contact QNX.

```powershell
.\scripts\rl.ps1 host-test
```

Equivalent direct command:

```powershell
.\.venv\Scripts\python.exe -m pytest -c host/pyproject.toml host/tests -q
```

Exit `0` is PASS. The session evidence is written under
`artifacts/env/<session>/` and is labelled `HOST_ONLY`.

The runner-script tests are separate and need `scripts/` on the import path:

```powershell
$env:PYTHONPATH = "scripts"
.\.venv\Scripts\python.exe -m pytest scripts/tests -q
```

These tests use synthetic receipts and logs. They do not reach a guest.

## 3. UI checks only (no VM, HOST_ONLY)

```powershell
.\scripts\rl.ps1 ui-test
```

The runner executes `npm ci` only when `ui/node_modules` is missing, then
`npm run typecheck`, `npm test` and `npm run build` in order. It records each
step and exit code under `artifacts/env/<session>/`.

Manual equivalent:

```powershell
Set-Location ui
npm ci
npm run typecheck
npm test
npm run build
Set-Location ..
```

Exit `0` for all steps is PASS. This is HOST_ONLY evidence. The mock server
`ui/test-support/mock-host.mjs` is synthetic test support and is never QNX
evidence.

## 4. Host/SDK discovery

```powershell
.\scripts\rl.ps1 doctor
```

Exit `0` means host discovery and SDK discovery passed. It does not prove
compiler licensing, SSH reachability or a gate. Keep the printed session id.
The command reads `.env.local`; it does not print credentials.

If execution policy blocks the wrapper, use the project interpreter directly:

```powershell
.\.venv\Scripts\python.exe scripts/rl.py doctor
```

## 5. Target cross-build

The SDK must be initialized in the same process as each compiler command.
`rl.py target-build` handles that through `scripts/qnx-env.cmd` and rejects a
build whose inputs changed or whose artifacts are not QNX x86_64 ELF64.

```powershell
.\scripts\rl.ps1 target-build --session <session>
```

The build consumes the fixed source set in `scripts/rl_build.py`, links the
workloads, supervisor, gateway, contract checker and probes, runs SDK
`readelf` checks, and records a build id and source hashes under
`artifacts/build/<build-id>/`.

A build is not deployable until it has passed these checks. Do not reuse an
old build after a failed build or a source edit. An optional resource-manager
artifact can be built only with the explicit `RL_BUILD_RESMGR=1` opt-in and is
not part of the default manifest or accepted surface.

## 6. Deploy to the pinned guest

Prerequisite: the local target receipt
`artifacts/env/target-local.json` and its pinned host-key file
`artifacts/env/target-known-hosts` already exist and describe the same guest.
First-time trust establishment is the human E02/E03 setup described in
[`docs/environment.md`](environment.md); the public tree does not automate it
and must not contain the receipt values.

```powershell
.\scripts\rl.ps1 target-deploy --session <session>
```

Deployment:

- re-audits the receipt, VMX identity, pinned host key and SSH alias;
- recomputes the remote target endpoint and fixed SSH options;
- refuses a stale, missing or already deployed build;
- creates an exclusive release directory;
- uploads the fixed file set and verifies remote SHA-256;
- requires space for the verified payload plus a 2 MiB reserve.

Exit `0` writes the deployment receipt and pointer. Exit `3` is BLOCKED
(missing SDK, target unavailable, low guest space, identity mismatch). Do not
delete guest evidence or bypass the reserve to force a deploy.

## 7. Live QNX run

### 7.1 Acceptance cases

After a successful deploy, the fixed cases re-check the pinned guest and
release hashes:

```powershell
.\scripts\rl.ps1 target-smoke --session <session>
.\scripts\rl.ps1 integration --case t02-baseline --session <session>
.\scripts\rl.ps1 integration --case t03-contract --session <session>
.\scripts\rl.ps1 integration --case t04-crash-protected --session <session>
.\scripts\rl.ps1 integration --case t04-delay-protected --session <session>
.\scripts\rl.ps1 integration --case t06-gateway --session <session>
.\scripts\rl.ps1 integration --case t08-e2e --session <session>
```

- `t02-baseline` performs the native name-service and timeout preflight, then
  a fault-free 12 s, 1,200-cycle run.
- `t03-contract` runs the native 109-case contract fixtures (73 v1 + 36 P1).
- `t04-*` injects the fixed crash or delay and verifies the raw event chain.
- `t06-gateway` exercises the token-authenticated gateway over the tunnel.
- `t08-e2e` runs the host CLI/API path against the live target.

Every process exit code is retained; a failure is not replaced by a rerun.

### 7.2 One host-orchestrated experiment

With a live backend and the same receipt:

```powershell
.\scripts\rl.ps1 run --config experiments/fusion-crash.yaml --mode protected
```

The runner uses the pinned backend, prints a final `RL_RESULT <json>` line and
writes `artifacts/runs/<run-id>/`. `data_mode=live` appears in the result and
in the run view. To drive the same manager through HTTP:

```powershell
.\scripts\rl.ps1 serve --port 8000
```

Then open the dashboard (`cd ui; npm run dev`, then
`http://127.0.0.1:5173`) or use the routes in
[API_REFERENCE.md](API_REFERENCE.md). A run started this way is still a real
live run when the backend is live; a replay backend is labelled `replay` and
never contacts QNX.

### 7.3 Matrix (pre-registered)

```powershell
.\scripts\rl.ps1 matrix --rounds 1 --pilot
.\scripts\rl.ps1 matrix --rounds 3
```

The pilot is labelled and excluded from G3 statistics. The formal command
runs B01/B02/C01/C02/D01/D02 in order per round, then N01 and E01-E05 once.
The parameters are frozen in
[`docs/T10_PERFORMANCE_PARAMETERS.md`](T10_PERFORMANCE_PARAMETERS.md) and the
file's SHA-256 is recorded in the matrix environment record. The runner stops
below the 8 MiB free-space floor instead of fabricating a run.

The recorded formal matrix is `20261206T153820Z-20b12e7f` on build
`20261206T153409Z-9498a1a7`, manifest SHA-256
`42e1d6e15e22f782fc7274ba65debf567be465a374b099a553d4b83219ffc377`. Its
manifest `source_revision` is the committed `HEAD`
`f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b`, and the 29 hashed sources match
that tree. VMware guest 2 vCPU / 2048 MiB. It is
historical VMware evidence, not a hardware
real-time guarantee and not a QEMU result. The earlier bundle
`20261206T134658Z-6b7c7edc` (build `20261206T134007Z-6ce91bd9`, tested tree
`2e5876b6`) and `20261206T160300Z-a3b00233` / `20261205T170231Z-b4ac436f` are
retained as superseded history.

## 8. Independent evidence verification

### 8.1 Verify a retained run directory

For one run under `artifacts/runs/<run-id>/`:

1. Hash the raw event file and compare it with `run.json`:

```powershell
$run = "artifacts/runs/<run-id>"
$events = Join-Path $run "events.ndjson"
(Get-FileHash $events -Algorithm SHA256).Hash.ToLower()
(Get-Content (Join-Path $run "run.json") -Raw | ConvertFrom-Json).events.sha256
```

2. Hash `report.json` and compare it with the `report.sha256` value in
   `run.json`.
3. Recompute the verdict from the same files without touching the target:

```powershell
.\scripts\rl.ps1 replay --run-id <run-id>
```

`replay` reads only `events.ndjson` and `config.json`, rebuilds the report in
memory with the frozen verifier, writes `replay.json`, `replay.html` and
`replay-meta.json` beside the original, and reports:

```json
{
  "run_id": "<run-id>",
  "data_mode": "replay",
  "verdict": "PASS",
  "report_sha256": "...",
  "original_report_sha256": "...",
  "identical": true,
  "events_sha256": "..."
}
```

Exit `0` means the recomputed verdict is PASS and the report digest is
identical; `1` means a recomputed FAIL; `2` means INVALID, a mismatch or an
error. The original live files are never rewritten.

4. Optional, through the API: `GET /api/v1/runs/<run-id>/integrity` returns
   the sequence, duplicate, dropped-record, truncation and hash findings. A
   run is `COMPLETE` only when all structural checks pass.

### 8.2 Verify a retained matrix bundle

A reviewed matrix bundle keeps a `MANIFEST.sha256` with one line per file:

```text
<64 lowercase hex>  <relative path under the bundle>
```

The paths are relative to the bundle root and must not escape it. This is the
same rule enforced by `scripts/rl_release.py` `check_manifest`. Portable
Python verification:

```powershell
@'
import hashlib, pathlib, sys
root = pathlib.Path("artifacts/matrix/20261206T153820Z-20b12e7f")
bad = 0
for line in (root / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines():
    if not line.strip():
        continue
    digest, rel = line.split("  ", 1)
    target = (root / rel).resolve()
    if root.resolve() not in target.parents:
        print("ESCAPES BUNDLE:", rel)
        bad += 1
        continue
    actual = hashlib.sha256(target.read_bytes()).hexdigest()
    if actual != digest:
        print("MISMATCH:", rel)
        bad += 1
print("manifest entries verified" if not bad else f"{bad} problem(s)")
sys.exit(1 if bad else 0)
'@ | .\.venv\Scripts\python.exe -
```

The recorded bundle is `artifacts/matrix/20261206T153820Z-20b12e7f/` and is
intentionally not committed. If it is absent, this verification is `NOT_RUN`,
not PASS. The same applies to any other local evidence path.

### 8.3 Verify the public release checks

```powershell
.\scripts\rl.ps1 release-check --session <session>
```

`release-check` is read-only. It audits the public file list, private strings,
credential patterns, required documents, the README result table against
`SUMMARY.md`, the matrix manifest, both lock files, the licence state, STATUS
gates and ignored local documents. It never publishes or commits.

On a clean public copy, three checks are expected to report a local-evidence
problem rather than a product failure:

- `public-file-list` only covers the files present in the checkout; new
  public docs must be added to the list by the release owner;
- `matrix-manifest` needs the local retained matrix bundle;
- `ignored-local-docs` expects the two internal documents to exist locally and
  to be gitignored.

Do not edit retained evidence or the manifest to make these pass.

## 9. What needs a licensed SDP and a QNX 8.0 guest

Everything in sections 5-7 needs all of the following:

- A lawfully licensed QNX SDP 8.0 installation with the x86_64 target,
  `gcc_ntox86_64`, `make`, `mkqnximage`, SDK OpenSSL and the target libraries.
- A lawfully obtained QNX 8.0 x86_64 guest running under VMware Workstation.
  The recorded environment is 2 vCPU / 2048 MiB, no nested virtualization.
- A non-root guest account, a pinned host key and a local target receipt. The
  first pin and account confirmation are human actions and are not in the
  repository.
- A writable guest project directory with enough free space. Deployment needs
  the payload plus 2 MiB; the fixed live presets need 4 MiB; the matrix stops
  below 8 MiB free.
- SDK initialization in the same process as the compiler. A shell that
  inherits stale SDK variables is not sufficient.

The SDK, VM images and VMware products are not redistributed. Nothing in this
repository grants a licence to them.

## 10. What is NOT_RUN, optional or not claimed

Optional features need an operator-granted ability for a bounded run; none is
part of the default matrix.

- **VMware only.** The live evidence is a VMware QNX 8.0.0 x86_64 guest.
- **QEMU: PASS on the final build, not matrix evidence.** Image build, boot,
  sshd transport, authenticated SSH, deploy and smoke passed on the separate
  3-vCPU / 1 GiB QEMU target with a rebuilt 512.56 MiB `/data`. Ten consecutive
  protected C02 attempts passed with independent verifier verdicts (median
  229.441 ms, limit 500), and B01/B02/C01/D01/D02 each passed once. The earlier
  one-PASS-in-three result was the FIX-011 Fusion teardown-heartbeat defect, not
  TCG flakiness; those runs and the 64 MiB image series are retained as history.
  The full three-round matrix is `NOT_RUN` on QEMU, and no QEMU run is used as
  live matrix evidence. See [`docs/QEMU_TARGET.md`](QEMU_TARGET.md).
- **Physical hardware: NOT_RUN.** No board was purchased, booted, deployed to
  or measured. See [`docs/HARDWARE_PORTABILITY.md`](HARDWARE_PORTABILITY.md).
- **Kernel tracing: LIVE_QNX, optional.** With an operator-granted
  `PROCMGR_AID_TRACE` launch, a bounded 75 s capture recorded 1,389,790 parsed
  events with 0 dropped. The unprivileged runner alone is still denied, and a
  kernel trace is not application event evidence. Receipt
  `artifacts/baseline/p0-g3/20261206T172625Z-e86f15ec/p1-03-trace-live.json`
  (shipped as `receipts/p1-03-trace-live.json`).
- **Native resource manager: LIVE_QNX, optional.** With an operator-granted
  `PROCMGR_AID_PATHSPACE` launch, 9/9 client checks passed and the node was
  removed on `SIGTERM` and `SIGKILL`. Receipt
  `artifacts/baseline/p0-g3/20261206T172625Z-e86f15ec/p2-02-resmgr-live.json`
  (shipped as `receipts/p2-02-resmgr-live.json`).
- **HAM: LIVE_QNX, optional and privileged.** One bounded root session
  restarted HAM's own probe 604 us after death; the supervisor path measured
  103,738 us including its 100 ms backoff. The two measure different events;
  no HAM-versus-supervisor benchmark is claimed. Receipt
  `artifacts/baseline/p0-g3/20261206T181053Z-8238f0b9/p1-04-ham-live.json`
  (shipped as `receipts/p1-04-ham-live.json`).
- **Hard real-time guarantee: none.** VMware timing is not a worst-case bound.
- **Fresh controlled telemetry overflow: NOT_RUN.** A preserved overflow run
  was reverified `INVALID`; the controlled rerun is still unrun.
- **API restart recovery, multi-client SSE, real unreachable-target 503,
  multi-round live comparisons and a second live delay run** are listed as not
  fully verified in `docs/STATUS.md`.
- **Functional-safety certification: none.** No ISO 26262, IEC 61508,
  IEC 62304 or other certification is claimed.

When a step cannot be run, record `NOT_RUN` or `BLOCKED` with the reason.
Never present host tests, fixtures, replay or a synthetic mock as live QNX
evidence.
