# P1-04 — HAM availability assessment (host SDK only)

- Date: 2026-12-06
- Environment: read-only inspection of the installed QNX SDP 8.0 x86_64 tree. The QNX guest was not accessed and no SDK or guest command was run for this assessment.
- Path convention: `$QNX_SDP` is the local QNX SDP 8.0 installation root.
- **Status: LIVE-OPTIONAL (see the dated sections at the end).** The 2026-12-06 host-only assessment below found no *installed* HAM component and is retained as history. On 2026-12-07 the owner-approved add-on `com.qnx.qnx800.target.os_services.ham` 0.0.2 was installed, the optional `rl-ham`/`rl-hamprobe` backend was cross-built, deployed to the project guest under `/data/rl-volume/resiliencelab/opt/ham`, and live-verified: HAM restarted its probe 604 µs after death, while the Supervisor comparison restarted Fusion in 103.7 ms including its frozen 100 ms backoff. HAM needs a privileged/operator-granted launch, is not part of the default matrix, and the Supervisor remains the default. **Risk decision: no P0 impact.**

## Result summary

| Item | Present? | Evidence |
| --- | --- | --- |
| `ham` utility | No | No `ham` file under `$QNX_SDP/target/qnx/x86_64/bin`, `usr/bin` or `usr/sbin`; a recursive name search of the x86_64 target tree returns no match. |
| `hamctrl` utility | No | No `hamctrl` file in the same directories; only the documentation page `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.utilities/topic/h/hamctrl.html`. |
| HAM API header | No | The documented include is `<ha/ham.h>` (`$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.ham/topic/hamapi/ham_attach.html:43`); `$QNX_SDP/target/qnx/usr/include/ha/ham.h` does not exist and there is no `ha` directory in the sysroot include tree. |
| `libham` | No | No `libham*` file under `$QNX_SDP/target/qnx/x86_64/usr/lib` or `$QNX_SDP/target/qnx/x86_64/lib`. The API reference names the library `libham` (`$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.ham/topic/hamapi/ham_attach.html` lines 161–164). |
| Target HAM package | No | `$QNX_SDP/.packages/metadata` contains no package whose name includes `ham`. The installed package set records no target HAM component. |
| HAM documentation | Yes, documentation only | `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.ham/` (overview and API pages), plus `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.utilities/topic/h/ham.html` and `hamctrl.html`. The docs plugin asset list `$QNX_SDP/.packages/metadata/com.qnx.qnx800.target.docs.plugins/0.0.1.00599T202412040959L/assets.list` lines 505, 3856 and 3865 records only these HAM HTML pages. |

## What exists in the SDK

The SDK documents HAM fully, but does not install the components needed to build or run it:

- `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.ham/topic/hamover.html` describes the High Availability Manager and its Guardian.
- `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.ham/topic/hamapi/ham_attach.html` gives the API synopsis `#include <ha/ham.h>` and the library `libham`.
- `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.utilities/topic/h/ham.html` gives the `ham` command syntax; `hamctrl.html` documents the control utility.
- The documentation pages carry a `(C) Copyright 2024` notice. No HAM-specific licence, entitlement or usage restriction note was found in them.

## Licence and usage notes

- No HAM-specific licence or entitlement file is installed. The HAM documentation does not state a separate licence term.
- The installed SDP licence-related material is the general `qlicense` utility documentation (`$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.utilities/topic/q/qlicense.html`) and the EULA package metadata at `$QNX_SDP/.packages/metadata/com.qnx.qnx800.eula.qdl/0.4.0.00135T202311191043L/`. That package's `assets.list` contains only `AssetDescriptor.json` and `META-INF/buildinfo`; no EULA text is installed there.
- This assessment did not activate, inspect or change any licence. Project policy remains: do not redistribute the SDK or VM images, and treat licensing actions as human decisions. Absence of a HAM package must not be read as a licence grant.

## What only the guest can confirm

