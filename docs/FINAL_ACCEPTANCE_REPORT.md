# Final acceptance report (G3.4)

Date: 2026-12-06. All results are from commands that were run; unrun items say NOT_RUN. VM and QEMU timings are not hardware real-time results.

## Frozen identity

| Item | Value |
| --- | --- |
| Tested source | Working tree whose manifest `source_revision` is `7457a45c91da5b7833070e17037cfa8904ba03cb`, with the FIX-010 changes uncommitted at test time; all 29 manifest source hashes match commit `2e5876b6` (see the subsection below). |
| Build | `20261206T134007Z-6ce91bd9` (QNX 8.0, `gcc_ntox86_64`, GCC 12.2.0) |
| Final matrix | `20261206T134658Z-6b7c7edc`, manifest SHA-256 `3622e5a066416ef220ab885689eb4bf84828732ff77d2b543b07d288be5739f2` |
| Test-time changes | `target/common/contracts.cpp`, `target/common/contracts.hpp`, `target/contracts/main.cpp`, `tests/fixtures/contract/p1.ndjson`; `host/resiliencelab/orchestrator.py` and two host test files; `scripts/rl_build.py`, `scripts/rl_target.py`, `scripts/rl_release.py`, `scripts/rl_package.py`; documentation. The matrix exercised the new target and host binaries; a later commit does not change the tested bytes. |
| Historic evidence | Previous final matrix `20261206T160300Z-a3b00233` (build `20261206T095529Z-f60ac6a6`, source `050f6e3fb257d434736b09ed5fdef642c40db9b6`) and the older `20261205T170231Z-b4ac436f` are kept unchanged and labelled as superseded history. |

### Source revision of the final build

The build manifest's `source_revision` field says `7457a45c91da5b7833070e17037cfa8904ba03cb`, the parent of the commit that contains the FIX-010 change. That is honest but not the tested code: build `20261206T134007Z-6ce91bd9` was produced from a working tree with the FIX-010 change uncommitted. The lead re-hashed all 29 sources recorded in the manifest against commit `2e5876b6` and every SHA-256 matched (LF or CRLF form). The tested code is therefore exactly commit `2e5876b6`; `7457a45c` is only the commit recorded in the manifest at build time.

## Gate summary

| Gate | Result | Basis |
| --- | --- | --- |
| G0 to G3 | PASS (historical) | Original evidence rehashed: 74 entries, 22 raw logs re-verified PASS |
| G3.1 defects | PASS | FIX-001 to FIX-009 closed with live QNX evidence where stated in `docs/STATUS.md` and the defect register |
| G3.2 P1 | PASS with blocks | `docs/P1_ACCEPTANCE_REPORT.md`: P1-01, 02, 05, 06, 07, 08, 09 PASS; P1-03 BLOCKED; P1-04 BLOCKED/DEFERRED |
| G3.3 P2 | PASS with blocks | `docs/P2_ACCEPTANCE_REPORT.md`: P2-01, 03, 04 PASS at the stated level; P2-02 BLOCKED |
| QA-01 regression | PASS | scripts 104 tests, host 443, UI 26, release-check 11/11 automated |
| QA-02 final matrix | PASS | 24 entries, 22 live runs on build `20261206T134007Z-6ce91bd9`; tested working tree listed above |
| QA-03 evidence chain | PASS | `scripts/rl_provenance.py`: 22 raw logs re-hashed and independently re-verified PASS |
| QA-04 clean room | PASS (host side) | `docs/CLEANROOM_REPORT.md`: 207/207 files, host tests, UI build, SDK-only cross-build. Clean-tree `release-check` needs ignored local artifacts, as recorded |
| QA-05 security | PASS | `docs/SECURITY_REVIEW.md`: no unresolved high-risk code finding; C/C++ advisory scan NOT_RUN |
| QA-06 rules and QEMU | PASS on the fixed QEMU build | The earlier 1-of-3 C02 result was a target teardown-ordering defect, not TCG flakiness. On QEMU-only build `20261206T150730Z-cbea4525` (only `rl-fusion` changed), deploy `20261206T150752Z-f71c5d16` and smoke `20261206T150808Z-2d6ff174` PASS; 10 of 10 consecutive protected C02 runs PASS with independent verifier verdicts (runs `3730a29f`, `00d8aa87`, `be1f7d7e`, `73378bfd`, `3c615c19`, `c176ed1a`, `393acec9`, `9bc52799`, `07ee9afb`, `d11e27e5`; recovery n=10, min 189.828, median 229.4135, max 248.209 ms, limit 500). The six core rows B01/B02/C01/C02/D01/D02 passed once each on QEMU. The VMware matrix was not rerun and remains build `20261206T134007Z-6ce91bd9`. QEMU is 3-vCPU TCG software emulation, not hardware or VMware timing |

