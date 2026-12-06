# Final acceptance report (G3.4)

Date: 2026-12-06. All results are from commands that were run; unrun items say NOT_RUN. VM and QEMU timings are not hardware real-time results.

## Frozen identity

| Item | Value |
| --- | --- |
| Tested source commit | `050f6e3fb257d434736b09ed5fdef642c40db9b6` |
| Build | `20261206T095529Z-f60ac6a6` (QNX 8.0, `gcc_ntox86_64`, GCC 12.2.0) |
| Final matrix | `20261206T160300Z-a3b00233`, manifest SHA-256 `3cff0561b847df1b8fd22722ac90a13a204e217ab5532d88ed8faba9b481b4d6` |
| Changes after the tested commit | `target/` and `ui/`: none (the QNX binaries and dashboard are those that were tested). `host/`: only `resiliencelab/targets.py` (+145, QEMU target capability descriptor) and its tests. `scripts/`: new `rl_qemu.py`, `rl_demo.py`, `rl_provenance.py` and small additions to `rl.py`, `rl_target.py`, `rl_release.py`. Everything else is documentation. None of these paths is on the QNX run path of the matrix; they were checked by the scripts and host test suites, not by a rerun of the matrix |
| Historic evidence | Build `20261205T163017Z-994fa6c8`, source `UNBORN`, kept unchanged and labelled as history |

## Gate summary

| Gate | Result | Basis |
| --- | --- | --- |
| G0 to G3 | PASS (historical) | Original evidence rehashed: 74 entries, 22 raw logs re-verified PASS |
| G3.1 defects | PASS | FIX-001 to FIX-009 closed with live QNX evidence where stated in `docs/STATUS.md` and the defect register |
| G3.2 P1 | PASS with blocks | `docs/P1_ACCEPTANCE_REPORT.md`: P1-01, 02, 05, 06, 07, 08, 09 PASS; P1-03 BLOCKED; P1-04 BLOCKED/DEFERRED |
| G3.3 P2 | PASS with blocks | `docs/P2_ACCEPTANCE_REPORT.md`: P2-01, 03, 04 PASS at the stated level; P2-02 BLOCKED |
| QA-01 regression | PASS | scripts 93 tests, host 402, UI 26, release-check 11/11 automated |
| QA-02 final matrix | PASS | 24 entries, 22 live runs, source is a real commit |
| QA-03 evidence chain | PASS | `scripts/rl_provenance.py`: 22 raw logs re-hashed and independently re-verified PASS |
| QA-04 clean room | PASS (host side) | `docs/CLEANROOM_REPORT.md`: 207/207 files, host tests, UI build, SDK-only cross-build. Clean-tree `release-check` needs ignored local artifacts, as recorded |
| QA-05 security | PASS | `docs/SECURITY_REVIEW.md`: no unresolved high-risk code finding; C/C++ advisory scan NOT_RUN |
| QA-06 rules and QEMU | PASS with deviation | QEMU C02 passed once at 3 vCPU and failed twice at 2 vCPU |

## Final matrix results (VMware, 2 vCPU / 2 GiB, 3 rounds)

| Case | Mode | Deadline miss rate | Valid output rate | Recovery ms |
| --- | --- | --- | --- | --- |
| B01 | protected | 0 | 1 | none |
| B02 | unprotected | 0 | 1 | none |
| C01 | unprotected | 0 | 0.201 [0.2, 0.201] | none |
| C02 | protected | 0 | 1 | 190.063 [189.698, 190.22] |
| D01 | unprotected | 0.101 | 0.921 [0.917, 0.921] | none |
| D02 | protected | 0 | 1 | none (no frozen assertion) |

## Public feature list

Allowed claims: the protected recovery path on QNX with independent verification; CPU load and sensor fault scenarios; the evidence-integrity checks (dropped telemetry, sequence gap, truncation, reorder, duplicate, corrupt record all INVALID); gateway, API restart and watchdog recovery; the overhead benchmark with its not-distinguishable result; fault dependency graph; serial batch regression; rule-based diagnostics (no LLM); the codelab; QEMU cross-validation as stated.

Not claimed: kernel tracing, HAM, a working native resource manager, multi-node results, physical hardware, safety certification, hard real-time guarantees, LLM output.

## Residual risks

- Whether a VMware guest alone satisfies the rules' "(hardware or QEMU)" wording is unconfirmed; the QEMU run reduces but does not remove that question. The QEMU C02 needed 3 vCPU.
- No licence file or copyright holder is set. The repository cannot satisfy the rules' open-source licence requirement until the owner chooses one.
- Devpost terms restrict automated access; the final form entry may need to be manual.
- C/C++ advisory scanning and a fresh-user run of the codelab are NOT_RUN.

## Freeze statement

The QNX target code (`target/`) is frozen at the tested commit; `git diff 050f6e3 HEAD -- target` is empty. The host and script additions listed above came after the matrix and are covered by tests, not by the matrix. Any later change to `target/` or the host verifier requires a new build, deploy, smoke and matrix run.

One dashboard change came after the tested commit: commit `c4cca69` fixes Target Timeline markers that extended past the left edge of the timeline (CSS and marker placement in `ui/src/components/Timeline.tsx` and `ui/src/styles.css`). It does not touch the event model, verdicts or any value shown. It was checked in a browser against the 9 stored runs that render a timeline (no element outside the timeline box), with `tsc`, 26 UI tests and the build passing. It is not covered by the matrix, which exercises the target and host, not the UI layout.
