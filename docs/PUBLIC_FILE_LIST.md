# Public file list

This page records what ships in the public repository and what stays local, and
why. It is also the allowlist audited by `scripts/rl.ps1 release-check`.

The public set is machine-derived, never hand-maintained: it is exactly
`git ls-files --cached --others --exclude-standard` on the release snapshot.
The list below enumerates the reviewed source tree. A file that is not in
this list must not be published.

## What ships

| Area | Files | Why it is public |
| --- | --- | --- |
| Root docs and metadata | `README.md`, `LICENSE`, `NOTICE`, `AGENTS.md`, `SECURITY.md`, `THIRD_PARTY_NOTICES.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, `.env.example`, `.gitignore`, `.gitattributes` | Build/run instructions, agent rules, security and third-party disclosures, contribution notes, configuration template and ignore policy. No values. |
| Status and setup | `docs/STATUS.md`, `docs/environment.md`, `docs/quickstart.md`, `docs/T10_PERFORMANCE_PARAMETERS.md`, `docs/API_REFERENCE.md`, `docs/ARCHITECTURE.md`, `docs/EXPERIMENT_DSL.md`, `docs/QNX_TECHNOLOGIES.md`, `docs/REPRODUCIBILITY.md`, `docs/RESOURCE_MANAGER.md`, `docs/openapi.json` | Honest gate status, environment facts, repeatable commands, frozen measurement plan, design references and the generated API contract. |
| Release docs | `docs/PUBLIC_FILE_LIST.md`, `docs/RELEASE_PACKAGE.md`, `docs/TUTORIAL.md`, `docs/DEMO_SCRIPT.md`, `docs/DEMO_PRODUCTION.md`, `docs/SUBMISSION_CHECKLIST.md`, `docs/P1_HAM_ASSESSMENT.md`, `docs/P1_KERNEL_TRACE_ASSESSMENT.md`, `docs/P1_OVERHEAD_BENCHMARK.md`, `docs/P1_ACCEPTANCE_REPORT.md`, `docs/P2_ACCEPTANCE_REPORT.md`, `docs/QEMU_TARGET.md` | Publication boundary, release packaging and offline verification, tutorial, demo storyboard, human submission checklist, explicit P1 capability assessments with non-claims and the QEMU target bring-up/validation record. |
| Review records | `docs/SECURITY_REVIEW.md`, `docs/CLEANROOM_REPORT.md` | QA-05 security/compliance findings and the QA-04 public-tree dry-run results, including honest NOT_RUN markers. |
| Competition guide | `docs/QNX_HACKATHON_2026_GUIDE.md` | Compliance reference used for the checklist. |
| Contracts | `schemas/*.schema.json`, `experiments/*.yaml`, `tests/fixtures/contract/{v1,p1}.ndjson` | Frozen v1 interface, experiment configs, the shared 73-case v1 fixture and the 36-case P1 fixture (109 cases in `t03-contract`). |
| Host | `host/pyproject.toml`, `host/requirements.lock`, `host/resiliencelab/*`, `host/tests/*` | Verifier, metrics, reports, orchestrator, REST/SSE API and host-only tests. |
| Runner | `scripts/*.py`, `scripts/rl_package.py`, `scripts/rl_demo.py`, `scripts/rl_demo_tts.py`, `scripts/rl_demo_capture.py`, `scripts/rl.ps1`, `scripts/qnx-env.cmd`, `scripts/target/capabilities.sh`, `scripts/tests/*`, `scripts/tests/test_package.py` | Allowlisted build/deploy/integration/matrix/release/package commands, the separate QEMU bring-up/deploy/probe commands, and their evidence tests. |
| Experiments and suites | `experiments/*.yaml`, `experiments/suites/*.yaml` | Frozen presets, the P1 CPU-load and sensor-fault presets, and the serial regression suite. |
| Codelab and notes | `docs/CODELAB.md`, `codelab/**`, `docs/HARDWARE_PORTABILITY.md`, `docs/MULTI_TARGET.md` | Standalone QNX IPC codelab with its exercise sources; portability and multi-target design notes with explicit non-claims. |
| QNX native | `target/**` | Workloads, supervisor, gateway, contracts validator, probes, Makefiles and the vendored nlohmann/json header with its MIT licence. |
| Dashboard | `ui/**` | Vite/React/TypeScript source, lockfile, tests and the clearly labelled HOST_ONLY mock. |

## What stays local and why

| Path or pattern | Reason |
| --- | --- |
| `docs/RESILIENCELAB_AGENT_PLAN_WINDOWS.md` | Local implementation plan: strategy, internal sequencing and operator notes. Gitignored; not a public design document. |
| `docs/RESILIENCELAB_ENV_SETUP_PROMPT.md` | Local setup prompt with machine-specific workflow. Gitignored. |
| `docs/POST_G3_EXECUTION_PLAN.md`, `docs/DEFECT_REGISTER.md`, `docs/RELEASE_PLAN.md`, `docs/RELEASE_AUTHORIZATION.md`, `docs/SUBMISSION_REPORT.md` | Internal task and release records; only reviewed summaries belong in a public package. |
| `.env.local` | Local SDK, VM and account configuration. Never commit values. |
| `artifacts/` | Raw run logs, event streams, receipts, matrix bundles and screenshots. Contains guest identity, PIDs and local paths; only a reviewed, curated evidence bundle may be published separately. The formal `MANIFEST.sha256` stays with that bundle. |
| `.venv/`, `build/`, `ui/node_modules/`, `ui/dist/`, `ui/coverage/` | Installed or generated outputs; not source. |
| `qnx800/`, `qnx-vms/`, `*.vmx`, `*.vmdk`, `*.vmem`, `*.vmsn`, `*.nvram` | QNX SDK and VM images. Not redistributable; obtain them under their own licences. |
| `tools/` (`tools/qemu/`, `tools/qemu-images/`) | Project-local QEMU binaries and the QNX QEMU image. Not redistributable; the image is built locally from the licensed SDK. |
| `*.pem`, `*.key`, `id_rsa`, `id_ecdsa`, `id_ed25519`, `resiliencelab_qnx_ed25519` | Private keys and host-identity material. |
| `*.sensitive.log` | Logs that may contain account, path or token material. |
| `_tmp_*` | One-off local helper scripts. Not part of the release. |
| `__pycache__/`, `host/.pytest_cache/` | Python caches. |

The local plan and prompt are also absent from the public tree by intent: the
public story must be reproducible from code, docs and the tutorial, not from an
internal plan.

## Sanitisation record

The public tree was scanned for the Windows profile name, `C:\Users` and other
user-home paths, non-loopback IPv4 literals, the default guest account name,
SSH key filenames, `known_hosts`, private-key blocks, cloud/API token shapes and
password assignments. Results and edits:

- `.env.example` no longer names a candidate guest account; it says to use the
  non-root account confirmed in the VM console. `QNX_SSH_USER` is empty.
- The release checker no longer commits a Windows profile name or guest
  account. It derives the profile from the current host and the account from
  the ignored `.env.local`, so the public file contains neither value.
- The only IPv4 literals in public files are `127.0.0.1` (loopback for the host
  API, gateway tunnel, UI dev server and tests). No guest, VMnet or LAN address
  is published.
- The only absolute Windows paths are standard product locations used by
  host discovery (`C:\Program Files\VMware\Workstation\...`), a deliberate
  invalid-path test (`C:/Windows/win.ini`) and synthetic test-fixture paths
  such as `D:\vm-images\...`. None contains a username or a user profile path.
- No private keys, host keys, tokens or passwords are present. Host tests use
  obviously synthetic token strings and are labelled as tests.
- `LICENSE` (Apache-2.0, verbatim from apache.org) and `NOTICE` (copyright 2026 FLmhp) were added on the owner's instruction of 2026-12-06.
- `.gitignore` adds `_tmp_*` so one-off local scripts cannot slip into the
  public set.

Frozen contract semantics, schemas, experiment configs, fixtures and recorded
evidence were not modified.

## Complete public file list

```text
.env.example
.gitattributes
.gitignore
AGENTS.md
CHANGELOG.md
CONTRIBUTING.md
README.md
LICENSE
NOTICE
SECURITY.md
THIRD_PARTY_NOTICES.md
codelab/.gitignore
codelab/Makefile
codelab/client.cpp
codelab/common.hpp
codelab/server.cpp
docs/API_REFERENCE.md
docs/ARCHITECTURE.md
docs/CLEANROOM_REPORT.md
docs/CODELAB.md
docs/DEMO_PRODUCTION.md
docs/DEMO_SCRIPT.md
docs/DEVPOST_SUBMISSION.md
docs/DIAGNOSTICS.md
docs/EXPERIMENT_DSL.md
docs/FINAL_ACCEPTANCE_REPORT.md
docs/HARDWARE_PORTABILITY.md
docs/MULTI_TARGET.md
docs/P1_ACCEPTANCE_REPORT.md
docs/P1_HAM_ASSESSMENT.md
docs/P1_KERNEL_TRACE_ASSESSMENT.md
docs/P1_OVERHEAD_BENCHMARK.md
docs/P2_ACCEPTANCE_REPORT.md
docs/PUBLIC_FILE_LIST.md
docs/QEMU_TARGET.md
docs/QNX_HACKATHON_2026_GUIDE.md
docs/QNX_TECHNOLOGIES.md
docs/RELEASE_PACKAGE.md
docs/REPRODUCIBILITY.md
docs/RESOURCE_MANAGER.md
docs/SECURITY_REVIEW.md
docs/STATUS.md
docs/SUBMISSION_CHECKLIST.md
docs/T10_PERFORMANCE_PARAMETERS.md
docs/TUTORIAL.md
docs/environment.md
docs/openapi.json
docs/quickstart.md
experiments/baseline.yaml
experiments/cpu-load-unprotected.yaml
experiments/cpu-load.yaml
experiments/fusion-crash.yaml
experiments/fusion-delay.yaml
experiments/fusion-restart-exhaust.yaml
experiments/sensor-fault-unprotected.yaml
experiments/sensor-fault.yaml
experiments/suites/p0-regression.yaml
host/pyproject.toml
host/requirements.lock
host/resiliencelab/__init__.py
host/resiliencelab/__main__.py
host/resiliencelab/api.py
host/resiliencelab/batch.py
host/resiliencelab/benchmarks.py
host/resiliencelab/causality.py
host/resiliencelab/cli.py
host/resiliencelab/contracts.py
host/resiliencelab/diagnostics.py
host/resiliencelab/evidence.py
host/resiliencelab/gateway.py
host/resiliencelab/ham.py
host/resiliencelab/live.py
host/resiliencelab/llm_diagnostics.py
host/resiliencelab/metrics.py
host/resiliencelab/orchestrator.py
host/resiliencelab/report.py
host/resiliencelab/store.py
host/resiliencelab/targets.py
host/tests/fixtures/p1_live_20261206T071926Z/cpu-load-process-events-expected.ndjson
host/tests/fixtures/p1_live_20261206T071926Z/cpu-load-process-events.ndjson
host/tests/fixtures/p1_live_20261206T071926Z/sensor-fault-fallback-events.ndjson
host/tests/fixtures/p1_live_20261206T071926Z/source.json
host/tests/golden/README.md
host/tests/golden/crash-pair-protected.json
host/tests/golden/crash-pair-unprotected.json
host/tests/golden/deadline-boundary.json
host/tests/golden/duplicate-conflict.json
host/tests/golden/duplicate-events.json
host/tests/golden/empty-sample.json
host/tests/golden/missing-cycle.json
host/tests/golden/skipped-cycles.json
host/tests/golden/unrecovered-crash.json
host/tests/golden/window-drain.json
host/tests/t04_fixtures.py
host/tests/t08_fixtures.py
host/tests/test_api.py
host/tests/test_api_p1.py
host/tests/test_batch.py
host/tests/test_causality.py
host/tests/test_cli.py
host/tests/test_contracts.py
host/tests/test_diagnostics.py
host/tests/test_evidence.py
host/tests/test_gateway.py
host/tests/test_ham.py
host/tests/test_live.py
host/tests/test_llm_diagnostics.py
host/tests/test_metrics.py
host/tests/test_orchestrator.py
host/tests/test_p1_faults.py
host/tests/test_p1_live_regressions.py
host/tests/test_report.py
host/tests/test_targets.py
schemas/event.schema.json
schemas/experiment.schema.json
schemas/protocol.schema.json
schemas/report.schema.json
scripts/qnx-env.cmd
scripts/rl.ps1
scripts/rl.py
scripts/rl_build.py
scripts/rl_config.py
scripts/rl_demo.py
scripts/rl_demo_capture.py
scripts/rl_demo_tts.py
scripts/rl_evidence.py
scripts/rl_host.py
scripts/rl_matrix.py
scripts/rl_package.py
scripts/rl_provenance.py
scripts/rl_qemu.py
scripts/rl_release.py
scripts/rl_sdk.py
scripts/rl_storage.py
scripts/rl_target.py
scripts/rl_trace.py
scripts/target/capabilities.sh
scripts/target/resmgr_session.sh
scripts/target/trace_session.sh
scripts/tests/test_ham_build.py
scripts/tests/test_matrix_retention.py
scripts/tests/test_p1_integration.py
scripts/tests/test_package.py
scripts/tests/test_release_check.py
scripts/tests/test_resmgr_build.py
scripts/tests/test_storage_archive.py
scripts/tests/test_storage_budget.py
scripts/tests/test_t02_evidence.py
scripts/tests/test_t03_evidence.py
scripts/tests/test_trace_parse.py
target/Makefile
target/common/baseline.hpp
target/common/contracts.cpp
target/common/contracts.hpp
target/common/extended.hpp
target/common/ipc.hpp
target/common/telemetry.hpp
target/common/timing.hpp
target/contracts/main.cpp
target/gateway/main.cpp
target/ham.mk
target/ham/main.cpp
target/ham/probe.cpp
target/probes/cpp17_probe.cpp
target/probes/hello_qnx.c
target/probes/ipc_probe.c
target/probes/priority_probe.c
target/probes/timing_probe.c
target/resmgr.mk
target/resmgr/main.cpp
target/resmgr/protocol.hpp
target/resmgr/sensor_state.hpp
target/sdv.mk
target/supervisor/main.cpp
target/vendor/nlohmann/LICENSE.MIT
target/vendor/nlohmann/json.hpp
target/workloads/control.cpp
target/workloads/cpuload.cpp
target/workloads/fallback.hpp
target/workloads/fusion.cpp
target/workloads/sensor.cpp
target/workloads/workload_common.hpp
tests/fixtures/contract/p1.ndjson
tests/fixtures/contract/v1.ndjson
ui/README.md
ui/index.html
ui/package-lock.json
ui/package.json
ui/src/App.tsx
ui/src/api/client.ts
ui/src/api/errors.test.ts
ui/src/api/errors.ts
ui/src/api/types.ts
ui/src/components/AnalysisPanels.tsx
ui/src/components/Badges.test.tsx
ui/src/components/Badges.tsx
ui/src/components/BatchBars.tsx
ui/src/components/ConfigView.tsx
ui/src/components/DiagnosisPanels.test.tsx
ui/src/components/EventTable.tsx
ui/src/components/Icon.tsx
ui/src/components/Layout.tsx
ui/src/components/Notices.tsx
ui/src/components/Timeline.tsx
ui/src/data/presets.ts
ui/src/events/timeline.test.ts
ui/src/events/timeline.ts
ui/src/format.ts
ui/src/hooks/useHashRoute.ts
ui/src/hooks/useHealth.ts
ui/src/hooks/useRunAnalysis.ts
ui/src/hooks/useRunStream.ts
ui/src/hooks/useScenarios.ts
ui/src/main.tsx
ui/src/router.ts
ui/src/state/events.ts
ui/src/styles.css
ui/src/test/fixtures.ts
ui/src/test/setup.ts
ui/src/test/support.ts
ui/src/views/BatchesView.test.tsx
ui/src/views/BatchesView.tsx
ui/src/views/BenchmarksView.test.tsx
ui/src/views/BenchmarksView.tsx
ui/src/views/BuilderView.test.tsx
ui/src/views/BuilderView.tsx
ui/src/views/CapabilitiesView.test.tsx
ui/src/views/CapabilitiesView.tsx
ui/src/views/CompareView.test.tsx
ui/src/views/CompareView.tsx
ui/src/views/ReportView.test.tsx
ui/src/views/ReportView.tsx
ui/src/views/RunView.test.tsx
ui/src/views/RunView.tsx
ui/src/views/RunViewAnalysis.test.tsx
ui/src/views/RunsView.test.tsx
ui/src/views/RunsView.tsx
ui/src/vite-env.d.ts
ui/test-support/mock-host.mjs
ui/tsconfig.json
ui/vite.config.ts
```