The host-side result is decisive for build and test: without `ha/ham.h` and `libham`, the project cannot compile a HAM client, and without `ham`/`hamctrl` it cannot run the manager from this SDP. A later guest session can confirm that the guest image also lacks HAM, read-only:

```sh
ls -l /system/bin/ham /usr/sbin/ham /system/bin/hamctrl \
      /usr/lib/libham.so.1 /usr/include/ha/ham.h 2>&1
pidin | grep -i ham
```

These guest checks are `NOT_RUN`; they were not executed. Do not start, configure or attach HAM. The expected result is that the paths are absent and no HAM process is listed. A prior recorded guest probe also found no HAM binary or library (see `docs/STATUS.md` P1-03/P1-04 entry and `docs/QNX_TECHNOLOGIES.md` §12); that observation was not re-run here.

## Risk decision

**DEFERRED (BLOCKED by an absent component).**

- **P0 impact: none.** The Supervisor remains the only recovery backend; process restart, watchdog, fallback and local completion are already covered by live P0/QNX evidence. No P0 assertion, verdict or experiment depends on HAM.
- **Capability reporting:** keep `ham` and the recovery backend `ham` as `unsupported`, with the reason that no HAM component exists in the target SDK or guest image. Do not present the HAM documentation pages as an available implementation.
- **No substitutes:** do not add a stub `libham`, a fake `ham` process, or an application-level imitation labelled HAM. Recovery claims remain limited to the Supervisor.
- **Re-open condition:** a lawfully licensed HAM target component (binary, `libham`, `ha/ham.h`) appears in the SDP or is supplied by the project owner, with human approval for the licence and guest change. Reassess the host tree and guest before any design work.

## Minimal design outline if a lawful component is supplied later (not implemented)

1. Keep the Supervisor as the primary recovery path. Run the vendor `ham` as a separate, administrator-started service and attach only the Control entity, using the documented `<ha/ham.h>` / `libham` API.
2. Bound the comparison to one scenario: inject the existing Control crash preset, let HAM restart it, and compare recovery timestamps with the Supervisor run. Store both logs separately and label the HAM run as an optional comparison, not P0 evidence.
3. If the component is absent or cannot be licensed, close the item as `BLOCKED` again; do not widen scope or change the Supervisor.

## Non-claims

- This assessment did not run HAM, did not attach any process, and did not modify the guest or SDK.
- No HAM recovery, HAM configuration or HAM API behaviour is claimed.
- Documentation presence is not treated as a runtime or licence entitlement.

## 2026-12-07 re-check — HAM is an optional QNX SDP 8.0 add-on (correction)

Read-only re-check; nothing was installed, downloaded, licenced, or changed on the host SDK or the guest. The 2026-12-06 assessment searched only the *installed* tree and `.packages/metadata`. The QNX Software Center repository catalog already cached on this host lists HAM as a separate, installable add-on, so the earlier "No target HAM package" statement is incomplete: HAM is absent from the installed SDP and from the guest image, but it **is obtainable for this installation from the same free SDP 8.0 GA repository**.

### 1. Installed host SDP tree — still no HAM

- Recursive filename scan of `%QNX_SDP%` (22,887 files) for `ham`, `ha`, `guardian`, `watchdog`, `wdtkick`: only HAM documentation (`com.qnx.doc.ham`, `com.qnx.doc.neutrino.sys_arch/topic/ham_*`, `com.qnx.doc.neutrino.utilities/topic/h/ham.html`, `hamctrl.html`) and `pycore_hamt.h` (Python hash-array-mapped trie, unrelated). No `ham`, `hamctrl`, `libham*` file anywhere.
- `target\qnx\usr\include\ha` — missing. No `libham*` in `target\qnx\x86_64\lib` or `...\usr\lib`. No `ham`/`hamctrl` in `...\bin`, `...\usr\bin`, `...\usr\sbin`.
- `.packages\metadata` has 234 installed package directories; none is `com.qnx.qnx800.target.os_services.ham`. Installed `microkernel.core` is `2.8.0.00047T202610300907L` (a 2026-10-30 build, newer than the add-on), EULA `com.qnx.qnx800.eula.qdl 0.4.0.00135T202311191043L` is installed.

