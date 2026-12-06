# P2 acceptance report (G3.3)

Status words follow `docs/P1_ACCEPTANCE_REPORT.md`. Every P2 feature is optional and off by default. The P0 and P1 paths do not depend on any of them.

| ID | Feature | Status | Level | Evidence |
| --- | --- | --- | --- | --- |
| P2-01 | Evidence-grounded diagnostics | PASS (rule-based only) | HOST_VERIFIED | `host/resiliencelab/diagnostics.py` cites event IDs and raw evidence, reports uncertainty and treats log text as data. Output is labelled deterministic rule-based. **No LLM is integrated; no model credential was used and nothing is sent to an external service.** |
| P2-02 | QNX resource manager | BLOCKED | Guest probe | Real `resmgr_attach`/`iofunc` code in `target/resmgr/` cross-compiles with the SDK (opt-in `RL_BUILD_RESMGR=1`). On the guest it exits 20 with `RESMGR_UNAVAILABLE reason=pathspace_denied errno=1`. The unprivileged account cannot register `/dev/resiliencelab`. Read, query and fault expiry are NOT_RUN. No plain-file fallback exists. Session `20261206T094101Z-25740472`, `artifacts/baseline/p0-g3/p2-02-resmgr-live.json`. Granting the privilege needs the owner's approval. |
| P2-03 | Multi-target architecture | PASS (single node) | HOST_VERIFIED | Target registry, per-target state and streams, single-target compatibility. A second independent QNX VM was not started (16 GB host). Multi-node results are NOT_RUN. `docs/MULTI_TARGET.md`. |
| P2-04 | Hardware portability | PASS (preparation only) | Documentation and seams | Transport and sensor backends are abstracted and prerequisites recorded. No physical hardware was tested; no safety certification or hard real-time guarantee is claimed. `docs/HARDWARE_PORTABILITY.md`. |

## Entries for the public feature list

Allowed: P2-01 (as "rule-based diagnostics, no LLM"), P2-03 (as "architecture; single node tested"), P2-04 (as "portability notes").
Not allowed: native resource manager (BLOCKED), multi-node results, hardware results.

## Core regressions

Host tests: 401 passed. Scripts tests: 93 passed. Default build, deploy and `target-smoke` passed after the optional resource-manager build (sessions `20261206T094129Z-3485dda0`, `...94149Z-1543401b`, `...94156Z-6f30d6a9`, all exit 0). The final matrix rerun is part of QA-02.
