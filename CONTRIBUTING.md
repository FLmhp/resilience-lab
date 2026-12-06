# Contributing

ResilienceLab is a QNX 8.0 fault-recovery experiment. Contributions are
welcome when they keep the evidence honest and the frozen contracts stable.

## Licensing and publication

- The project is licensed under the Apache License, Version 2.0 (`LICENSE`,
  `NOTICE`). By contributing you agree your contribution is under the same
  licence. Do not add licence headers to source files or change the licence.
- Do not commit `.env.local`, `artifacts/`, SDK files, VM images, credentials,
  raw logs, receipts or private paths.
- Do not publish evidence, screenshots or logs without review. `artifacts/`
  can contain guest identity and PIDs.
- Report security issues as described in [SECURITY.md](SECURITY.md), not in a
  public issue containing secrets.

## Development setup

Use native Windows 11 x64 with CPython 3.12. The QNX SDK and a QNX guest are
only needed for target and live work; host tests do not need them.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: -r host/requirements.lock
```

For UI work, install Node.js 20.19+ and npm, then:

```powershell
Set-Location ui
npm ci
Set-Location ..
```

Do not replace an existing working `.venv`, do not install unpinned
dependencies to work around a failure, and do not change host security
settings.

## Commands

### Host tests (HOST_ONLY, no VM)

```powershell
.\scripts\rl.ps1 host-test
```

or:

```powershell
.\.venv\Scripts\python.exe -m pytest -c host/pyproject.toml host/tests -q
```

### Runner-script tests (HOST_ONLY, no VM)

```powershell
$env:PYTHONPATH = "scripts"
.\.venv\Scripts\python.exe -m pytest scripts/tests -q
```

These use synthetic receipts and logs. They must never require a guest.

### UI checks (HOST_ONLY, no VM)

```powershell
.\scripts\rl.ps1 ui-test
```

or, in `ui/`: `npm run typecheck`, `npm test`, `npm run build`.

### Schema regeneration

The frozen schemas are generated from the models:

```powershell
.\.venv\Scripts\python.exe -m resiliencelab export-schemas
```

A schema diff is a contract change. Do not regenerate and commit one as a
drive-by cleanup.

### QNX target build and live checks

These need a licensed SDP, a pinned guest and a local receipt:

```powershell
.\scripts\rl.ps1 target-build
.\scripts\rl.ps1 target-deploy
.\scripts\rl.ps1 integration --case t02-baseline
```

Do not run target, deploy, integration, matrix or SSH/SCP commands against a
shared or production system. Use only the isolated project-owned guest. If you
do not have one, stop at the host tests and mark the target work `NOT_RUN`
rather than fabricating evidence.

## Evidence rules

These are release requirements, not preferences.

1. **Retained evidence is immutable.** Do not edit `events.ndjson`, reports,
   receipts, matrices, manifests, screenshots or logs after collection. If a
   run is wrong, retain it and add a new run; never replace the old one.
2. **Label the scope.** A result must be labelled `LIVE_QNX`, `REPLAY` or
   `HOST_ONLY` from the backend's actual `data_mode`. Synthetic fixtures,
   mocks, UI tests, replayed logs and host verifier tests are never
   `LIVE_QNX`.
3. **Do not repair data.** A gap, duplicate, truncation, missing terminal
   event or dropped required record makes the run `INVALID`. The verifier must
   not fill, infer or normalise it into a PASS.
4. **Record actual exit codes and relative paths.** Preserve the command's
   real exit status, the source revision and the build id. Do not present a
   piped or wrapped command as a direct exit status without saying so.
5. **Failures stay visible.** Do not delete a failing row, rerun until green
   and publish only the green one, or edit a threshold after seeing results.
6. **Keep secrets out.** Tokens, guest addresses, private paths, host keys and
   SDK contents never belong in a public file or a test fixture.
7. **No hand-written result tables.** Result tables that claim measured values
   must be generated from retained evidence, or quote a cited source with its
   label.

## Code style

### Python

- Target CPython 3.12; use `from __future__ import annotations`.
- Keep the frozen contracts in `host/resiliencelab/contracts.py` as the single
  definition. Do not re-implement a schema, hash or parser in a second place.
- Add type hints to public functions; keep docstrings short and factual.
- Prefer standard library types and `dataclass(frozen=True)` for value
  objects, as the existing modules do.
- Raise the structured `OrchestratorError` subclasses (`InvalidRequest`,
  `RunNotFound`, `RunBusy`, `TargetUnavailable`, `TargetBlocked`) instead of
  returning ad-hoc error dictionaries.
- Never build a shell command with string interpolation. Use an argument list;
  if a fixed remote value must be embedded, use the existing quoting helper.
- No network, target or time-dependent behavior in host tests. Use fixtures
  and a fake/replay backend.
- Keep comments about behavior, not a work log.

### C++ and C

- Build with the fixed `-std=gnu++17` (or `-std=gnu17` for C probes) and
  `-Wall -Wextra`; do not add a new toolchain flag without a reason.
- Keep wire structs fixed-width with `static_assert` size and offset checks.
- Do not allocate, parse JSON, open files or perform network I/O in a critical
  cycle thread. Push a fixed record to the SPSC ring instead.
- Keep every QNX call checked. Permission failures are blockers, not PASS.
- Never accept an arbitrary PID, path, endpoint, command or fault target.
  Presets are fixed in the binary.
- Signal only PIDs the process spawned; do not use `waitpid(-1)`.
- Do not add a second recovery mechanism. The supervisor is the active
  backend; HAM is unavailable on the recorded guest.

### TypeScript and React

- Keep strict type checking; `npm run typecheck` must pass.
- The browser must not compute a verdict, metric or assertion. It renders the
  API's stored result and keeps `LIVE`/`REPLAY`/`STALE` labels visible.
- Keep the test-support mock clearly labelled. Mock data is not evidence.

## Adding an experiment

An experiment is not just a YAML file: the target must know how to execute it.

1. Define the run and fault inside the frozen v1 schema. Reuse an existing
   fault type and target if possible. Do not add a field to an already frozen
   schema.
2. Add the YAML under `experiments/` with a name matching the intended
   scenario id.
3. If it is a host-selectable scenario, add it to
   `orchestrator.SCENARIO_FILES`. A file that is not in that mapping is not
   selectable by `scenario_id` and does not appear in `/scenarios`.
4. If the target must execute a new preset, update the gateway's compiled
   preset name/hash and the supervisor's fixed preset. Rebuild and redeploy;
   the gateway will reject a config whose name and canonical hash are not
   compiled in.
5. Add or update host tests for the contract, hash, assertions and mode
   transform. Use a replay/fake backend; do not make the test require a guest.
6. If the experiment belongs in a batch, add a suite entry with explicit
   `thresholds` and an `expect` class. Protected acceptance is `required`;
   unprotected observations are `advisory` or `expected_negative`.
7. Record what was actually run. If only the host path was tested, label it
   `HOST_ONLY`; if only a replay was tested, label it `REPLAY`.

Before proposing a new fault type, ask whether the existing four can express
the behaviour. A new fault type is a frozen-contract change and needs an
explicit design decision, target support and new evidence.

## Pull request / change checklist

- [ ] The change is inside the assigned scope and does not edit retained
      evidence, `LICENSE`, or unrelated code.
- [ ] Host tests pass; the exact command and result are recorded.
- [ ] UI typecheck/tests/build pass if `ui/` changed.
- [ ] A contract/schema change is deliberate and documented.
- [ ] No credential, private path, guest address, token or raw log is added.
- [ ] New claims are labelled `LIVE_QNX`, `REPLAY` or `HOST_ONLY`; unrun work
      is `NOT_RUN` or `BLOCKED`.
- [ ] New tests are deterministic, isolated and catch a consumer-visible bug,
      not an implementation detail.
- [ ] Documentation matches the code (routes, fields, commands, exit codes).
- [ ] No `TODO`, stub, fake fallback or placeholder is presented as complete.