### 2. QNX Software Center catalog on disk — HAM package is available

Sources (read-only):

- `%QSC_WORKSPACE%\package-list\www_qnx_com_80_swcenter` (1,318 entries) contains, without the `__unavail__` marker used for packages this account cannot get:
  - `com.qnx.qnx800.target.os_services.ham/0.0.1.00135T202311191043L`
  - `com.qnx.qnx800.target.os_services.ham/0.0.2.02005T202411230033L`
- `...\swupdate\server-cache\qnx800-q2-repo-flmhpgg_gmail_com-www_qnx_com_80_swcenter\packages.json` and `content.xml` give for `0.0.2.02005T202411230033L`:
  - name `QNX® SDP 8.0 High Availability Manager`, type `addon`, `com.qnx.status=stable`, `com.qnx.marketingVersion=GA8.0.2`, `com.qnx.available=true`, `server.folderName=General Availability [8.0]`, size 485,148 bytes, digest SHA-1 `fdf7a9163efa5771ee2a0b148c746b31d3c07e04`, published 2024-12-17T14:34:31Z.
  - provides `binary: ham`, `binary: hamctrl`, `library: libham.so.2`.
  - requires only `eula: qdl (0.4)` (already installed) plus `libc.so.6`, `libgcc_s.so.1`, `libsecpol.so.1`. No separate commercial product, licence feature, or paid entitlement is referenced.
  - `0.0.1.00135T202311191043L` is the 8.0 GA build (status `experimental`); `0.0.2` is `stable`.
- `.qnx\swupdate\cache\binary` holds 234 downloaded `.qpkg` files; **none is HAM**. Package contents (e.g. whether `ha/ham.h` ships in the add-on) therefore remain unverified until download/install. The 8.0 documentation still documents `<ha/ham.h>` and `libham`.

### 3. Guest image (read-only, `ssh qnx-target`)

```sh
ls -l /system/bin/ham /usr/sbin/ham /system/bin/hamctrl \
      /usr/lib/libham.so.1 /usr/lib/libham.so.2 /usr/include/ha/ham.h 2>&1
which ham hamctrl; pidin | grep -i ham; ls -d /usr/include/ha
ls /usr/lib /lib /system/lib | grep -i ham
ls /system/bin /usr/bin /usr/sbin /system/xbin | grep -i ham
find /usr /system -maxdepth 3 -iname '*ham*'
uname -a
```

Result: every listed path is absent, `which` and `pidin` return nothing, `find` returns nothing, `uname -a` = `QNX resiliencelab 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64`. The guest image does not contain HAM.

### 4. Official QNX sources (checked 2026-12-07)

- QNX SDP 8.0 GA release notes, edition 2024-03-21: HAM is an *experimental* item supplied in a separate package, "QNX SDP 8.0 High Availability Manager", installed from the QNX Software Center Available tab. https://www.qnx.com/developers/docs/relnotes8.0/com.qnx.doc.release_notes/topic/sdp8_rn.html
- QNX SDP 8.0.1 Kernel release notes, edition 2024-08-16: HAM moved from Experimental to **Stable**. https://www.qnx.com/developers/docs/relnotes8.0/com.qnx.doc.release_notes/topic/8.0.1_prod_release_notes/8.0.1_kernel.html
- Discontinuation and Deprecation Notice, edition 2026-11-12 (page updated 2026-12-03): "High Availability Framework and High Availability Manager (HAM) — Deprecated — Use the QNX Process Launch and Monitor Service (QPLMS) instead… will be removed in a future release." https://www.qnx.com/developers/docs/relnotes8.0/com.qnx.doc.discontinuation_notice/topic/general.html
- HAM documentation for 8.0: https://www.qnx.com/developers/docs/8.0/com.qnx.doc.ham/ and https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/h/ham.html
- QPLMS (the documented successor) is also in the same catalog as `com.qnx.qnx800.target.qplms` / `.utils` 2.0.1 (stable, `plms`/`plmsctrl`), not installed. It is not HAM and must not be relabelled as HAM. QNX OS for Safety packages (`com.qnx.qnx800.target.qos.group`) appear in the catalog only as `__unavail__`, i.e. not entitled to this account.

