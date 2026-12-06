# QEMU QNX target (QA-06)

**Status: image build PASS, boot PASS, sshd transport PASS, authenticated SSH
BLOCKED on the owner's first host-key approval, deploy/smoke/C02 NOT_RUN.**
This is a separate target from the VMware guest. It does not change the VMware
receipt, VMX audit, SSH alias, deployment or evidence paths.

The QEMU image contains QNX components and stays local under the git-ignored
`tools/qemu-images/` directory. QEMU itself stays under the git-ignored
`tools/qemu/` directory. Neither is redistributed.

## Isolation

| Item | Value |
| --- | --- |
| Host accelerator | WHPX attempted first; the guest did not boot, so TCG was used |
| Memory | 1024 MiB |
| vCPUs | 2 |
| Networking | QEMU user-mode `hostfwd=tcp:127.0.0.1:2222-:22`; observed listener `127.0.0.1:2222`; no bridge, no LAN exposure |
| QEMU version | `QEMU emulator version 11.1.0 (v11.1.0-12130-ge470268ff4)` |
| Guest | QNX 8.0.0 x86_64, hostname `rl-qemu` |
| Account | non-root `rluser`; its authorized key is embedded during image build |
| Administrator rights | none used |

## Commands

The runner owns the fixed commands. From the repository root:

```powershell
.\.venv\Scripts\python.exe scripts\rl.py qemu-bringup
```

`qemu-bringup` invokes the SDK's own builder with the SDK initialized in the
same process. Paths below are relative to the project root except `<SDK>`:

```cmd
call <SDK>\qnxsdp-env.bat >nul 2>&1 && cd /d <project>\tools\qemu-images\qnx800-x86_64 && mkqnximage --type=qemu --arch=x86_64 --cpu=2 --ram=1G --hostname=rl-qemu --users=rluser/- --sshd-pregen=yes --noprompt --build=all
```

The runner then starts the following QEMU process, records the boot log under
`artifacts/qemu/logs/`, reads the SSH banner, records the owner-approval
candidate, and stops the process again. The line below shows root-relative
paths; the runner resolves them to absolute paths under the project root.

```text
tools/qemu/qemu-system-x86_64.exe -name resiliencelab-qemu -machine accel=tcg -cpu max -smp 2 -m 1024 -kernel tools/qemu-images/qnx800-x86_64/output/ifs.bin -drive file=tools/qemu-images/qnx800-x86_64/output/disk-qemu,if=ide,format=raw,id=drv0 -netdev user,id=net0,hostfwd=tcp:127.0.0.1:2222-:22 -device virtio-net-pci,netdev=net0,mac=52:54:00:52:4c:51 -display none -serial file:artifacts/qemu/logs/qemu-serial.log -monitor none -qmp tcp:127.0.0.1:4444,server,nowait -no-reboot -pidfile artifacts/qemu/qemu.pidfile
```

WHPX failed on this host with `WHPX: Unexpected VP exit code 4` and no guest
progress; TCG booted in about 3.0 s. This is a QEMU timing, not hardware or
VMware evidence.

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

Image build session `20261206T104106Z-f25a0cb4`; final bring-up session
`20261206T104317Z-4f562531`; receipt
`artifacts/baseline/p0-g3/qemu-bringup.json`.

| Stage | Result | Detail |
| --- | --- | --- |
| Image build | PASS | `mkqnximage` exit 0 in session `20261206T104106Z-f25a0cb4`; IFS and disk SHA-256 recorded in `artifacts/qemu/image-build.json`; the final bring-up verified and reused that image |
| Boot | PASS | TCG, 3.0 s to the SSH forward; WHPX failed and was not silently reported as used |
| sshd transport | PASS | Loopback forward returned `SSH-2.0-OpenSSH_10.4` |
| First host-key approval | BLOCKED | Candidate recorded; no owner approval exists yet |
| Authenticated SSH | NOT_RUN | Not attempted before approval |
| Deploy | NOT_RUN | Requires approved host-key pin |
| Smoke probes | NOT_RUN | Requires deploy |
| C02 protected crash | NOT_RUN | Requires deploy |
| Clean stop | PASS | The runner's recorded QEMU process was stopped; no QEMU process remained |

An unconfigured diagnostic OpenSSH client failed at the transport layer with
`Corrupted MAC on input`, the same class of issue recorded for the VMware
guest. The project's fixed `Ciphers=aes256-ctr` and
`MACs=hmac-sha2-256-etm@openssh.com` profile is configured for the authenticated
QEMU path, but it is **not verified** until the approval gate is passed.

## Host-key approval

The candidate is not a trust-on-first-use observation. `mkqnximage` generated
the Ed25519 host key into the image with `--sshd-pregen=yes`; the runner checked
that the image private key derives the public candidate and that the data build
includes that private key. The live check is limited to the plaintext SSH
banner because no authenticated SSH is allowed before approval.

- Candidate: `artifacts/qemu/approval/candidate-host-ed25519.txt`
- Exact fingerprint: recorded locally in
  `artifacts/baseline/p0-g3/qemu-bringup.json`; it is not reproduced in this
  public document.
- Approval writes: `artifacts/qemu/qemu-known-hosts` and
  `artifacts/qemu/host-key-approval.json`.

The owner must compare the candidate fingerprint with the image/guest console
or another out-of-band source and then run this one-line approval:

```powershell
.\.venv\Scripts\python.exe scripts\rl.py qemu-pin --approver <owner-label>
```

After approval, the remaining stages are:

```powershell
.\.venv\Scripts\python.exe scripts\rl.py qemu-deploy
.\.venv\Scripts\python.exe scripts\rl.py qemu-smoke
.\.venv\Scripts\python.exe scripts\rl.py qemu-c02
.\.venv\Scripts\python.exe scripts\rl.py qemu-stop
```

`qemu-deploy`, `qemu-smoke` and `qemu-c02` refuse to run without both the pin
and its matching approval record. Authenticated SSH uses
`StrictHostKeyChecking=yes` and the approved `UserKnownHostsFile`; a live key
mismatch fails closed.

## Capability reporting

`host/resiliencelab/targets.py` exposes `qemu_descriptor_from_files()` and
`qemu_capabilities()`. Every `qemu_*` capability is false unless the bring-up
receipt or approval record contains the JSON literal `true`. The descriptor is
disabled until boot and owner approval are both recorded; `ssh` becomes true
only after authenticated SSH is recorded, and the deployed/smoke/C02 flags
remain false until those stages actually pass. No QEMU capability is
hard-coded true.

## Non-claims

- No authenticated SSH, deployment, probe run or crash case was executed on
  this target in this session.
- The VMware target was not modified, rebuilt, powered off or deleted.
- No bridged or LAN-exposed networking, administrator rights or host security
  change was used.
- QEMU/TCG timings are not hardware real-time results and are not VMware
  results.
- The QNX image and QEMU binaries are local, git-ignored and not redistributed.
