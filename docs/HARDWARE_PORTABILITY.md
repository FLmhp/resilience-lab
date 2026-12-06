# Hardware portability preparation (P2-04)

**Status: HOST_ONLY design note.** This document records the real prerequisites
for moving the target side from the pinned VMware guest to a physical QNX 8.0
board. No physical QNX hardware has been obtained, booted, reached over SSH or
executed. Nothing in this repository has been validated on hardware.

The repository already separates the host package from the SSH runner. That
seam is usable, but several configuration values and receipt checks are
explicitly VMware-shaped and must change before a board can be treated as a
target. This page lists both the portable seams and the concrete work items.

## What is VMware-specific today

| Area | File pointer | Why it is VMware-only |
| --- | --- | --- |
| Target receipt | `scripts/rl_target.py` (`RECEIPT_PATH`, `_read_target`) | Requires `vmx`, an absolute Windows `.vmx` path, `ip`, SSH `port`, `host_fingerprint` and `scp_mode`. |
| VM identity | `scripts/rl_target.py` (`_check_vmx`) | Asserts the VMX is a regular, non-linked file and checks VMware NAT settings (`ethernet*.present`, `ethernet*.connectionType`). |
| VM lifecycle | `scripts/rl_target.py` (`_check_vm_running`), `scripts/rl_host.py` (`vmrun_path`) | Uses `vmrun -T ws list`; a board has no `vmrun` process. |
| SSH alias | `scripts/rl_target.py` (`_check_ssh_alias`) | Requires the alias to resolve directly to the receipt endpoint and forbids `HostKeyAlias` indirection. Reusable, but the endpoint is currently a VMware NAT address. |
| Runner configuration | `scripts/rl_config.py` (`DEFAULTS`, `load_config`) | Pins `HOST_OS=windows`, `QNX_ARCH=x86_64`, `QNX_COMPILER_TARGET=gcc_ntox86_64` and `QNX_VM_TYPE=vmware`; the loader rejects other values. |
| Build variant | `target/Makefile` | Hard-codes `VARIANT := -Vgcc_ntox86_64`; `CC`/`CXX` come from `$(QNX_HOST)/usr/bin`. |
| Gateway reachability | `scripts/rl_target.py` (`T06_GATEWAY_PORT`, `open_live_gateway`), `host/resiliencelab/live.py` (`LiveBackend`), `host/resiliencelab/gateway.py` (`DEFAULT_GATEWAY_PORT`) | The gateway binds `127.0.0.1:8765` on the target and is reached through an SSH local forward. This is transportable as long as the board's `sshd` allows local forwarding. |
| Documentation baseline | `README.md` (architecture, measured results, requirements), `docs/environment.md` | Records a VMware Workstation guest (2 vCPU, 2048 MiB) and explicitly says the numbers are not hardware real-time guarantees. |

The host package itself does not call the VMware API. Only the Windows runner
under `scripts/` does. `host/resiliencelab/live.py` imports the audited runner
lazily and consumes its `LiveTargetSpec`; it does not start a VM.

## Real prerequisites for a physical QNX 8.0 target

1. **Board BSP and boot image.** A legally obtained QNX SDP 8.0 with the BSP for
   the exact board/SoC. The BSP must provide startup code, the board's UART,
   network and storage drivers, and a bootable IFS. The current repository has
   no BSP/IFS build pipeline; `target/Makefile` builds application binaries, not
   an OS image. Build the IFS with the board BSP tooling separately and keep it
   outside this repository.
2. **Console and boot control.** Serial (or equivalent) console access for the
   first boot, network configuration and recovery. Automated `vmrun` start/stop
   does not exist for a board; power and boot control need an approved manual or
   lab mechanism.
3. **Networking.** A working NIC driver and a stable address (static is
   preferable for a pinned target). The host needs routable access to the
   board's SSH port.
4. **SSH server and account.** An `sshd` on the board, a non-root project
   account, and either an SFTP subsystem or legacy SCP. The existing receipt
   records `scp_mode` as `sftp` or `legacy`; both must be available or one must
   be explicitly tested.
5. **SSH forwarding.** `AllowTcpForwarding yes` (or an equivalent explicit
   policy) because `rl-gateway` is reached through a local forward. If forwarding
   is disabled, the TCP transport is unavailable; the `--stdio` fallback is a
   separate, already-recorded path and is not a board validation.
6. **Host-key pinning.** The board's SSH host key must be verified out of band
   and pinned locally. Never trust a new key on first use. The local pin and
   receipt are private, ignored files; do not publish them.
7. **Writable filesystem.** A mounted QNX6 (or board-supported) partition with a
   project directory writable by the account, plus enough free space for a
   deployment and run budget. `scripts/rl_target.py` checks `df -k` and refuses a
   low-space deployment; the recorded reserve is 2048 KiB with an estimated
   2048 KiB per run. The optional `data_device` pin (`/dev/hdNtN`) makes a
   missing mount fail closed instead of writing into the parent filesystem.
8. **QNX runtime libraries.** The deployed binaries need the board's QNX libc,
   socket library and OpenSSL/libcrypto. The gateway links `-lsocket -lcrypto`;
   the supervisor links `-lcrypto`; the workloads use POSIX threads, message
   passing, `posix_spawn` and `waitpid`.
9. **Priority and tracing privileges.** The project account needs whatever
   rights the board requires for the tested scheduling policy. Tracing
   (`tracelogger`, kernel trace buffer) and HAM (`ham`/`hamt`) are optional
   capabilities; they are not implemented here and must be shown as unavailable
   unless a real privileged path is verified. Do not assume root.
