# Release package and offline verification

`scripts/rl_package.py`, exposed as `scripts/rl.py package`, builds a local
release directory from a git ref and the final matrix bundle. It is additive:
it does not commit, push, upload or create a git tag.

## Build

```powershell
.venv\Scripts\python.exe scripts\rl.py package --matrix 20261206T153820Z-20b12e7f --ref HEAD --tag-name <label>
```

`--ref` defaults to `HEAD`. `--matrix` names the matrix bundle under
`artifacts/matrix/`. `--tag-name` is a directory label only; the build record
sets `tag.created` to `false`. The output directory is
`artifacts/release/<label>/`, which is already git-ignored. The command refuses
to reuse a non-empty output directory.

## Current package (superseded)

The existing local package `artifacts/release/v1.0.0-d2812b24/` is superseded
history. It was built from `HEAD` `d2812b24bcaa9b6bb988cf39619532341cbce52b`
against matrix `20261206T134658Z-6b7c7edc`:

| Item | Value |
| --- | --- |
| Command | `.venv\Scripts\python.exe scripts\rl.py package --matrix 20261206T134658Z-6b7c7edc --ref HEAD --tag-name v1.0.0-d2812b24` |
| Source set | 227 public files; 57 evidence files; 22 live runs |
| `source/resilience-lab-d2812b24bcaa.tar.gz` | 1,010,279 bytes, SHA-256 `f44ebcbb411fa60a51e161dd82516777a359522c0556ac9ef9f6a8e300d1c4db` |
| `SHA256SUMS` | 62 entries, SHA-256 `e2b583856be478664d738fcca955d50c0c13733a9a488328c607337045811c6a` |
| `BUILD_RECORD.json` | SHA-256 `bb98134d07581dda92a41e9428bbddc18bde22761e30a65a7184e9fbb614c2c1` |
| `evidence/MANIFEST.release.sha256` | SHA-256 `140a4ba318f1b9ee381eddb357cd871c2a0fc63e34e2122da851043704b61d79` |
| Offline verification | `.venv\Scripts\python.exe scripts\rl.py package --verify artifacts\release\v1.0.0-d2812b24` — exit `0`; 62 files re-hashed, 57 evidence files, 22 runs re-verified, 22 verdicts matched |

The earlier build `artifacts/release/v1.0.0-d2812b24-final/` (223-file
allowlist) is also superseded.

## Pending final package

The final package has **not** been rebuilt against the final matrix
`20261206T153820Z-20b12e7f` (build `20261206T153409Z-9498a1a7`, source
`f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b`). The matrix-ID defaults in
`scripts/rl_package.py` and `scripts/rl_release.py` now point at the final
matrix, and the documentation and test counts are updated in the working tree,
but those changes must be committed before a package can be cut from `HEAD`.
The exact rebuild command after that commit is:

```powershell
.venv\Scripts\python.exe scripts\rl.py package --matrix 20261206T153820Z-20b12e7f --ref HEAD --tag-name <label>
.venv\Scripts\python.exe scripts\rl.py package --verify artifacts\release\<label>
```

No package bytes or hashes are claimed for the final matrix until that command
runs. The package is local only; nothing was published, uploaded, tagged or
submitted.

## Output layout

| Path | Contents |
| --- | --- |
| `source/resilience-lab-<commit>.tar.gz` | Deterministic `git archive` of the ref, restricted to the public file list. |
| `evidence/` | Strict-allowlist matrix evidence with its own manifest. |
| `evidence/SUMMARY.md`, `evidence/matrix.json`, `evidence/MANIFEST.sha256` | Matrix summary, record and original manifest, copied byte-for-byte. |
| `evidence/runs/<run-id>/events.ndjson` | Raw event log for each live run. |
| `evidence/runs/<run-id>/verification.json` | The matrix row's verification result plus the record path and hash. |
| `evidence/build/manifest.json` | Build manifest for the matrix build. |
| `evidence/provenance-chain.json` | QA-03 provenance report, copied byte-for-byte. |
| `evidence/receipts/` | Key live receipts and, when present, the QEMU C02 receipt. |
| `evidence/SANITIZATION.json` | Per-file scan findings, field substitutions and both hashes. |
| `evidence/MANIFEST.release.sha256` | SHA-256 of every shipped evidence file. |
| `BUILD_RECORD.json` | Git, matrix, tool and output hash record. |
| `SHA256SUMS` | SHA-256 of every shipped file except itself. |
| `RELEASE_NOTES.md` | Generated from `CHANGELOG.md` and the final acceptance report. |
| `REPRODUCE.md` | Quickstart pointer and the offline verify command. |