## Final matrix results (VMware, 2 vCPU / 2 GiB, 3 rounds)

| Case | Mode | Deadline miss rate | Valid output rate | Recovery ms |
| --- | --- | --- | --- | --- |
| B01 | protected | 0 | 1 | none |
| B02 | unprotected | 0 | 1 | none |
| C01 | unprotected | 0 | 0.201 [0.201, 0.201] | none |
| C02 | protected | 0 | 1 | 189.956 [189.36, 190.306] |
| D01 | unprotected | 0.101 | 0.915 [0.914, 0.919] | none |
| D02 | protected | 0 | 1 | none (no frozen assertion) |

## Public feature list

Allowed claims: the protected recovery path on QNX with independent verification; CPU load and sensor fault scenarios; the evidence-integrity checks (dropped telemetry, sequence gap, truncation, reorder, duplicate, corrupt record all INVALID); gateway, API restart and watchdog recovery; the overhead benchmark with its not-distinguishable result; fault dependency graph; serial batch regression; rule-based diagnostics (no LLM); the codelab; QEMU cross-validation as stated.

Not claimed: kernel tracing, HAM, a working native resource manager, multi-node results, physical hardware, safety certification, hard real-time guarantees, LLM output.

## Residual risks

- Whether a VMware guest alone satisfies the rules' "(hardware or QEMU)" wording is unconfirmed; the QEMU runs reduce but do not remove that question. The fixed 3-vCPU TCG target passed protected C02 10/10 and each core row once, but the 2-vCPU configuration was not retested and QEMU timings are software-emulation results, not hardware or VMware results.
- The Apache-2.0 `LICENSE` and `NOTICE` are present locally, but the owner's release authorization and public licence detection remain pending; nothing is published.
- Devpost terms restrict automated access; the final form entry may need to be manual.
- C/C++ advisory scanning and a fresh-user run of the codelab are NOT_RUN.

## Freeze statement

The QNX target bytes exercised by this matrix are the build `20261206T134007Z-6ce91bd9` binaries whose SHA-256 values are in `artifacts/build/20261206T134007Z-6ce91bd9/manifest.json`; the FIX-010 source changes were uncommitted at test time. Any later change to `target/` or the host verifier requires a new build, deploy, smoke and matrix run. The previous matrix and its frozen identity are retained as history and are not mixed with these numbers.

The previous report's note about dashboard commit `c4cca69` (Target Timeline markers) is historical: that commit is part of the tree now tested, and the matrix still exercises the target and host, not UI layout. The FIX-010 build changed `rl-gateway`, `rl-contract-check` and the new `contract-p1.ndjson`; the Supervisor, sensor, fusion, control and `rl-cpuload` hashes are identical to build `20261206T095529Z-f60ac6a6`.

Post-matrix QEMU change (stated deviation): the QEMU teardown-heartbeat fix changed `target/workloads/fusion.cpp` after the VMware matrix was frozen, producing QEMU build `20261206T150730Z-cbea4525`. Only `rl-fusion` differs from the matrix build `20261206T134007Z-6ce91bd9`; the QEMU build was deployed, smoke-tested and stress-tested on QEMU as reported above, but the VMware matrix, VMware deployment and VMware evidence were not rerun and remain at `20261206T134007Z-6ce91bd9`. The QEMU build is therefore not identical to the VMware matrix build, and no QEMU timing is mixed into the matrix numbers.
