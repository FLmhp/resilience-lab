# Multi-target architecture (P2-03)

**Status: optional host-side abstraction implemented; a second independent QNX
target is NOT_RUN.** The repository still has one live target: the pinned
VMware QNX 8.0.0 x86_64 guest. No second VM was created, started, reached or
measured. No multi-target live run exists.

The default path is deliberately unchanged. When no target configuration is
supplied, `TargetStateLayout` for the `default` target returns the existing
`artifacts/runs` directory and the existing run id as the stream/report key.
Only an explicit additional target gets a separate namespace.

## What is implemented

The new module is `host/resiliencelab/targets.py`. It is inert on import: it
opens no files, makes no network call and registers no global target.

| Component | Behaviour |
| --- | --- |
| `TargetDescriptor` | `target_id`, `kind` (`vmware_qnx` / `qemu_qnx` / `hardware_qnx`), `arch`, `qnx_version`, `transport`, `capabilities`, `enabled`, plus endpoint, VM identity and sensor kind. Contains no fingerprint, key or token. |
| `TargetEndpoint` | `host` plus SSH port and gateway port. A descriptor is a logical alias when it shares a host and either port, or shares the same VM identity. |
| `TargetRegistry` | Insertion-ordered `register` / `get` / `list` / `require`. Refuses duplicate ids, duplicate host:port pairs, duplicate gateway endpoints and the same VM identity under another id. Disabled targets can be listed but `require` rejects them. |
| `TransportProtocol` | Runtime-checkable protocol with `open_gateway`, `attach`, `health` and `capabilities`. It names the boundary the host already crosses through the pinned SSH local forward. |
| `LiveBackendTransport` | Adapter for the existing `live.LiveBackend`: `open_gateway` maps to `open`, `attach` passes through, `health` and capabilities are read-only views. The audited runner is not rewritten. |
| `SensorBackend` | Descriptor protocol. `VirtualSensorBackend` is implemented; `UnsupportedSensorBackend` is returned for `resource-manager` and `hardware` with an explicit reason and `implemented=False`. |
| `discover_capabilities` | Derives capabilities from a receipt-like mapping without I/O: SSH, SFTP/legacy SCP, pinned host key, VMX identity and virtual sensor are true only when justified; tracing, HAM, resource-manager and hardware sensors stay false. |
| `TargetStateLayout` | Per-target run directory root, safe run directory and target-scoped event-stream/report keys. The `default` target is byte-compatible with the current layout. |
| `default_registry_from_receipt` | Reads the existing local receipt shape and returns exactly one enabled target named `default`, keeping single-target behaviour. The receipt is read only when the function is called. |

## What is not implemented

- No API target selector, no `target_id` on run metadata and no per-target
  backend factory. `host/resiliencelab/live.py`,
  `host/resiliencelab/orchestrator.py` and `host/resiliencelab/api.py` are
  owned by other tasks and were not edited.
- No persisted target registry, no discovery protocol and no automatic target
  provisioning. Additional targets must be supplied explicitly.
- No per-target comparison or aggregate view across targets. Reports keep the
  existing single-run key inside their target namespace.
- No second QNX VM, QEMU instance or physical board. `qemu_qnx` and
  `hardware_qnx` are descriptor values only; they are not execution claims.
- No cross-target adoption. A host restart must never attach one target's run
  to another target's transport.

## Why the second VM is NOT_RUN

A second independent QNX VM requires resources and approvals that were not
available for this task:

- **Disk.** A second VMware QNX 8.0 guest image plus a writable data volume.
  The current guest already uses a dedicated QNX6 partition; a second guest
  would need the same treatment.
- **RAM.** The host reports 15.71 GiB visible RAM in `docs/environment.md`.
  The existing guest is allocated 2 vCPU / 2048 MiB. A second 2048 MiB guest
  plus VMware overhead leaves less headroom for the Windows host, API, UI and
  build; this is a resource decision, not a proven safe configuration.
- **Licence / entitlement.** The QNX SDP and any runtime/board entitlement must
  lawfully cover a second target. This was not verified.
- **Network and trust.** A second address, a second SSH alias, a separately
  approved host-key pin and a non-colliding gateway forward are needed.
- **User approval.** Creating and running another VM is a user-authorized
  action. It was not requested or granted.

Until those are satisfied, `docs/STATUS.md` and any acceptance report must show
multi-VM verification as `NOT_RUN`, not as PASS or REPLAY.

## Design rules

1. **One VM is one logical node.** Two ids that resolve to the same host and
   SSH port, the same host and gateway port, or the same VMX path are rejected.
   This prevents a single VM from masquerading as two independent nodes.
