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

## v1.0.0 package

The published `v1.0.0` package is `v1.0.0-0b3dcff`, built from the `v1.0.0` tag
commit `0b3dcff273742bedc369204cbf0d101c6509bbbd`:

| Item | Value |
| --- | --- |
| Source commit | `0b3dcff273742bedc369204cbf0d101c6509bbbd` |
| Source set | 227 public files; 57 evidence files; 22 live runs |
| `source/resilience-lab-<commit>.tar.gz` (recorded build) | 1,010,279 bytes, SHA-256 `f44ebcbb411fa60a51e161dd82516777a359522c0556ac9ef9f6a8e300d1c4db` |
| `SHA256SUMS` | 62 entries, SHA-256 `e2b583856be478664d738fcca955d50c0c13733a9a488328c607337045811c6a` |
| `BUILD_RECORD.json` | SHA-256 `bb98134d07581dda92a41e9428bbddc18bde22761e30a65a7184e9fbb614c2c1` |
| `evidence/MANIFEST.release.sha256` | SHA-256 `140a4ba318f1b9ee381eddb357cd871c2a0fc63e34e2122da851043704b61d79` |
| Offline verification | 62 files re-hashed, 57 evidence files, 22 runs re-verified, 22 verdicts matched |
| Release | https://github.com/FLmhp/resilience-lab/releases/tag/v1.0.0 |

The earlier build `artifacts/release/v1.0.0-d2812b24-final/` (223-file
allowlist) is superseded history.

## v1.0.1 package

The published `v1.0.1` package is `v1.0.1-25531f0e78e8`, built from the
`v1.0.1` tag commit `25531f0e78e8ee00ffb773f08a5a571252c063dd` against matrix
`20261206T153820Z-20b12e7f` (build `20261206T153409Z-9498a1a7`, source
`f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b`):

```powershell
$SHORT = git rev-parse --short=12 HEAD
.venv\Scripts\python.exe scripts\rl.py package --matrix 20261206T153820Z-20b12e7f --ref HEAD --tag-name v1.0.1-$SHORT
.venv\Scripts\python.exe scripts\rl.py package --verify artifacts\release\v1.0.1-$SHORT
```

| Item | Value |
| --- | --- |
| Source commit | `25531f0e78e8ee00ffb773f08a5a571252c063dd` (tag `v1.0.1`) |
| Source set | 241 public files; 61 evidence files; 22 live runs |
| `source/resilience-lab-25531f0e78e8.tar.gz` | 1,096,582 bytes, SHA-256 `999a067724936d8cad377fa6f4ab11a9f69494a43c3de95566766804f330d6ca` |
| `SHA256SUMS` | 66 entries, SHA-256 `51521323bc97fc077e84a83d4ba694eb03047f34b2305bacb21468c0cd5590d0` |
| `BUILD_RECORD.json` | SHA-256 `ed86326ede447a7b8450e7cdd7bed2afa4d5eb6ef34e2e4a9ffe9f55816d9b75` |
| `REPRODUCE.md` | SHA-256 `e85b006252b47f96adae1f97d1d8746c9a5f6ae62c916421d606520b0b9a99a2` |
| `evidence/MANIFEST.release.sha256` | SHA-256 `279ae8cf206b48773866370522e8e7891c1f39e62eaa023b17dda7deb7e56f90` |
| `resilience-lab-v1.0.1-evidence.tar.gz` | 1,521,219 bytes, SHA-256 `6fe3f3d6f9b4c35e5db70219a79232aadf052cb65738da1f510ce3db52012d18`; 62 members `evidence/<path>` sorted, uid/gid 0, mode 0644, mtime = tag commit time, gzip mtime 0 |
| Offline verification | `package --verify` exit 0: 66 files re-hashed, 61 evidence files, 22 runs re-verified, 22 verdicts matched, 0 sanitized |
| Release | https://github.com/FLmhp/resilience-lab/releases/tag/v1.0.1 (Latest; 5 assets; GitHub asset digests equal the values above) |

The shipped receipts now include `receipts/p1-03-trace-live.json`,
`receipts/p2-02-resmgr-live.json` (replacing the old BLOCKED resource-manager
receipt), `receipts/p1-04-ham-live.json`, `receipts/LLM_DIAGNOSTICS_RECEIPT.md`
and `receipts/citation-check.json`, all flat under `receipts/`.
`RELEASE_NOTES.md` is generated from the `## [Unreleased]` section of
`CHANGELOG.md` plus the final acceptance report.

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