The source allowlist is the intersection of the complete list in
`docs/PUBLIC_FILE_LIST.md` and the tree at the requested ref. A listed file
absent from the ref, or a tracked file missing from the list, is reported in
`BUILD_RECORD.json` under `public_file_list` and is not shipped. The archive is
checked after creation: every member must be an allowlisted file or a parent
directory, and modes must be `0644`/`0755`.

The evidence allowlist is narrower on purpose. Supervisor logs, the E03 replay
copies and the matrix run-record JSON files are not copied; their hashes remain
in the original matrix manifest. The receipt set includes the QEMU C02 result
when present; that receipt is not part of the VMware matrix and is not used as
live matrix evidence.

## Sanitisation policy

Before copying, every evidence file is scanned for these categories: Windows
profile paths, local profile names, non-loopback IPv4 addresses, host names,
guest account and host aliases, local SDK/VM paths, SSH fingerprints and key
material, private-key blocks, token or bearer fields, password assignments,
email addresses, guest home paths and non-placeholder `target.alias` fields.
Boot IDs and the project guest hostname are recorded as informational, not
private: the boot IDs are random per boot and carry no personal data.

Raw event logs are hash-bound by the matrix manifest. They are shipped
unaltered only when the scan finds no private data. If a raw log ever contained
private data, the build stops rather than silently changing a hash-bound
original.

Receipt fields that name local-only configuration are replaced by rule, never
by editing the original under `artifacts/`:

| File | Field | Replacement | Reason |
| --- | --- | --- | --- |
| `receipts/p1-03-trace-guest-check.json` | `/target/alias` | `<target-alias>` | Local SSH alias resolved from the ignored local configuration. |
| `receipts/qemu-c02.json` | `/release` | `<target-release>` | Guest release path contains a guest home directory. |

`SANITIZATION.json` records the JSON pointer, replacement, reason, original
SHA-256 and shipped SHA-256 for every substitution. A scan of the shipped copy
must still find no private category; otherwise the build fails. The original
files remain untouched under `artifacts/`.

## Offline verification

```powershell
.venv\Scripts\python.exe scripts\rl.py package --verify artifacts\release\<label>
```

The verifier reads `SHA256SUMS` and `evidence/MANIFEST.release.sha256` and
re-hashes every shipped file, rejecting path escapes and missing files. It
checks shipped raw logs against the original `evidence/MANIFEST.sha256` and
runs `host/resiliencelab/evidence.py` `verify_run` on each raw log, comparing
the computed verdict and metrics with `evidence/runs/<run-id>/verification.json`.
No guest, network or SDK is used.

Exit codes: `0` pass, `2` integrity or verdict mismatch, `3` missing or
unreadable package, `64` invalid arguments.

## Determinism

`git archive` fixes entry contents and modes; `tar.umask=0022` fixes archive
permissions; commit timestamps provide the mtimes. File lists and manifests are
sorted, JSON is written with sorted keys and LF line endings, and the package
contains no wall-clock timestamp. Rebuilding the same ref and matrix with the
same tools therefore produces the same bytes.

## Boundaries

This command builds local files only. It does not publish, upload, redistribute
the QNX SDK, VM images or QEMU images, or decide licensing. Those remain human
actions. The release notes are selected from existing public records and add no
new claims.