### 5. Status

**AVAILABLE AS AN OPTIONAL ADD-ON — NOT INSTALLED.** HAM can be completed lawfully from this host's existing free SDP 8.0 entitlement, but only after human installation into the SDP and a root deployment to the project-owned guest. No separate purchase or licence click-through is indicated by the package metadata (it requires the same `qdl 0.4` EULA already accepted for the SDP), but installing is an SDK change and a licensing/EULA action reserved to the owner, and deploying to the guest is a root change that could disturb the frozen P0 image. I performed neither.

### 6. Exact steps for the owner (and lead approval gate)

1. Owner: in QNX Software Center, select installation `qnx800` → Available → search "QNX SDP 8.0 High Availability Manager" → install `0.0.2.02005T202411230033L` (or supply the matching `.qpkg`).
2. Verify on the host: `$QNX_SDP/target/qnx/x86_64/usr/bin/ham`, `.../usr/bin/hamctrl`, `.../usr/lib/libham.so.2`, `.../usr/include/ha/ham.h`. If `ha/ham.h` is absent, the API client cannot be compiled; record the add-on as binary-only and do not imitate the API.
3. Deploy `ham`, `hamctrl`, `libham.so.2` to the guest with the existing `target-deploy`/image tooling (root; guest change). Keep the frozen P0/15-file evidence untouched and label any HAM run as an optional comparison.
4. Only then implement the single optional scenario from the outline above; the Supervisor stays the primary and only P0 recovery backend.
5. Lead approval is required before steps 2–4 touch the build/guest, because they change the SDK/guest environment that the accepted evidence was produced with.

### 7. Non-claims for this re-check

- No package was downloaded or installed; no EULA was accepted; no licence state changed.
- The guest probe was read-only (`ls`, `which`, `pidin`, `find`, `uname`); no process was attached, started, or configured, and no guest file changed.
- No HAM runtime, API, recovery, or configuration behaviour is claimed. Availability in a catalog is not a runtime result.
- At the time of that re-check (before the owner-approved install), the 2026-12-06 finding remained true for the *installed* SDP and guest: no HAM component was installed there. It was corrected only in that the component was available as an add-on. See the 2026-12-07 install section below for the current state.

## 2026-12-07 owner-approved install and optional backend build

Owner approval was given for (a) installing the single HAM add-on into the SDP and (b) preparing guest deployment (a separate agent owns the VMware snapshot and root route). This section records the host-only work actually performed; nothing was deployed to or run on the guest.

### Install (host SDP, no administrator)

Command (same CMD process as the SDP environment; QSC 2.0.4 CLI):

```bat
call "%QNX_SDP%\qnxsdp-env.bat"
"C:\QNX\QNX Software Center\qnxsoftwarecenterc.exe" ^
  -application com.qnx.swupdate.core.commandline -nosplash -consoleLog ^
  -data "%QSC_WORKSPACE%" ^
  -installPackage "com.qnx.qnx800.target.os_services.ham/0.0.2.02005T202411230033L" ^
  -destination "%QNX_SDP%"
```

