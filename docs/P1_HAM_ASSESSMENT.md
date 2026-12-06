# P1-04 — HAM availability assessment (host SDK only)

- Date: 2026-12-06
- Environment: read-only inspection of the installed QNX SDP 8.0 x86_64 tree. The QNX guest was not accessed and no SDK or guest command was run for this assessment.
- Path convention: `$QNX_SDP` is the local QNX SDP 8.0 installation root.
- **Status: BLOCKED.** No HAM binary, library or header is present in this SDP for x86_64 QNX 8.0. **Risk decision: DEFERRED; no impact on P0.**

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
