# Clean-room dry run (QA-04)

Base revision: `0199275fc44d22441940a0c8cabacf969c70ed52`. Host: native Windows
11, CPython 3.12.13, Node 26.14.0, npm 11.21.3, Git 2.56.1. The run used a
throw-away checkout outside the repository and the host only. No QNX guest,
SSH session, deployment or fault injection was used. The QNX cross-compiler
was used solely as a host-side SDK; the resulting binaries were not deployed.

The temporary path is written as `<temp>` below. It contained no repository
files after cleanup and was deleted at the end.

## Clean tree construction

```powershell
git worktree add --detach <temp>\tree 0199275fc44d22441940a0c8cabacf969c70ed52
```

The checkout contained only tracked HEAD files. The public set was computed
with the same machine-derived rule as the release checker:

```powershell
git ls-files --cached --others --exclude-standard
```

It was compared with the fenced list in `docs/PUBLIC_FILE_LIST.md`: 207 files
in the reviewed candidate (the 203 tracked HEAD files plus four new public
files: the release checker test, both QA review records and the P1 overhead
benchmark that was already present as an untracked public document), 0
missing and 0 extra. No local-only document, artifact, venv, SDK tree, VM
image or credential file was present.

Because the working tree also contained another agent's in-progress edits to
`scripts/rl.py`, `scripts/rl_target.py` and one script test, those paths were
**not** copied. The clean tree was HEAD plus only the reviewed public files:

- `docs/PUBLIC_FILE_LIST.md`
- `docs/SECURITY_REVIEW.md`
- `docs/CLEANROOM_REPORT.md`
- `docs/P1_OVERHEAD_BENCHMARK.md` (peer-owned public document, scanned only)
- `scripts/rl_release.py`
- `scripts/tests/test_release_check.py` (new)
- `host/tests/test_diagnostics.py`
- `ui/vite.config.ts`

The executable checks (host tests, scripts tests, UI build/test, verifier and
SDK build) were run on the 204-file code set before the three review/benchmark
Markdown files were added. The final allowlist and release-check pass were
re-run on the refreshed 207-file tree; the added files are documentation only.

## Fresh Python environment

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: -r host/requirements.lock
```

Observed: `python -m venv` exit `0`; interpreter `Python 3.12.13`; pip
`25.0.1`; install exit `0`; 31 locked distributions installed from wheel
hashes. No dependency came from a mutable index state; the lock hashes were
enforced.

## Results

| Check | Exit | Result |
| --- | --- | --- |
| `pytest -c host/pyproject.toml host/tests -q` | `0` | 373 passed, 28 skipped, 1 deprecation warning |
| `PYTHONPATH=scripts pytest scripts/tests -q` | `0` | 86 passed, 63 subtests |
| `npm ci` in `ui/` | `0` | 161 packages from the lockfile |
| `npm run typecheck` | `0` | clean |
| `npm test` | `0` | 11 files, 24 tests |
| `npm run build` | `0` | 134 modules; `dist/` produced |
| `rl.py host-test` | `0` | HOST_ONLY pass; evidence written under `<temp>` only |
| `rl.py ui-test` | `0` | typecheck/test/build pass; `ci=SKIPPED` because `node_modules` existed |
| `rl.py doctor` (no private config) | `3` | E00 host PASS; E01 SDK BLOCKED, SDK commands NOT_RUN |
| `rl.py target-build --sdk-path <sdk> --env-script <sdk-batch>` | `0` | QNX build verified; no guest |
| verifier/contract suite | `0` | 192 passed, 1 skipped |
| `npm audit --json --audit-level=high` | `0` | 0 vulnerabilities |
| `pip-audit -r host/requirements.lock --format=json` | `0` | 0 known vulnerabilities (28 distributions returned) |
| `osv-scanner scan source` on public locks | `0` | 0 results (31 Python, 209 npm packages) |
| `rl.py release-check` | `2` | public checks pass; three checks require private inputs (see below) |

### Host test skips

All 28 skips are explicit `pytest.skip` calls for optional local-only evidence
that `docs/PUBLIC_FILE_LIST.md` deliberately excludes:

- 21 in `host/tests/test_diagnostics.py` (preserved live runs and receipts
  under the ignored evidence tree);
- 4 in `host/tests/test_causality.py` and 1 each in `host/tests/test_api_p1.py`,
  `host/tests/test_metrics.py` and `host/tests/test_p1_faults.py`, which already
  guarded their historical artifacts.

The diagnostics tests were a clean-room finding: on the unmodified HEAD they
raised `FileNotFoundError` and failed 21 cases in a public-only checkout. A
focused guard now skips only when the cited local artifact is absent; the same
file still runs all 23 cases in the developer tree, where the artifacts exist.
This is the only host-suite change made for the clean-room result.

### QNX build (host-side only)

The SDK path and its initialization batch are external licensed inputs, not
repository files. They were supplied explicitly and are not reproduced here:

```powershell
.venv\Scripts\python.exe scripts\rl.py target-build `
  --sdk-path <sdk-path> --env-script <sdk-init-batch>
```