- Exit code: **0**. QSC printed `Installing com.qnx.qnx800.target.os_services.ham 0.0.2.02005T202411230033L.` and `Operation completed in 11709 ms.`
- No EULA click-through appeared: the package requires the already-installed `eula: qdl (0.4)` (`com.qnx.qnx800.eula.qdl 0.4.0.00135T202311191043L`).
- A first attempt used a fresh temporary QSC workspace and failed with exit 1, `Cannot install baseline to non-empty destination folder` (the profile was not loaded). A before/after path/size/mtime snapshot confirmed **0 files added, 0 changed, 0 missing** from that attempt; the successful command above used the real QSC workspace (`com.qnx.qnx800_1` profile).
- Evidence: `artifacts/env/20261206T172930Z-a89f3527/0002-ham-install.log` (failed no-op attempt) and `0004-ham-install.log` (exit 0); `sdp_before.json` is the pre-install snapshot.

Files added (23; 0 existing files changed, 0 missing):

| Group | Files |
| --- | --- |
| Headers | `target/qnx/usr/include/ha/ham.h`, `target/qnx/usr/include/ha/ham_msg.h` |
| x86_64 binaries | `target/qnx/x86_64/usr/sbin/ham`, `ham.sym`, `hamctrl`, `hamctrl.sym` |
| x86_64 libraries | `target/qnx/x86_64/usr/lib/libham.a`, `libham.so`, `libham.so.2`, `libham.so.2.sym` |
| AArch64 copies | `target/qnx/aarch64le/usr/{sbin,lib}/ham*`, `hamctrl*`, `libham*` |
| Package metadata | `.packages/metadata/com.qnx.qnx800.target.os_services.ham/0.0.2.02005T202411230033L/{AssetDescriptor.json,ResourceDescriptor.afd,assets.list,buildinfo,package.sig}` |

`ha/ham.h` **is** present (9,565 bytes), so a HAM client can be compiled. The add-on is deprecated in the 8.0 documentation (successor: QPLMS) but remains installable and stable for the 8.0 baseline.

### Optional backend implementation (new files only)

- `target/ham/main.cpp` — `rl-ham`: `--check` (read-only `ham_connect` probe) and `--run <uuid>`.
- `target/ham/probe.cpp` — `rl-hamprobe`: fixed 1.5 s child, no arguments.
- `target/ham.mk` — explicit optional build (`-lham`), never included by `target/Makefile`/`target/sdv.mk`.
- `host/resiliencelab/ham.py` — backend selection and exclusive run-ownership guard, used by the capability report.
- `host/tests/test_ham.py` — 9 unit tests for the guard/selection policy.
- `scripts/tests/test_ham_build.py` — 7 HOST_ONLY wiring checks (optional build, real API, no arbitrary PID/path, single fixed attach).

Guard design (Supervisor remains the default):

1. HAM is refused unless `RL_HAM_BACKEND=1` is set; `rl-ham` is not invoked by any normal run path.
2. `runs/<run_id>/run-owner` is created `O_CREAT|O_EXCL`; a second backend, or a run directory that already contains supervisor evidence `events.ndjson`, is refused with exit 5.
3. The tool never accepts a PID, path or command line. Its only attachment is the fixed sibling `rl-hamprobe`; the HAM, not the tool, starts and restarts that child, so the Supervisor (which owns only its own children) can never restart the same process.
4. `CONDDEATH` + `ham_action_restart` performs the restart; `CONDRESTART` + `ham_action_notify_signal` proves it. Timeout 10 s.

Build and verification (cross-build, host only):

- `make -f target/ham.mk BUILD_DIR=artifacts/ham/20261206T172930Z-a89f3527` → exit **0**, no warnings.
- `rl-ham` and `rl-hamprobe` are `ELF64`, little endian, `Machine: X86-64`, interpreter `/usr/lib/ldqnx-64.so.2`; `rl-ham` has `NEEDED libham.so.2`.
- Evidence: `artifacts/env/20261206T172930Z-a89f3527/0006-ham-build.log`, `0007-readelf-*.log`, `0008-readelf-dynamic-rl-ham.log`; optional manifest `artifacts/ham/20261206T172930Z-a89f3527/manifest.json`.

