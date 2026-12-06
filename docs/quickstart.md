# Windows setup quickstart

Use native Windows 11, a legally installed QNX SDP 8.0, and an isolated, project-owned VMware Workstation guest. These checks do not establish hard real-time guarantees on physical hardware.

1. Use CPython 3.12 to create `.venv` if it does not already exist. Do not replace an existing environment. Copy `.env.example` to `.env.local` if needed and set `QNX_SDP_PATH`, `QNX_ENV_SCRIPT`, and `QNX_VM_DIR` to local paths. Leave `QNX_SSH_USER` empty until you confirm the guest account.
2. Run the host/SDK checks from the repository root:

   ```powershell
   .\scripts\rl.ps1 doctor
   ```

   If execution policy blocks the wrapper, run `.\.venv\Scripts\python.exe scripts/rl.py doctor` instead. Exit `0` verifies host and SDK discovery, not compiler licensing, SSH, or G0. Keep the printed session ID for subsequent acceptance evidence.
3. Use only the isolated project guest. Confirm NAT or host-only networking before powering on a new image. In the VMware console, verify QNX 8.0.x, `x86_64`, the guest IP and account, and the SSH host public-key fingerprint. Configure `qnx-target` locally to reach that guest without proxies or forwarding. Compare the first SSH fingerprint prompt against the console before accepting it. Never disable strict host-key checking.

   If the connection fails with `Corrupted MAC on input`, set `Ciphers aes256-ctr` and `MACs hmac-sha2-256-etm@openssh.com` in the `Host qnx-target` block only. Keep strict host-key checking, and use a dedicated client public key authorized for the verified non-root account.
4. Continue from the first blocked step in [STATUS.md](STATUS.md). After the pinned SSH/SCP round trip has produced a local target receipt, use the same evidence session ID for the native checks:

   ```powershell
   .\scripts\rl.ps1 target-build --session $session
   .\scripts\rl.ps1 target-deploy --session $session
   .\scripts\rl.ps1 target-smoke --session $session
   ```

   Set `$session` to the ID printed by `doctor`. Stop at the first nonzero command and check its log. For the direct Python entrypoint, replace `.\scripts\rl.ps1` with `.\.venv\Scripts\python.exe scripts/rl.py`. Do not bypass the receipt or reuse an old build after a failed build.

## No-fault baseline

After `target-smoke` passes on the current release, run the fixed 12-second workload:

```powershell
.\scripts\rl.ps1 integration --case t02-baseline --session $session
```

The runner rechecks the pinned guest and release hashes, verifies the QNX name service and native IPC timeout, then starts Sensor, Fusion, and Control. This case does not inject faults. Check `integration-t02-baseline.json` in the session directory for the build and run IDs, actual exits, cycle counts, and links to the raw logs.

The opt-in `integration --case t02-watchdog` diagnostic holds the three registered workloads at their startup barrier. The integration succeeds only after the unchanged 60-second native watchdog fires and the Supervisor has reaped all three children. The expected Supervisor exit is `2`; the runner records it and returns `0` only if cleanup is verified. This is not an ordinary experiment or a timing benchmark.

Local evidence is written under `artifacts/env/`. Keep it private until reviewed and do not publish the SDK, guest images, credentials, or private paths.

## Host orchestration, API and reports (T08)

The host CLI must use the project `.venv` and the same pinned target receipt:

```powershell
.\scripts\rl.ps1 run --config experiments/fusion-crash.yaml --mode protected
.\scripts\rl.ps1 run --config experiments/fusion-delay.yaml --timeout-seconds 2
.\scripts\rl.ps1 compare --config experiments/fusion-crash.yaml --rounds 3
.\scripts\rl.ps1 report --run-id <uuid> --format html
.\scripts\rl.ps1 replay --run-id <uuid>
.\scripts\rl.ps1 serve
```

Exit codes: `0` completed + PASS, `1` verdict FAIL, `2` INVALID/ERROR/ABORTED, `3` BLOCKED/low disk/target unavailable, `64` bad arguments. Every run prints a final `RL_RESULT <json>` line with the run id, state, verdict, relative report paths, config hash, build id and source revision. Run evidence lives in `artifacts/runs/<uuid>/` (`events.ndjson`, `events.raw.ndjson` when downloaded and SHA-verified, `config.json`, `report.json`, `report.html`, `run.json`). Comparisons live in `artifacts/comparisons/<comparison_id>/comparison.json`.

