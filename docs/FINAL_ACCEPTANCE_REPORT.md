# Final acceptance report (G3.4)

Date: 2026-12-06 (UTC). All results are from commands that were run; unrun items say NOT_RUN. VM and QEMU timings are not hardware real-time results.

## Frozen identity

| Item | Value |
| --- | --- |
| Tested source | Committed `HEAD` `f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b`; the build manifest records that `source_revision` and all 29 source hashes match the committed tree. `scripts/rl_provenance.py` reports `git_sha` = `head_sha` = `f41d9cf1...` and no program-code change since the tested commit. |
| Build | `20261206T153409Z-9498a1a7` (QNX 8.0, `gcc_ntox86_64`, GCC 12.2.0), 15 release files |
| Final matrix | `20261206T153820Z-20b12e7f`, manifest SHA-256 `42e1d6e15e22f782fc7274ba65debf567be465a374b099a553d4b83219ffc377` |
| Build diff from `20261206T134007Z-6ce91bd9` | Only `rl-fusion`: `dc911cb32153162bf4188274bd8755753cbe78a4db9a865f8c31fc610a18e715` versus `b423ceb08d81f13ef2a9c9abcba5a901009a371aecada92f8f5fd52206c1c9e0`. `target/workloads/fusion.cpp` (FIX-011) is the only source diff; the other 14 release files are byte-identical. |
| Test-time changes | Docs and the two matrix-ID constants in `scripts/rl_release.py` / `scripts/rl_package.py` were updated after the matrix; no target or host program code changed after the build. |
| Historic evidence | Previous final matrix `20261206T134658Z-6b7c7edc` (build `20261206T134007Z-6ce91bd9`, source `7457a45c` with FIX-010 uncommitted, tested tree `2e5876b6`), `20261206T160300Z-a3b00233` (build `20261206T095529Z-f60ac6a6`) and `20261205T170231Z-b4ac436f` are kept unchanged and labelled superseded history. |

### Source revision of the final build

The manifest's `source_revision` is the tested commit itself: `f41d9cf10e0e927ef2d651b019a359dc9fdf6a7b`. `git status --short` was empty before the build. The provenance verifier re-hashed the 15 release files, the 74 matrix manifest entries and the 22 raw live logs, and found no difference between the tested and committed program code. The earlier build's manifest-parent explanation (`7457a45c` versus tested `2e5876b6`) is now historical.

## Gate summary

| Gate | Result | Basis |
| --- | --- | --- |
| G0 to G3 | PASS (historical) | Original evidence rehashed: 74 entries, 22 raw logs re-verified PASS |
| G3.1 defects | PASS | FIX-001 to FIX-011 closed with live evidence where stated in `docs/STATUS.md` and the defect register; FIX-011 is new |
| G3.2 P1 | PASS with blocks | `docs/P1_ACCEPTANCE_REPORT.md`: P1-01, 02, 03 (optional, privileged), 05, 06, 07, 08, 09 PASS; P1-04 see the HAM section of `docs/P1_ACCEPTANCE_REPORT.md` |
| G3.3 P2 | PASS with blocks | `docs/P2_ACCEPTANCE_REPORT.md`: P2-01 (rule-based and opt-in LLM), 02 (optional, privileged), 03, 04 PASS at the stated level |
| QA-01 regression | PASS | scripts 106 tests (69 subtests), host 443, UI 26, release-check 11/11 automated |
| QA-02 final matrix | PASS | 24 entries, 22 live runs on build `20261206T153409Z-9498a1a7`; source `f41d9cf1...` |
| QA-03 evidence chain | PASS | `scripts/rl_provenance.py 20261206T153820Z-20b12e7f`: 22 live rows and 74 manifest hashes re-verified, 0 problems |
| QA-04 clean room | PASS (host side) | `docs/CLEANROOM_REPORT.md`: 207/207 files, host tests, UI build, SDK-only cross-build. Clean-tree `release-check` needs ignored local artifacts, as recorded |
| QA-05 security | PASS | `docs/SECURITY_REVIEW.md`: no unresolved high-risk code finding; C/C++ advisory scan NOT_RUN |
| QA-06 rules and QEMU | PASS on QEMU | VMware matrix rerun on the same committed build. QEMU: image rebuilt to a 512.56 MiB `/data`, deploy and smoke PASS; 10/10 consecutive protected C02 PASS with independent verifier verdicts (min 189.737, median 229.441, max 231.535 ms, limit 500); B01/B02/C01/D01/D02 each PASS once. No `LOW_DISK` refusal occurred. QEMU is 3-vCPU TCG software emulation, not hardware or VMware evidence. |

## Final matrix results (VMware, 2 vCPU / 2 GiB, 3 rounds)

| Case | Mode | Deadline miss rate | Valid output rate | Recovery ms |
| --- | --- | --- | --- | --- |
| B01 | protected | 0 | 1 | none |
| B02 | unprotected | 0 | 1 | none |
| C01 | unprotected | 0 | 0.201 [0.2, 0.201] | none |
| C02 | protected | 0 | 1 | 190.375 [189.513, 190.556] |
| D01 | unprotected | 0.101 | 0.916 [0.912, 0.92] | none |
| D02 | protected | 0 | 1 | none (no frozen assertion) |

All 24 entries PASS; failures/INVALIDs: none. Host CPU median 4.990% (min 0%, max 14.445%, n=253). The brackets are the cross-round min/max, not a confidence interval; the matrix reports no bootstrap CI.

## Public feature list

Allowed claims: the protected recovery path on QNX with independent verification; CPU load and sensor fault scenarios; the evidence-integrity checks (dropped telemetry, sequence gap, truncation, reorder, duplicate, corrupt record all INVALID); gateway, API restart and watchdog recovery; the overhead benchmark with its not-distinguishable result; fault dependency graph; serial batch regression; rule-based diagnostics and the opt-in DeepSeek diagnosis with checked citations; optional kernel tracing, native resource manager and HAM that need an operator-granted ability; the codelab; QEMU cross-validation as stated.

Not claimed: multi-node results, physical hardware, safety certification, hard real-time guarantees, LLM conclusions as verified truth, trace or resource-manager use without the operator grant.

## Residual risks

- Whether a VMware guest alone satisfies the rules' "(hardware or QEMU)" wording is unconfirmed; the QEMU runs reduce but do not remove that question. The fixed 3-vCPU TCG target passed protected C02 10/10 and each core row once on a rebuilt 512.56 MiB data image; the 2-vCPU configuration was not retested, and QEMU timings are software-emulation results.
- The Apache-2.0 `LICENSE` and `NOTICE` are present locally, but the owner's release authorization and public licence detection remain pending; nothing is published.
- Devpost terms restrict automated access; the final form entry may need to be manual.
- C/C++ advisory scanning and a fresh-user run of the codelab are NOT_RUN.

## Freeze statement

The QNX target bytes exercised by this matrix are the build `20261206T153409Z-9498a1a7` binaries whose SHA-256 values are in `artifacts/build/20261206T153409Z-9498a1a7/manifest.json`. The same 15 files were deployed to VMware and QEMU. Any later change to `target/` or the host verifier requires a new build, deploy, smoke and matrix run. The previous matrices and their frozen identities are retained as history and are not mixed with these numbers.

The FIX-011 change is confined to `target/workloads/fusion.cpp`; no threshold, experiment, preset, protected-mode assertion or verifier rule changed. The 14 other release files are identical to build `20261206T134007Z-6ce91bd9`, so the matrix result isolates the Fusion teardown fix from contract, gateway, supervisor, control and workload behaviour.
