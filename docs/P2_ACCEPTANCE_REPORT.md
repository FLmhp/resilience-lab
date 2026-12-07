# P2 acceptance report (G3.3)

Status words follow `docs/P1_ACCEPTANCE_REPORT.md`. Every P2 feature is optional and off by default. The P0 and P1 paths do not depend on any of them.

| ID | Feature | Status | Level | Evidence |
| --- | --- | --- | --- | --- |
| P2-01 | Evidence-grounded diagnostics | PASS (rule-based default; opt-in DeepSeek LLM) | HOST_VERIFIED | `host/resiliencelab/diagnostics.py` cites event IDs and raw evidence, reports uncertainty and treats log text as data. The default output is labelled deterministic rule-based and sends nothing to an external service. The opt-in DeepSeek diagnosis (P2-01b) is advisory, off by default, and sends only a sanitised, size-capped summary of one run when enabled; on three real runs 58 cited event IDs verified with 0 unknown. The stored verdict remains authoritative. |
| P2-02 | QNX resource manager | PASS (optional) | LIVE_QNX | Real `resmgr_attach`/`iofunc` code in `target/resmgr/`, cross-built in isolation from `target/resmgr.mk` (exit 0, 47,848 bytes, SHA-256 `50fa5362…`). Session `20261206T172625Z-e86f15ec`, 2026-12-07: an approved one-shot launcher granted only `PROCMGR_AID_PATHSPACE` to a `qnxuser` child; `/dev/resiliencelab/sensor0` was a real character node (0644, uid 1000), control node 0600, directory 0755. Real `stat`, `--read 3`, `--query` devctl and all bounded faults/expiry passed 9/9 (`scripts/target/resmgr_session.sh`, exit 0); `SIGTERM` produced `RESMGR_STOP reason=signal:sigterm … exit=0`; `SIGKILL` removed the node with no survivor. No plain-file fallback. The unprivileged start still exits 20 with `pathspace_denied`. `docs/RESOURCE_MANAGER.md`, `artifacts/baseline/p0-g3/20261206T172625Z-e86f15ec/p2-02-resmgr-live.json`. |
| P2-03 | Multi-target architecture | PASS (single node) | HOST_VERIFIED | Target registry, per-target state and streams, single-target compatibility. A second independent QNX VM was not started (16 GB host). Multi-node results are NOT_RUN. `docs/MULTI_TARGET.md`. |
| P2-04 | Hardware portability | PASS (preparation only) | Documentation and seams | Transport and sensor backends are abstracted and prerequisites recorded. No physical hardware was tested; no safety certification or hard real-time guarantee is claimed. `docs/HARDWARE_PORTABILITY.md`. |

## Entries for the public feature list

Allowed: P2-01 (as "rule-based diagnostics by default; opt-in DeepSeek
diagnosis, advisory and off by default"), P2-02 (as "optional
native resource manager, live-validated in one bounded session with a
transient pathspace grant; not part of the default build"), P2-03 (as
"architecture; single node tested"), P2-04 (as "portability notes").
Not allowed: multi-node results, hardware results, and any claim that the
resource manager runs without the described ability grant.

## Core regressions

Host tests: 401 passed. Scripts tests: 93 passed. Default build, deploy and `target-smoke` passed after the optional resource-manager build (sessions `20261206T094129Z-3485dda0`, `...94149Z-1543401b`, `...94156Z-6f30d6a9`, all exit 0). The final matrix rerun is part of QA-02.
