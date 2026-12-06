# Security and compliance review (QA-05)

Review base: commit `0199275fc44d22441940a0c8cabacf969c70ed52`. Host: native
Windows 11, project CPython 3.12.13, Node 26.14.0, npm 11.21.3, Git 2.56.1.
This was a source and configuration review, not a penetration test, fuzzing
campaign or certification. The QNX guest was not used.

The review covered the tracked/public tree, the ignored local configuration
boundary, the host REST/SSE API, the host-to-guest command builders, the QNX
gateway and supervisor authorization path, dependency metadata and the
publication/release checker. Commands below were run from the repository root
unless noted.

## Findings

| ID | Severity | Finding | Disposition |
| --- | --- | --- | --- |
| S-01 | Medium | The public release checker committed the Windows profile name and a guest-account literal inside its own private-string patterns. The file excludes itself from that scan, so the leak could not be detected by the gate. | **Fixed.** Both values are now derived at run time; regression tests added. |
| S-02 | High (release gate) | `docs/PUBLIC_FILE_LIST.md` listed 186 files while the machine-derived public set was 203. `release-check` failed `public-file-list` before any content check. | **Fixed.** The list now matches the public set exactly (207 files, including this review, the clean-room report, the new regression test and the peer-owned benchmark document); `release-check` exits `0`. |
| S-03 | Low | `ui/vite.config.ts` allowed the Vite dev server to serve any file below the repository root through `/@fs/` (`fs.allow: [".."]`). Vite's default denials cover `.env*`, `*.crt`, `*.pem` and `.git`, but not `artifacts/` or local-only docs. | **Fixed.** Scope narrowed to `../experiments`, the only directory the dashboard imports. `npm run build` and `npm test` pass. |
| S-04 | Low | The ignore policy does not match a plain `.env` file or an OpenSSH host-key file placed at the repository root. No such file exists in the current tree, and the project reads only the ignored local config plus the pinned receipt under the ignored evidence tree. | **Unresolved (outside this ticket's file scope).** Recommended: add those two patterns to `.gitignore`. |
| S-05 | Low | The project `.venv` carries pip 25.0.1, which `pip-audit --path` reports as having 12 advisory records (7 unique, fixed in 26.2). All require a malicious package index, a malicious archive or install-time module import. Pip is local installer tooling, not a shipped runtime dependency and not part of `host/requirements.lock`. | **Unresolved (environment only).** The locked project dependencies have no known advisories. Upgrade pip in the local venv when convenient. |
| S-06 | Info | The Host API has no authentication, by design. A local process can start bounded, allowlisted fault runs and read local evidence. CORS is restricted but is not authentication. | **Accepted** and documented in `SECURITY.md`; no change. |
| S-07 | Info | In a public-only checkout, `release-check` cannot pass because it requires the ignored matrix bundle and the ignored local setup documents. This is a release-gate dependency on private inputs, not a secret leak. | **Recorded** in `docs/CLEANROOM_REPORT.md`; no change to the gate semantics. |
| S-08 | Info | Git author metadata and ignored `artifacts/` are outside the file-content scan. Publishing a clone with history or raw evidence would expose identity material that the checker does not inspect. | **Owner decision**; keep evidence private and review history before publication. |

No high-risk unresolved finding remains in the reviewed source. The unresolved
items above are low-risk local-environment or policy decisions; they are listed
again at the end of this page.

## Secret, personal-data and path scan

Commands:

```powershell
rg -n -i '<host-profile-name>' . -g '!artifacts/**' -g '!.venv/**' -g '!ui/node_modules/**' -g '!ui/dist/**'
rg -n 'C:[\\/]+Users[\\/]' . -g '!artifacts/**' -g '!.venv/**' -g '!ui/node_modules/**' -g '!ui/dist/**'
rg -n -- '<private-key-header>|<cloud-token-shape>' ...
rg -n '0\.0\.0\.0' ...
```

The actual profile name is deliberately not reproduced here. The scan found it
once, in `scripts/rl_release.py` (S-01); after the fix the literal count is
zero. The only Windows-profile-path-shaped strings left are policy regexes in
`scripts/rl_release.py` and `docs/PUBLIC_FILE_LIST.md`, plus synthetic test
fixtures. The guest account literal was found only in `scripts/rl_release.py`
and is now read from the ignored local configuration at run time.

Other results:

- No private-key block, cloud/API token shape or non-loopback IPv4 literal was
  found in the public tree. The only IPv4 literal is `127.0.0.1`.
- No guest VM directory or SDK path value from the ignored local configuration
  occurs in a tracked file.
- Synthetic test data uses build-time-constructed profile strings and fixture
  account names; it does not reproduce the operator's profile path.
- `release-check` reports `PASS private-strings` and `PASS secrets` on the
  reviewed tree.

Ignore-policy probe (`git check-ignore -q` on representative paths):

| Path class | Result |
| --- | --- |
| `.env.local`, `.env.production` | ignored |
| plain `.env` | **not ignored** (S-04) |
| `artifacts/**` (runs, env, matrix, batches) | ignored |
| QNX SDK tree, VM images (`*.vmx`, `*.vmdk`, `*.vmem`, `*.nvram`) | ignored |
| `*.pem`, `*.key`, SSH private-key filenames, project key name | ignored |
| sensitive logs, `_tmp_*`, Python caches, `node_modules`, `ui/dist`, `ui/coverage` | ignored |
| local plan/setup/release documents | ignored |
| root OpenSSH host-key file name | **not ignored** (S-04) |

## Host API exposure and authorization

Verified controls:

- `host/resiliencelab/cli.py` starts uvicorn with `host="127.0.0.1"`; there is
  no interface override. `serve` exposes only `--port`.
- CORS origins are exactly `http://localhost:5173` and
  `http://127.0.0.1:5173`; credentials are disabled; methods are `GET`,
  `POST`, `OPTIONS`; headers are `Content-Type` and `Last-Event-ID`.
- Request bodies are strict Pydantic models with `extra="forbid"`. A
  cross-origin "simple" form or `text/plain` request is rejected with `422`
  because FastAPI requires a JSON content type; a JSON cross-origin request
  would require a preflight that the current CORS policy rejects.
- All run and comparison identifiers used in paths are canonical lowercase
  UUIDs. `RunPaths.file` rejects separators, empty names and dot segments.
  The evidence contract rejects absolute, drive-qualified and parent-traversing
  evidence paths. Batch identifiers are canonical UUIDs and batch files are
  plain `.json` names. Suite experiment paths are exactly
  `experiments/<allowlisted>.yaml`.
- The API has no route that accepts a command, target URL, PID or arbitrary
  filesystem path.
- Fault authorization is layered: the host resolves only the five registered
  scenario ids or a config whose canonical hash equals a frozen preset hash;
  unprotected mode is only the frozen transform of a protected preset. The
  gateway independently maps the config name and hash to a compiled preset.
  The supervisor accepts only its fixed flag values and `posix_spawn`s fixed
  executable names; there is no arbitrary PID or command interface.
- The gateway token is generated with `secrets.token_hex(32)` per session,
  written as the first stdin line, rejected from argv/environment/logs,
  compared in constant time and required before any non-`HELLO` command. The
  listener accepts only the literal `127.0.0.1:8765` argument and binds that
  address. The token is zeroed after use and redacted from sanitised text.
  Tests cover the wrong-token and no-token paths.

Accepted residual risk: an unauthenticated local API is a documented design
choice for a single trusted operator. It is not safe to bind it to a network
interface or place a proxy in front of it.

## Command injection and path traversal

- Host process execution uses argument vectors. The repository has no
  `shell=True` path, `os.system`, `popen` shell string or arbitrary command
  route in the host or runner scripts reviewed.
- SSH/SCP calls are argv lists with fixed options, pinned host-key checking,
  `BatchMode=yes`, `ProxyCommand=none`, `ProxyJump=none` and a fixed
  ed25519 host-key algorithm. The target alias, account, port and work
  directory are revalidated against the local receipt.
- The small number of receipt-derived values embedded in remote POSIX shell
  strings are single-quoted with the project's `_sh_quote`, which escapes
  embedded single quotes. The remote program names and modes are literals.
  Work directories are absolute POSIX paths validated against the configured
  project name; release directories use validated build identifiers.
- The gateway's `START_RUN`, `GET_STATUS`, `STOP_RUN` and `GET_EVENTS` handlers
  use only canonical UUID run ids, and the supervisor spawn path uses
  compiled-in executable names.
- Existing tests cover path traversal (`../`, absolute Windows paths, invalid
  UUIDs), unsafe batch/run/archive names, wrong tokens and malformed frames.

## Network and browser-debug exposure

- Host API: loopback only; no wildcard IPv4 bind address (`0[.]0[.]0[.]0`)
  occurs in the public tree.
- Gateway: literal `127.0.0.1:8765`; stdio is the alternative.
- UI dev server and preview: `127.0.0.1`, strict ports 5173 and 4173; build
  source maps are disabled. The HOST_ONLY mock server binds `127.0.0.1:8010`
  and reflects CORS only for the two dev-UI origins.
- The Vite dev-server file scope was narrowed (S-03). The dev server remains
  loopback-only; it is not a production server and is not authenticated.
- The HTML report escapes every interpolated report value and is served as an
  attachment. No CDN, remote font or analytics request was found in the UI
  source.

## Third-party licence and dependency review

Vendored code:

- `target/vendor/nlohmann/json.hpp` is nlohmann/json 3.11.3 with SPDX
  `MIT`; `target/vendor/nlohmann/LICENSE.MIT` is present and is included in
  the build-input hash set and public list. No other vendored third-party
  source was found by a copyright/SPDX scan of `target/`, `codelab/`,
  `scripts/` and `host/`. The QNX SDK, OpenSSL and VMware products are not
  redistributed.
- **NOT_RUN:** a C/C++ or QNX SDK advisory audit. No offline C/C++
  vulnerability scanner was available, and the SDK/VM are external licensed
  inputs. Only the vendored header version and licence were verified.

Python:

- `host/requirements.lock` pins 31 distributions with SHA-256 hashes and is
  installed with `--require-hashes --only-binary=:all:`.
- Every locked name/version appears in `THIRD_PARTY_NOTICES.md`, and the
  observed licence fields match the notice table. `pip-audit -r
  host/requirements.lock` reported 0 known vulnerabilities across 28
  distributions returned by its resolver; `packaging`, `setuptools` and
  `wheel` were not returned by that mode and are build tooling rather than
  runtime imports.
- The only advisory hit in the local environment was pip itself (S-05).

npm:

- The 13 top-level packages in `ui/package.json` all appear in the notice
  table with matching versions and licences (MIT, ISC, Apache-2.0).
- `npm ci` installed 161 packages from the lockfile. The installed transitive
  set contained MIT, ISC, Apache-2.0, BlueOak-1.0.0, BSD-2-Clause,
  BSD-3-Clause, MIT-0, CC-BY-4.0 and CC0-1.0 metadata; no installed package
  lacked a licence field. Fifty optional platform packages in the lockfile are
  not installed on this host. The notice correctly calls transitive licences
  unenumerated and warns that not all are MIT.
- `npm audit --json --audit-level=high` exited `0` with zero vulnerabilities
  across 211 dependencies.
- An independent OSV database check also returned no results:
  `osv-scanner scan source --lockfile <requirements-copy>` found 31 Python
  packages, and the same command on `ui/package-lock.json` found 209 npm
  packages, both with empty vulnerability results.

The project licence is Apache-2.0 (`LICENSE`, `NOTICE`), added after this review
on the owner's instruction; `release-check` now enforces both files. This review
does not claim redistribution rights for the SDK, VM images or OpenSSL.

## Commands and observed results

| Check | Result |
| --- | --- |
| `ruff check scripts/rl_release.py scripts/tests/test_release_check.py host/tests/test_diagnostics.py` | exit `0`, no issues |
| `python -m pytest scripts/tests -q` (with `PYTHONPATH=scripts`) | exit `0`, 93 passed, 63 subtests |
| `python -m pytest -c host/pyproject.toml host/tests -q` | exit `0`, 401 passed, 1 warning |
| `python scripts/rl.py release-check` | exit `0`, 11/11 automated checks PASS, 12 human-only items |
| `npm audit --json --audit-level=high` | exit `0`, 0 vulnerabilities |
| `pip-audit -r host/requirements.lock --format=json` | exit `0`, 0 vulnerabilities |
| `pip-audit --path .venv/Lib/site-packages --format=json` | exit `1`, pip 25.0.1 only (S-05) |
| `osv-scanner scan source --lockfile ...` (Python and npm locks) | exit `0`, 0 results (31 + 209 packages) |
| `npm run build` / `npm test` in `ui/` | exit `0` / exit `0`, 24 tests |

## High-risk unresolved items

None identified. The following remain explicitly unresolved and are **not**
high-risk in the reviewed threat model:

1. S-04: plain `.env` and a root OpenSSH host-key file are not covered by the
   ignore policy; no such file is present. Add the patterns when `.gitignore`
   is next edited.
2. S-05: local pip 25.0.1 advisories require a malicious package source or
   install-time module; the lock is hash-pinned and the project dependencies
   are clean. Upgrade pip in the local environment.
3. S-07: `release-check` needs the ignored matrix bundle and local setup
   documents to pass; a public-only checkout records those checks as FAIL
   rather than fabricating evidence.
4. Git history metadata and ignored raw evidence are outside this file-level
   scan. Keep evidence private and review history before publication.