Exit `0`. The build manifest recorded build id
`20261206T091152Z-35427f95`, source revision
`0199275fc44d22441940a0c8cabacf969c70ed52`, SDK GCC 12.2.0, and verified QNX
x86_64 ELF class/machine/interpreter for every required binary. The temporary
build output stayed under `<temp>\tree\artifacts`; nothing was copied back to
the repository. No QNX matrix, deployment, SSH receipt or guest process was
touched.

### Public evidence verification

The frozen contract fixture `tests/fixtures/contract/v1.ndjson`, the
host-side verifier tests and the metrics tests were run offline after package
installation:

```powershell
.venv\Scripts\python.exe -m pytest -c host/pyproject.toml `
  host/tests/test_evidence.py host/tests/test_contracts.py host/tests/test_metrics.py -q
```

Exit `0`: 192 passed, 1 skipped. These tests exercise sequence gaps,
duplicates, mixed run/boot ids, missing summaries, truncation, fault timing,
recovery assertions and the canonical config hash. No network request was made
by the verifier. A public `artifacts/` bundle does not exist by design, so
there is no retained live-evidence bundle to replay from the public tree.

### Public release check in the clean tree

```powershell
.venv\Scripts\python.exe scripts/rl.py release-check
```

Exit `2`. Passing checks: `public-file-list` (207 files),
`private-strings`, `secrets`, `required-docs`, `requirements-lock`,
`npm-lock`, `license-claim` and `status-gates`. Failing checks:

- `readme-results`: `artifacts/matrix/<matrix-id>/SUMMARY.md` is absent.
- `matrix-manifest`: the ignored matrix `MANIFEST.sha256` is absent.
- `ignored-local-docs`: the two gitignored local setup/plan documents are
  absent, as they must be in a public checkout.

These are private-input dependencies of an internal release gate, not public
files that were accidentally omitted. The same command exits `0` in the
developer tree with 11/11 automated checks. No result was fabricated for the
clean tree.

### Public path and secret scan

After the fixes, a ripgrep pass over the clean tree (excluding generated
dependency/build directories) found no host profile name, no operator
user-profile path, no private-key block, no cloud/API token shape and no guest
IP or VM/SDK path value. The only IPv4 literal is `127.0.0.1`. The release
checker independently reported `PASS private-strings` and `PASS secrets`.
Synthetic fixture strings are build-time constructed and do not reproduce the
operator's profile path.

### README Quickstart steps

- Steps requiring the project venv and host-only checks: `host-test` and
  `ui-test` both exit `0` exactly as documented.
- `doctor` without the local configuration exits `3` with SDK `NOT_RUN`; this
  is the documented BLOCKED behavior when the SDK is not configured.
- `target-build` is reachable with explicit SDK overrides and exits `0`; the
  remaining deployment/integration/matrix steps need the guest and are
  **NOT_RUN** for this dry run.
- `serve`/live `run`/`compare`/`report`/`replay` against live QNX are
  **NOT_RUN**; the host API and replay paths are covered by the host tests.

## Failure and dependency summary

| Item | Status |
| --- | --- |
| Stale `PUBLIC_FILE_LIST.md` (17 tracked files missing) | Fixed; exact match now |
| Diagnostics tests failing in a public-only checkout | Fixed with an explicit skip guard; local coverage preserved |
| `release-check` in a public-only checkout | Expected FAIL for three private-input checks; recorded, not hidden |
| `npm ci` warning about an unapproved esbuild install script | Warning only; build/test passed with the installed optional binary |
| Live QNX deployment, SSH/guest, integration and matrix | NOT_RUN by design; no guest access in this task |
| SDK licensing/authorization | SDK compiled and readelf-verified on the host; license acceptance was not exercised by this dry run |

## Cleanup

The temporary worktree was removed with `git worktree remove --force`, and the
temporary parent directory was deleted. No repository file was changed by the
clean-room run.