10. **Toolchain for the board architecture.** Build with the BSP's target
    variant instead of `gcc_ntox86_64`, for example `-Vgcc_ntoaarch64le` for a
    64-bit ARM board. Keep the driver/mode pair consistent: `q++.exe` needs no
    `-lang-c++`, while `qcc.exe` needs `-lang-c++`. `scripts/rl_build.py` already
    selects that pair and passes `RL_CXX_DRIVER`, `RL_CXX_MODE` and
    `RL_BUILD_DIR` into the build, but `scripts/rl_config.py` currently rejects a
    non-x86_64 `QNX_ARCH` and a non-VMware `QNX_VM_TYPE`.

## Compile parameters and where they live

| Variable | Current value / source | Hardware change |
| --- | --- | --- |
| `CC` | `$(QNX_HOST)/usr/bin/qcc.exe` (`target/Makefile`) | Keep the SDP path from the board BSP environment. |
| `CXX` | `$(QNX_HOST)/usr/bin/$(CXX_DRIVER)` (`target/Makefile`) | `CXX_DRIVER` is supplied by `scripts/rl_build.py` as `q++.exe` or `qcc.exe`. |
| `VARIANT` | `-Vgcc_ntox86_64` (`target/Makefile`) | Replace with the board's `gcc_nto<arch>` variant. |
| `CXX_MODE` | Empty for `q++.exe`, `-lang-c++` for `qcc.exe` (`scripts/rl_build.py`) | No change if the driver pair is preserved. |
| `WARN` | `-Wall -Wextra` (`target/Makefile`) | No change. |
| Language | `-std=gnu17`, `-std=c++17`, `-std=gnu++17` (`target/Makefile`, `target/sdv.mk`) | No change. |
| Libraries | `-lsocket -lcrypto` for the gateway, `-lcrypto` for the supervisor (`target/sdv.mk`) | Must exist in the board's QNX runtime image. |
| Include paths | `-I target -I target/common -I target/vendor` (`target/sdv.mk`) | No change. |
| Build output | `RL_BUILD_DIR` from `scripts/rl_build.py` | No change; keep it relative to the repository for evidence. |

## Portable seams already present

- `host/resiliencelab/targets.py` defines `TargetDescriptor` with a `kind`
  (`vmware_qnx`, `qemu_qnx`, `hardware_qnx`), architecture, QNX version,
  transport, capabilities, endpoint and enabled flag. It also defines
  `TargetRegistry` alias rejection, `TransportProtocol`,
  `SensorBackend` (virtual implemented; resource-manager and hardware
  unsupported), receipt capability discovery and isolated per-target state
  names.
- `host/resiliencelab/live.py` (`LiveBackend`) consumes a prepared
  `LiveTargetSpec`; `targets.LiveBackendTransport` adapts its
  `open`/`attach`/`health` methods to the new `TransportProtocol`. The audited
  SSH runner remains the only code that opens SSH or SCP.
- `host/resiliencelab/gateway.py` is a wire-protocol client. Its
  `DEFAULT_GATEWAY_PORT` is `8765`; only the socket transport needs the SSH
  forward. `StdioTransport` is an existing alternative.
- The target-side gateway and workloads are ordinary QNX ELF binaries, not
  VMware artifacts. They are the part most likely to port unchanged after a
  rebuild for the board architecture.

## Blocking changes outside this task

These are not edited here because their files are owned elsewhere:

1. `scripts/rl_config.py` must allow the board architecture and a non-VMware
   target type, or a separate hardware config path must be introduced.
2. `scripts/rl_target.py` must accept a hardware receipt without `vmx` and
   replace `_check_vmx`/`_check_vm_running` with board-specific readiness checks
   (manual or lab-power control, reachability, pinned host key, writable mount).
3. `host/resiliencelab/live.py`, `host/resiliencelab/orchestrator.py` and
   `host/resiliencelab/api.py` need a backend factory keyed by
   `targets.TargetDescriptor` and a `target_id` on runs. See
   `docs/MULTI_TARGET.md` for the exact minimal wiring.
4. A board BSP/IFS build and deployment path must exist and be evidenced before
   any hardware claim. It is absent today.

## Explicit non-claims

- **No hardware was validated.** No board was purchased, booted, reached over
  SSH, deployed to or measured. The repository's live evidence remains a VMware
  QNX 8.0.0 x86_64 guest.
- **No functional-safety certification.** Nothing here is certified to
  ISO 26262, IEC 61508, IEC 62304 or any other functional-safety standard.
- **No hard real-time guarantee.** The VMware guest numbers were already not a
  hardware guarantee; a board's timing depends on its clock, interrupt latency,
  cache, thermal state and scheduling configuration. Do not present host or
  guest percentiles as a real-time bound.
- **No QEMU portability claim.** `qemu_qnx` is a descriptor value. The separate QEMU/TCG target was executed for QA-06 on the final build (deploy, smoke, 10/10 protected C02, and B01/B02/C01/D01/D02 once each), but that is cross-validation, not a portability result, and it does not change this document's hardware non-claim. QEMU timings are software emulation.
- **No sensor, tracing or HAM capability.** Only the virtual workload sensor
  backend is implemented; tracing and HAM remain optional/unavailable.

## HOST_ONLY evidence

The portability boundary is covered by `host/tests/test_targets.py`, which uses
synthetic receipt dictionaries and no network. It checks descriptor/registry
validation, endpoint and VM-identity alias rejection, the single-target default,
capability discovery, state isolation, sensor availability and transport
protocol conformance. Run it with:

```cmd
cd host
..\.venv\Scripts\python.exe -m pytest tests/test_targets.py -q
```

That command is HOST_ONLY; it does not contact a target.