Tests (host CPython, this checkout):

- `python -m pytest -q host/tests/test_ham.py` → **9 passed**.
- `python -m pytest -q host/tests/test_api_p1.py::test_capabilities_are_dynamic_and_honest` → **1 passed**.
- `python -m pytest -q scripts/tests/test_ham_build.py` → **7 passed**.
- Evidence: `artifacts/env/20261206T172930Z-a89f3527/0009-ham-tests.log`.

### Release hash comparison

All **15/15** release files in `artifacts/build/20261206T153409Z-9498a1a7/` still match the manifest SHA-256 values (12 binaries, `capabilities.sh`, the two contract fixtures). No core workload, supervisor, gateway, contract, preset or release file was modified; the HAM artifact lives only under `artifacts/ham/`. Evidence: `artifacts/env/20261206T172930Z-a89f3527/0010-release-hash-compare.log`.

### Capability reporting

`host/resiliencelab/api.py` now takes the HAM reason from `ham.capability_reason()` and the active backend from `ham.default_backend()`. HAM stays `unsupported`/inactive, with the honest reason: installed in the host SDP and built, but **not deployed or running on the guest**, so no live HAM recovery comparison exists. The existing API test was updated to the new wording.

### Remaining, not run

1. VMware snapshot, then root deployment of `ham`, `hamctrl`, `libham.so.2`, `rl-ham`, `rl-hamprobe` (owner/lead go-ahead; another agent owns the snapshot and root route).
2. Start the HAM manager as root, run `RL_HAM_BACKEND=1 ./rl-ham --run <uuid>` from the release directory, and capture the `RL_HAM` markers plus the guest process/restart evidence.
3. Only after that live run may the capability status change from `unsupported`; HAM remains an optional comparison, never the default.

### Non-claims

- No guest deployment, no HAM process started, no HAM recovery executed. The optional backend is built and unit-tested on the host only.
- The `--check` and `--run` paths have not been executed on QNX; HAM runtime behaviour is unverified.
- HAM is deprecated in QNX 8.0 (QPLMS is the documented successor); no QPLMS implementation or imitation is claimed.

## 2026-12-07 live HAM comparison on the project guest

Owner/lead approval: second VMware snapshot, copy only the HAM runtime and the optional backend into a project-owned directory, start HAM as a bounded root process, run the comparison, then clean up. Nothing changed in accounts, security policy, boot image, kernel, `/system` or any existing guest file.

- Snapshot: `pre-ham-20261207` (taken before any guest change; `vmrun` exit 0).
- Root route: the standard `mkqnximage` account behaviour (root login over the pinned SSH host key). The temporary host password file was deleted after the session; no credential is stored in the repository or any receipt.
- Deployment: `/data/rl-volume/resiliencelab/opt/ham` (outside the frozen build/release directory), `LD_LIBRARY_PATH` pointed at that directory, nothing copied into `/usr`, `/lib` or `/system`.

Files deployed and hash-verified by copying back and comparing SHA-256 host-side:

| File | SHA-256 | Bytes |
| --- | --- | --- |
| `ham` (SDP x86_64) | `60867c288306672def03a87e53cfd83fbf457872073fb3a17c57d454225283cb` | 116,056 |
| `hamctrl` (SDP x86_64) | `c2c8cb2c63927624e17b5178b4b19bd664d9f8029bdfcc5460f5106e60363b79` | 12,552 |
| `libham.so.2` (SDP x86_64) | `08828cfae75e324816faf489d0838c1202b1bdef68c923ae6f13a4b14ba603a3` | 40,504 |
| `rl-ham` (optional build) | `4795c1e6582ee1c32b18bb84b84e6dd111e93d3d42f27555df15ead6ad03159e` | 54,760 |
| `rl-hamprobe` (optional build) | `9cddf9b11743eb5d9d9f3943103baf704f735208e66997ef0aa4102a78b62748` | 9,304 |