2. **Default is untouched.** `default` uses `artifacts/runs/<run-id>`, the raw
   `run_id` key and the existing API paths. Adding this module cannot move or
   rename an existing run.
3. **Isolation is explicit.** Any non-default target uses
   `artifacts/runs/<target-id>/<run-id>` and `target-id:run-id` logical keys.
   The caller must opt in; there is no implicit fan-out.
4. **Capabilities are evidence-bounded.** A capability is true only if the
   receipt justifies it and the backend is implemented. Hardware, tracing and
   HAM stay false. Optional features can never become a dependency of a core
   run.
5. **No import-time side effects.** Configuration is read only inside
   `default_registry_from_receipt`; importing the module is safe for every
   existing host test and CLI path.
6. **Live and replay stay distinct.** Target descriptors do not change
   `data_mode`; a registered target is not evidence that it was reached.

## Exact minimal wiring for the files owned elsewhere

The abstraction is useful only after the following small, additive changes.
They are listed here instead of being made in code this task does not own.

1. **Feature flag.** Add an explicit setting, for example
   `RL_MULTI_TARGET=0`, in the host settings. Default `0`. When it is `0`, never
   construct an additional registry or read an additional receipt.
2. **Registry construction at startup.** Always build the compatibility
   registry with `targets.default_registry_from_receipt(root / "artifacts/env/target-local.json")`.
   When the flag is `1`, read additional explicit target files and
   `register` them. Do not scan the network or infer targets from `vmrun`.
   A duplicate/alias error is a startup configuration error, not a fallback.
3. **`RunManager` target selection.** Add an optional `target_id` argument to
   the run-start path, defaulting to `"default"`. Resolve it with
   `registry.require(target_id)` so unknown or disabled targets return a bounded
   400/503 before any run state is created.
4. **Run paths.** Replace direct use of `self.runs_root` for new run creation
   with `targets.TargetStateLayout(self.runs_root, target_id).run_directory(run_id)`.
   For `default` this is exactly today's path. Persist `target_id` in the run
   metadata and require it when adopting a directory after restart.
5. **Backend factory.** Keep `live.default_backend()` for `default`. For another
   target, construct the prepared `LiveTargetSpec` from that target's receipt and
   wrap the resulting backend with `targets.adapt_live_backend(backend, descriptor)`.
   Never let one target's runner/spec be reused for another id.
6. **Stream and report keys.** Use `TargetStateLayout.event_stream_key(run_id)`
   and `report_key(run_id)` in the API/SSE and report lookup. For `default` these
   return the raw run id, so existing clients and `Last-Event-ID` semantics do
   not change. For other targets the prefix prevents a cross-target cursor or
   report collision. Include `target_id` in API responses so the UI can show
   which target a run belongs to.
7. **Comparisons and adoption.** Only compare runs with the same `target_id`.
   On restart, adopt a run only if its persisted target matches the registry
   entry and its transport can confirm the original run identity. Never fall
   back to another target.
8. **Disabled/unsupported surfaces.** If a target is disabled or its sensor
   backend is not implemented, the API must show the real reason and must not
   start a run. Do not present a placeholder as working.

## HOST_ONLY verification

`host/tests/test_targets.py` covers the whole new module with synthetic
receipts and fakes. It never reads `artifacts/env/target-local.json`, never
prints a fingerprint, and never contacts SSH, a VM or a gateway. The checks
include:

- registry duplicate and endpoint/VM-identity alias rejection,
- single-target `default` compatibility with the real receipt key shape,
- capability discovery and secret non-echo,
- default and isolated run paths / stream keys,
- virtual sensor availability and unsupported sensor reasons,
- `TransportProtocol` conformance of the adapter around the existing
  `live.LiveBackend` class.

Run:

```cmd
cd host
..\.venv\Scripts\python.exe -m pytest tests/test_targets.py -q
```

Result for this task: `27 passed` (HOST_ONLY). This is not evidence of a second
target.

## Validation required before any multi-target claim

1. User approval and lawful resources: second QNX VM image or board, RAM/disk
   budget, QNX licence, network address and host-key approval.
2. Real second-target backend and receipt; `default` run path and keys verified
   unchanged.
3. Two independent live runs with distinct run ids, distinct stream cursors and
   distinct reports; one target's gateway loss must not disturb the other.
4. Restart/adoption test proving a run cannot move between targets.
5. UI demonstrates target selection and keeps LIVE_QNX versus REPLAY distinct.
6. Record actual commands, exit codes and artifacts. Until then the status is
   `NOT_RUN`.
