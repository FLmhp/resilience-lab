# QEMU QNX target (QA-06)

**Status: image build PASS, boot PASS, authenticated SSH PASS, deploy PASS,
smoke PASS, protected crash PASS once in three C02 attempts on the current
build (the other two ended `run-incomplete`) with an independent verifier
verdict.**
This is a separate target from the VMware guest. It does not change the VMware
receipt, VMX audit, SSH alias, deployment or evidence paths.

The QEMU image contains QNX components and stays local under the git-ignored
`tools/qemu-images/` directory. QEMU itself stays under the git-ignored
`tools/qemu/` directory. Neither is redistributed.

## Isolation

| Item | Value |
| --- | --- |
| Host accelerator | WHPX attempted first; it failed, so TCG was used |
| Memory | 1024 MiB |
| vCPUs | 3 (see the timing note below; 2 vCPU reproducibly fails C02 under TCG) |
| Networking | QEMU user-mode `hostfwd=tcp:127.0.0.1:2222-:22`; observed listener `127.0.0.1:2222`; no bridge, no LAN exposure |
| QEMU version | `QEMU emulator version 11.1.0 (v11.1.0-12130-ge470268ff4)` |
| Guest | QNX 8.0.0 x86_64, hostname `rl-qemu` |
| Account | non-root `rluser`; its authorized key is embedded during image build |
| Administrator rights | none used |

The original bring-up used 2 vCPUs. The frozen `fusion-crash` protected preset
reproducibly aborted at 2 vCPUs: the restarted Fusion generation lost the
150 ms heartbeat teardown window and was killed, so the supervisor reported
`run-incomplete`. With 3 vCPUs the same image, build and release complete the
protected case, though even at 3 vCPUs two of three C02 attempts on the current
build ended `run-incomplete`. Three vCPUs are the minimum passing configuration
under TCG; the guest remains at 1024 MiB. This is a deliberate deviation from
the initial 2-vCPU guideline: if 2 vCPUs are mandatory, the honest C02 result
is FAIL, not the one PASS recorded below. The 2-vCPU failure evidence is
sessions `20261206T110851Z-a3cf40e6` and `20261206T111108Z-4b54e0b9`.

## Commands and lifetime

From the repository root:

```powershell
.\.venv\Scripts\python.exe scripts\rl.py qemu-bringup
.\.venv\Scripts\python.exe scripts\rl.py qemu-deploy
.\.venv\Scripts\python.exe scripts\rl.py qemu-smoke
.\.venv\Scripts\python.exe scripts\rl.py qemu-c02
.\.venv\Scripts\python.exe scripts\rl.py qemu-stop
```

`qemu-bringup` invokes the SDK's own builder with the SDK initialized in the
same process. Paths below are relative to the project root except `<SDK>`:

```cmd
call <SDK>\qnxsdp-env.bat >nul 2>&1 && cd /d <project>\tools\qemu-images\qnx800-x86_64 && mkqnximage --type=qemu --arch=x86_64 --cpu=3 --ram=1G --hostname=rl-qemu --users=rluser --sshd-pregen=yes --noprompt --clean --build=all
```

`--clean` regenerates the image files, including the data shadow file, and the
runner removes the stale data disk before rebuilding. The local
`local/misc_files/shadow` entry is `rluser:!` (a locked password). This is
required because QNX `pam_qnx.so` returns `PAM_USER_UNKNOWN` when the account
has no shadow line; without the locked entry sshd accepts the public key and
then closes the session during PAM account management. Password login remains
disabled.

The runner starts the following QEMU process. The line shows root-relative
paths; the runner resolves them to absolute paths under the project root.

```text
tools/qemu/qemu-system-x86_64.exe -name resiliencelab-qemu -machine accel=tcg -cpu max -smp 3 -m 1024 -kernel tools/qemu-images/qnx800-x86_64/output/ifs.bin -drive file=tools/qemu-images/qnx800-x86_64/output/disk-qemu,if=ide,format=raw,id=drv0 -netdev user,id=net0,hostfwd=tcp:127.0.0.1:2222-:22 -device virtio-net-pci,netdev=net0,mac=52:54:00:52:4c:51 -display none -serial file:artifacts/qemu/logs/qemu-serial.log -monitor none -qmp tcp:127.0.0.1:4444,server,nowait -no-reboot -pidfile artifacts/qemu/qemu.pidfile
```

WHPX failed on this host with `WHPX: Unexpected VP exit code 4` and no guest
progress; TCG booted in about 3.0 s. This is a QEMU timing, not hardware or
VMware evidence.

Lifetime is explicit: after an approved pin exists, `qemu-bringup` leaves the
guest running so `qemu-deploy`, `qemu-smoke` and `qemu-c02` reuse it;
`qemu-deploy` and the probe commands also start the guest if it is absent.
`qemu-stop` stops only the recorded QEMU PID and updates the bring-up receipt.
Without an approved pin, `qemu-bringup` stops the guest and reports the
approval item instead of authenticating.

Boot log excerpt (`artifacts/qemu/logs/qemu-serial.log`):

```text
---> Starting Networking
---> Starting sshd
---> Starting misc

To exit QEMU, type <ctrl>a x

Process count:22
Startup complete
QNX rl-qemu 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64
```

## Results

Canonical image-build/bring-up session `20261206T113111Z-827d276c`; receipt
`artifacts/baseline/p0-g3/qemu-bringup.json`. The build ran with `--clean` and
recorded IFS, disk and shadow hashes in `artifacts/qemu/image-build.json`.