HAM manager (root, foreground, project-scoped, not a boot service):

```sh
cd /data/rl-volume/resiliencelab/opt/ham
LD_LIBRARY_PATH=$PWD ./ham -f ham.log -t relative -V 1
# pid 213987354, guardian pid 213995547
```

The ordinary account cannot use HAM: `./rl-ham --check` as `qnxuser` returned exit 3 with `RL_HAM check=BLOCKED errno=13 detail=Permission denied`. The live run therefore used a root client; this is recorded as a privileged, operator-granted capability, not a default feature.

Live HAM recovery (`RL_HAM_BACKEND=1 ./rl-ham --run e24fd986-1d9b-4ac2-b43e-8609d5055ec8`, exit 0):

```text
RL_HAM result=PASS run_id=e24fd986-1d9b-4ac2-b43e-8609d5055ec8 backend=ham entity=rl-ham-e24fd986-1d9b-4ac2-b43e-8609d5055ec8 event=restart attach_to_restart_us=1505430 restart_latency_us=739 latency_method=death-notify-to-restart-signal
```

The HAM daemon's own log independently records the restart:

```text
34.403950288s: Ham: Entity "rl-ham-e24fd986-1d9b-4ac2-b43e-8609d5055ec8" with pid: 214155294 died
34.404554280s: Ham: Restarted: /data/rl-volume/resiliencelab/opt/ham/rl-hamprobe
```

Death-detection to spawn: **604 µs**; death-notify to restart signal: **739 µs**.

Supervisor comparison (fixed preset, same final release, `qnxuser`): `RL_EXPERIMENT_MODE=1 ./rl-supervisor --preset fusion-crash --mode protected --run-id 2724f76c-4ed1-40f3-8ee6-32483eb7476e`, exit 0, `T04 run result=COMPLETED`, 2,644 events, events SHA-256 `2672fa317b7ef25c1d9b75bce0652203a175295acc7c22216e03bf7a55bd577a` (host download hash matched). From `events.ndjson`: process exit at `47136971440` µs, Fusion generation 2 started at `47137075178` µs (**103,738 µs**, including the frozen 100 ms backoff), `RECOVERY_STARTED` at `47137075180` µs, `RECOVERY_STABLE` at `47137129418` µs (**157,978 µs**).

One-owner guards, verified live:

- no opt-in: `RL_HAM result=GUARD ... reason=explicit-opt-in-required`, exit 64;
- supervisor-owned run directory: `RL_HAM result=GUARD run_id=2724f76c-... reason=supervisor-run-evidence`, exit 5;
- structurally, `rl-ham` accepts no PID/path/command and only attaches the fixed sibling `rl-hamprobe`, which HAM starts and restarts. The Supervisor never owns that process.

Cleanup: `hamctrl -stop` exit 0, no `ham`/guardian survivors; `/data/rl-volume/resiliencelab/opt/ham` removed (binaries, root-owned HAM log, root-owned run marker); no `ham`/`rl-ham` files remain under the project volume; no new root-owned file remains; the parent volume directory keeps its pre-existing `qnxuser:root` ownership. Host password file deleted.

Receipt: `artifacts/baseline/p0-g3/20261206T181053Z-8238f0b9/p1-04-ham-live.json`; raw evidence with SHA-256 in `artifacts/ham-live/`. Capability surface now reports HAM as `supported` (optional, privileged launch, not default; Supervisor remains active).

### Non-claims

- HAM is not the default or matrix recovery backend; the live run used a dedicated optional probe because the Supervisor owns Control/Fusion during a normal run.
- The latency figures use different mechanisms (HAM death detection to spawn vs Supervisor exit event to restart including its 100 ms backoff); they are not a speed ranking.
- No live run used HAM against a Supervisor-owned process; the guard refuses that case.
- The 15 release files are unchanged.