`serve` binds only `127.0.0.1:8000` (CORS only for the dev UI on port 5173). The frozen routes are `/api/v1/health`, `/scenarios`, `/runs`, `/runs/{id}`, `/runs/{id}/stop`, `/runs/{id}/events`, `/runs/{id}/stream` (SSE with `Last-Event-ID`), `/runs/{id}/report?format=json|html`, `/comparisons`, and `/comparisons/{id}`. Errors always use `{"error":{"code","message","retryable"}}`. `/health` and every run expose `data_mode` (`live` or `replay`); a replay never contacts QNX.

The runner checks free space on the filesystem holding the guest release. Deployment needs space for the verified payload plus a 2 MiB reserve; the fixed live presets need 4 MiB. A failed preflight returns `BLOCKED` before starting the workload. No guest data is removed to satisfy the reserve. `docs/openapi.json` is generated from the FastAPI app and checked by `host-test`.

When moving to a separate guest disk, first mount it and create the project subdirectory with the existing account's write access. Back up the local pinned target receipt and deployment pointer before changing the receipt's `workdir`. Set the receipt's optional `data_device` to the exact mounted QNX partition shown by `df -k` for the new project directory. With that pin, deployment and experiment checks refuse to proceed if the mount disappears rather than writing into the parent filesystem. Keep the old guest runs and deploy fresh to the new volume.

Full end-to-end acceptance uses `.\scripts\rl.ps1 integration --case t08-e2e`; it needs at least 10 MiB free for its live runs.

### Inspect and archive guest runs

```powershell
.\scripts\rl.ps1 target-storage
.\scripts\rl.ps1 target-storage --release <build-id>
.\scripts\rl.ps1 target-storage --release <build-id> --run <run-id> --archive
.\scripts\rl.ps1 target-storage --release <build-id> --run <run-id>
```

The default inspects the current pinned deployment. Use a recorded build ID
to select an older release, and repeat `--run` for specific UUIDs. Archival is
opt-in, requires stopped project workloads, and verifies two pinned copies
before writing `artifacts/archive/<build-id>/runs/`. An explicit read-only
run check can list cleanup candidates only after verifying an inactive
release's archive against the guest. Any reclaimed-space figure is a
projection; the runner never deletes guest evidence.

## T10 live matrix (G3 evidence)

After G2, a fresh `target-deploy` and an explicitly quiet host, run the fixed matrix:

```powershell
.\scripts\rl.ps1 matrix --rounds 1 --pilot
.\scripts\rl.ps1 matrix --rounds 3
```

The PILOT bundle is labelled and excluded from G3 statistics. The formal command runs B01/B02/C01/C02/D01/D02 in that order for every round, then N01 and E01–E05 once, with a 5 s rest between rounds. It records the frozen parameters document's SHA-256, checks that no project process remains before the next run, and stops below the 8 MiB free-space floor. The historical T10 matrix used an operator-approved deletion step; the current runner retains guest run files. Size the guest budget for all requested runs, not just one. Evidence, raw per-round metrics, median/range, `SUMMARY.md` and `MANIFEST.sha256` are written under `artifacts/matrix/<matrix-id>/`. A FAIL or INVALID is retained; it is never replaced by a rerun.

## Dashboard (T09)

The dashboard in `ui/` uses the Host REST/SSE API and never computes a verdict. Its checks are local and labelled `HOST_ONLY`:

```powershell
.\scripts\rl.ps1 ui-test
```

This runs `npm ci` only when `ui/node_modules` is missing, then `npm run typecheck`, `npm test` and `npm run build`; each step and exit code is recorded under `artifacts/env/<session>/`. Exit `0` means all steps passed; this is not QNX acceptance evidence.

To run the dashboard against the real Host API:

```powershell
.\scripts\rl.ps1 serve
```

then, in a second terminal:

```powershell
cd ui
npm run dev
```

Open `http://127.0.0.1:5173`. The UI defaults to `http://127.0.0.1:8000`; the API enables CORS only for the two port-5173 loopback origins. Stored runs show `LIVE` or `REPLAY` from the host's `data_mode`; if the API stops, the page shows `OFFLINE` and labels retained data `STALE`, never live. The `ui/test-support/mock-host.mjs` server exists only for local UI tests and its synthetic data is not QNX evidence. Real-data verification screenshots are in `artifacts/ui-shots/real-*.png`.