| Stage | Result | Detail |
| --- | --- | --- |
| Image build | PASS | `mkqnximage` exit 0; IFS and disk SHA-256 recorded in `artifacts/qemu/image-build.json` |
| Boot | PASS | TCG, 3.0 s to the SSH forward; WHPX failed and was not silently reported as used |
| sshd transport | PASS | Loopback forward returned `SSH-2.0-OpenSSH_10.4` |
| Authenticated SSH | PASS | Owner-approved Ed25519 pin, `uname -a` returned QNX; session `20261206T113111Z-827d276c` |
| Deploy | PASS (initial bring-up, superseded) | Build `20261206T095529Z-f60ac6a6`, 14 files, download hash verify; session `20261206T113220Z-8fb274d0`. The current build's deploy is in the re-run below. |
| Smoke probes | PASS | P00-P07, including P03 and P05 variants; session `20261206T113237Z-7ecd31f4` |
| C02 protected crash | PASS (initial bring-up, superseded) | Session `20261206T113253Z-b7a0adeb`; run id `6b68d45d-358d-4a4e-b463-adce6a8f85ab`; independent verifier verdict `PASS`; recovery 229.992 ms on the older build. The current build's three attempts are below. |
| Clean stop | PASS | Recorded PID stopped; no QEMU process remained |

C02 independent verdict detail from `artifacts/qemu/qemu-c02.json` (the one
PASS on build `20261206T134007Z-6ce91bd9`): 2,635 events, 1,233,876 bytes,
1200/1200 cycles, no reasons, `control.deadline_miss_rate=0`,
`control.valid_output_rate=1`, `telemetry.required_dropped=0`,
`recovery.duration_ms=190.624` (limit 500). The events SHA-256 is
`fe9aedbee9c6bfe89d06f62938e3127c93ff4c71edea180b9fcaa3254bf41547`.
The earlier 229.992 ms result on build `20261206T095529Z-f60ac6a6` is kept as
superseded history in `docs/STATUS.md`; `qemu-c02-r1.json` and
`qemu-c02-r2.json` record the two `run-incomplete` attempts on the current
build. These are QEMU TCG timings, not hardware or VMware results.

## Host-key approval

The candidate was not a trust-on-first-use observation. `mkqnximage`
generated the Ed25519 host key into the image with `--sshd-pregen=yes`; the
runner checked that the image private key derives the public candidate and
that the data build includes that private key.

- Candidate: `artifacts/qemu/approval/candidate-host-ed25519.txt`
- Pin: `artifacts/qemu/qemu-known-hosts`
- Approval record: `artifacts/qemu/host-key-approval.json`
- Approved fingerprint: `SHA256:HnlU4Y+SXmb5BUspet0XdP2Gms/VwOd0pG+A2EBtBmA`
- Approver label: `owner`

The approval was recorded with:

```powershell
.\.venv\Scripts\python.exe scripts\rl.py qemu-pin --approver owner
```

Authenticated SSH uses `StrictHostKeyChecking=yes` and the approved
`UserKnownHostsFile`; a live key mismatch fails closed. The pin contains one
entry, `[127.0.0.1]:2222`.

## Capability reporting

`host/resiliencelab/targets.py` exposes `qemu_descriptor_from_files()` and
`qemu_capabilities()`. Every `qemu_*` capability is false unless the bring-up
receipt or approval record contains the JSON literal `true`. The descriptor is
disabled until boot and owner approval are both recorded; `ssh` becomes true
only after authenticated SSH is recorded, and the deployed/smoke/C02 flags
remain false until those stages actually pass. No QEMU capability is
hard-coded true.

## Non-claims

- The target uses QEMU/TCG software emulation with three vCPUs; it is not
  hardware, a real-time system or VMware evidence. The initial 2-vCPU
  configuration failed C02 reproducibly with the documented teardown race.
- The VMware target was not modified, rebuilt, powered off or deleted.
- No bridged or LAN-exposed networking, administrator rights or host security
  change was used.
- QEMU/TCG timings are not hardware real-time results and are not VMware
  results.
- The QNX image and QEMU binaries are local, git-ignored and not redistributed.

## Re-run on the FIX-010 build (2026-12-06)

The build `20261206T134007Z-6ce91bd9` (15 release files including
`contract-p1.ndjson`) was deployed to the same 3-vCPU, 1 GiB TCG guest.

| Step | Session | Result |
| --- | --- | --- |
| `qemu-deploy` | `20261206T135553Z-645440a4` | PASS, 15 files, download hash verify |
| `qemu-smoke` | `20261206T135643Z-fd68f9ce` | PASS, P00-P07 |
| `qemu-c02` 1 | `20261206T135710Z-36b31a28` | FAIL `run-incomplete`: Control 1185/1200, 15 skipped, 21 misses; Fusion killed by signal 9 |
| `qemu-c02` 2 | `20261206T135744Z-aa05a3e4` | FAIL `run-incomplete`: Control 1200/1200, 1 miss; Fusion killed by signal 9 |
| `qemu-c02` 3 | `20261206T135816Z-4ec8047e` | PASS, run `73d28e6f-e735-4928-b1fb-3af4bb5c608b`, 2,635 events, recovery 190.624 ms |
| `qemu-stop` | `20261206T135845Z-cabf547d` | PASS, QEMU stopped |

Two of three protected C02 runs still failed at 3 vCPU with the same
`run-incomplete` signature as the earlier 2-vCPU failures: the restarted Fusion
generation was killed after losing the heartbeat teardown window. This makes
QEMU TCG a valid but non-deterministic second target; it is not part of the
VMware matrix, and no QEMU timing is a hardware result. The PASS receipt is
`artifacts/qemu/qemu-c02.json`; the FAIL sessions above retain their own
evidence logs.
