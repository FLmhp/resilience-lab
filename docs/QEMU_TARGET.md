# QEMU QNX target (QA-06)

**Status: image build PASS, boot PASS, authenticated SSH PASS. On the final
committed-tree build `20261206T153409Z-9498a1a7` and the rebuilt 512 MiB data
image, deploy and smoke PASS, the protected C02 crash case PASS 10 of 10
consecutive attempts with independent verifier verdicts, and each of B01, B02,
C01, D01 and D02 PASS once. The earlier 1-of-3 C02 result was a target
teardown-ordering defect (FIX-011), not TCG non-determinism; the pre-fix runs
and the earlier 64 MiB image series are retained as history.**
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
| vCPUs | 3 (fixed configuration; 2 vCPU was not retested after the teardown fix) |
| Networking | QEMU user-mode `hostfwd=tcp:127.0.0.1:2222-:22`; observed listener `127.0.0.1:2222`; no bridge, no LAN exposure |
| QEMU version | `QEMU emulator version 11.1.0 (v11.1.0-12130-ge470268ff4)` |
| Guest | QNX 8.0.0 x86_64, hostname `rl-qemu` |
| Account | non-root `rluser`; its authorized key is embedded during image build |
| Administrator rights | none used |

The fixed target runs at 3 vCPUs and 1024 MiB. The original bring-up used 2
vCPUs; those sessions (`20261206T110851Z-a3cf40e6`,
`20261206T111108Z-4b54e0b9`) ended `run-incomplete` on the earlier build. After
the teardown-ordering fix described below, 2 vCPU was not retested, so this
document makes no claim that 2 vCPU passes. The fix itself is independent of
vCPU count: it keeps the Fusion heartbeat alive through evidence dump, summary
report and process exit instead of stopping it before that work.

## Commands and lifetime

From the repository root:

```powershell
.\.venv\Scripts\python.exe scripts\rl.py qemu-bringup
.\.venv\Scripts\python.exe scripts\rl.py qemu-deploy
.\.venv\Scripts\python.exe scripts\rl.py qemu-smoke
.\.venv\Scripts\python.exe scripts\rl.py qemu-c02
.\.venv\Scripts\python.exe scripts\rl.py qemu-b01
.\.venv\Scripts\python.exe scripts\rl.py qemu-b02
.\.venv\Scripts\python.exe scripts\rl.py qemu-c01
.\.venv\Scripts\python.exe scripts\rl.py qemu-d01
.\.venv\Scripts\python.exe scripts\rl.py qemu-d02
.\.venv\Scripts\python.exe scripts\rl.py qemu-stop
```

`qemu-c02` and its `qemu-b01`/`qemu-b02`/`qemu-c01`/`qemu-d01`/`qemu-d02`
siblings run the same frozen experiment files, modes and supervisor presets as
the host matrix rows. Each downloads exactly one `events.ndjson`, checks the
terminal marker, bytes, event count and SHA-256, and stores the host verifier
verdict in `artifacts/qemu/qemu-<case>.json`. The QEMU runner does not claim
the other matrix rows (N01, E01-E05) or the three-round formal matrix; those
remain VMware/host matrix work.

`qemu-bringup` invokes the SDK's own builder with the SDK initialized in the
same process. Paths below are relative to the project root except `<SDK>`:

```cmd
call <SDK>\qnxsdp-env.bat >nul 2>&1 && cd /d <project>\tools\qemu-images\qnx800-x86_64 && mkqnximage --type=qemu --arch=x86_64 --cpu=3 --ram=1G --data-size=510 --hostname=rl-qemu --users=rluser --sshd-pregen=yes --noprompt --clean --build=all
```

The data size is a named constant, `DATA_SIZE_MIB = 510` in
`scripts/rl_qemu.py`, passed as `--data-size` (extra MiB beyond the initial
partition) and checked in the image `options` file. It targets about 512 MiB
total: the rebuilt guest reports `df -k /data` = 524,860 KiB total (512.56 MiB),
506,528 KiB free, 4% used. The previous 60 MiB-extra image reported 64,028 KiB
total and hit the 4096 KiB admission guard; its `disk-qemu`, `ifs.bin`,
`options`, `image-build.json`, approved host-key pin and bring-up receipt are
backed up unchanged at
`tools/qemu-images/backup-20261206T160124Z-64mib/` (git-ignored, not deleted).
The new build receipt is `artifacts/qemu/image-build.json`, with
`options.data_size_mib: 510`, `exit_code: 0`, `reused: false`, an IFS SHA-256 of
`5900340980e9f44843f93105b12070aa3c11ef96ea54dbe8510aa045c0b856f5`, a data-disk
SHA-256 of `b5f411618393cb29909e44587c3d368e8e55aa7e5e51a57c739eff7dcc572132` and a
shadow SHA-256 of `59508b0c6a9540b016d786e5d5661457b39d7f9a09fb0682410326024f3f8ff4`.
`mkqnximage` reused the pregenerated SSH host key, so the live fingerprint and
the owner-approved pin are unchanged.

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

C02 independent verdict detail from the FIX-010 build (history, superseded by
the fixed-runner section below): the one PASS in three attempts on build
`20261206T134007Z-6ce91bd9` had 2,635 events, 1,233,876 bytes, 1200/1200
cycles, no reasons, `control.deadline_miss_rate=0`,
`control.valid_output_rate=1`, `telemetry.required_dropped=0`,
`recovery.duration_ms=190.624` (limit 500). The events SHA-256 is
`fe9aedbee9c6bfe89d06f62938e3127c93ff4c71edea180b9fcaa3254bf41547`.
The two `run-incomplete` attempts are retained in `qemu-c02-r1.json` and
`qemu-c02-r2.json`; their raw supervisor logs remain under the session
directories. The earlier 229.992 ms result on build
`20261206T095529Z-f60ac6a6` is also kept as history. These are QEMU TCG
timings, not hardware or VMware results.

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
  hardware, a real-time system or VMware evidence. The earlier 2-vCPU sessions
  failed with the same incomplete-run symptom; 2 vCPU was not retested after
  the fix and is not claimed to pass.
- The 10/10 C02 result is one fixed build on one 3-vCPU TCG configuration. It
  is not a formal three-round matrix, a hardware result or a real-time
  guarantee.
- The VMware target was not modified, rebuilt, powered off or deleted.
- No bridged or LAN-exposed networking, administrator rights or host security
  change was used.
- QEMU/TCG timings are not hardware real-time results and are not VMware
  results.
- The QNX image and QEMU binaries are local, git-ignored and not redistributed.

## Final build series on the 64 MiB image (history)

This was the first run of build `20261206T153409Z-9498a1a7` on the original
64,028 KiB `/data` image. It is retained unchanged as history; the 4096 KiB
admission guard blocked C01/D01/D02 and the image was rebuilt larger without
deleting any guest evidence. The final series on the 512 MiB image follows.

| Step | Session | Result |
| --- | --- | --- |
| `qemu-bringup` | `20261206T154807Z-c1d2b8fc` | PASS, approved pin, authenticated SSH; QEMU left running |
| `qemu-deploy` | `20261206T154842Z-1a48efce` | PASS, 15 files, download hash verify |
| `qemu-smoke` | `20261206T154855Z-9c40125f` | PASS, P00-P07 |
| `qemu-c02` × 10 | `20261206T154918Z-77221161` through `20261206T155245Z-ee9ff1d6` | PASS 10/10, independent verifier verdicts |
| `qemu-b01` | `20261206T155316Z-93ec11f0` | PASS, run `091de557-d66b-4733-9241-97bc7f9aa6ce` |
| `qemu-b02` | `20261206T155339Z-89eb775e` | PASS, run `2085fc41-2e04-406f-aaf2-2ce6ff5651e0` |
| `qemu-c01` | `20261206T155402Z-f617baae` | BLOCKED `LOW_DISK` (3856 KiB free, 4096 required); no run started |
| `qemu-d01` | `20261206T155409Z-a2c38889` | BLOCKED `LOW_DISK`; no run started |
| `qemu-d02` | `20261206T155417Z-9a6f0b67` | BLOCKED `LOW_DISK`; no run started |

### Final 10-attempt C02 series

Ten consecutive `qemu-c02` invocations, no retries and no other guest work
between them. Every attempt exited `0`, completed the terminal marker, and its
downloaded `events.ndjson` was independently verified by the host verifier.

| # | Run id | Cycles completed/skipped | Miss rate | Recovery ms | Verdict |
| --- | --- | --- | --- | --- | --- |
| 1 | `652285d4-7193-47cc-b4a0-f8374d9ff6f4` | 1200/1200 | 0 | 190.81 | PASS |
| 2 | `febeb2aa-7961-4b87-a6e5-4e469bf0e434` | 1200/1200 | 0 | 188.339 | PASS |
| 3 | `087512a9-8795-4bcb-b7c7-e2ca0a4cb29b` | 1200/1200 | 0 | 229.87 | PASS |
| 4 | `dbf1e4e3-647c-4389-a3c3-9399311dcc75` | 1200/1200 | 0 | 231.618 | PASS |
| 5 | `eddf9656-9554-47ff-bf30-e02e9e2e5f1a` | 1200/1200 | 0 | 230.588 | PASS |
| 6 | `4988904d-b310-4aa5-b183-6c34bc7d14b3` | 1200/1200 | 0 | 230.109 | PASS |
| 7 | `5ed44f84-de1f-4072-b5f4-ecf2d41eb273` | 1200/1200 | 0 | 220.603 | PASS |
| 8 | `d78d63f3-542b-4f0b-9a75-e116801cd422` | 1200/1200 | 0 | 231.184 | PASS |
| 9 | `ad428365-7b03-497d-bb2a-2ff16d0daf5a` | 1200/1200 | 0 | 230.774 | PASS |
| 10 | `25118056-64e2-45f7-a447-b58e1576f723` | 1200/1200 | 0 | 208.737 | PASS |

Recovery duration: n = 10, min 188.339 ms, median 229.9895 ms, max 231.618 ms,
against the unchanged 500 ms limit. All ten completed 1200/1200 cycles with
0 miss rate and 1.0 valid-output rate. Every attempt was a separate supervisor
process, a separate run id and a separate verifier verdict; nothing was retried
or combined. Per-attempt receipts and logs are under
`artifacts/qemu/reliability/final-series-20261206T153409Z-9498a1a7/`; the
latest receipt is also `artifacts/qemu/qemu-c02.json`. Each attempt's
`events.ndjson` is retained locally under `artifacts/runs/<run_id>/`.

### Core rows

The QEMU runner supports the six core rows with the same frozen experiments,
modes and presets as the host matrix. B01 and B02 passed once each; C01, D02
and D01 did not reach a run because the 64 MiB `/data` volume had 3,856 KiB
free against the frozen 4,096 KiB admission guard. The runner refused before
spawning a workload, so these are `NOT_RUN`, not FAIL and not INVALID. The
refusals are recorded in `artifacts/qemu/qemu-c01.json`, `qemu-d01.json` and
`qemu-d02.json`; no result was fabricated or substituted. N01 and E01-E05 plus
the formal three-round matrix remain VMware/host work: the QEMU commands are
single-run smoke/probe/case checks, not matrix rounds, and no QEMU result is
entered in the VMware matrix. QEMU TCG timings remain software-emulation
measurements, not hardware or VMware results.

## Final build series on the 512 MiB image (final)

The image was rebuilt with `--data-size=510` and reported `df -k /data` =
524,860 KiB total (512.56 MiB), 506,528 KiB free, 4% used before the run, and
485,136 KiB free, 8% used after the full set. No `LOW_DISK` guard fired.

| Step | Session | Result |
| --- | --- | --- |
| `qemu-bringup` (image rebuild) | `20261206T160234Z-871c732b` | PASS, new image build exit 0, boot and authenticated SSH with the unchanged approved pin |
| `qemu-deploy` | `20261206T160405Z-7ce286c4` | PASS, build `20261206T153409Z-9498a1a7`, 15 files, download hash verify |
| `qemu-smoke` | `20261206T160422Z-32f18ee6` | PASS, P00-P07 |
| `qemu-c02` × 10 | `20261206T160443Z-f415423a` through `20261206T160811Z-e06b33c8` | PASS 10/10, independent verifier verdicts |
| `qemu-b01` | `20261206T160834Z-ee6254a8` | PASS, run `e45e1d30-13bb-46e0-b76a-417b20f8af17` |
| `qemu-b02` | `20261206T160857Z-2eaf3e11` | PASS, run `07e5783c-6573-4a34-9a14-046d5cc0426f` |
| `qemu-c01` | `20261206T160920Z-7c7b15d5` | PASS, run `2ecaf16f-a530-45e3-a90c-6ff767c7244a` |
| `qemu-d01` | `20261206T160943Z-9855f291` | PASS, run `aeedb1a5-1694-450c-8136-a78a23b968c1` |
| `qemu-d02` | `20261206T161006Z-1dc50be9` | PASS, run `5e5471fe-fe8a-43f0-8fc7-e7cea1543485` |
| `qemu-stop` | `20261206T161046Z-164fcb70` | PASS, PID 66196 stopped; no QEMU process and no port 2222 listener remained |

### Final 10-attempt C02 series (512 MiB image)

Ten consecutive `qemu-c02` invocations, no retries and no other guest work
between them. Every attempt exited `0`, completed the terminal marker, and its
downloaded `events.ndjson` was independently verified.

| # | Run id | Cycles completed | Miss rate | Recovery ms | Verdict |
| --- | --- | --- | --- | --- | --- |
| 1 | `dcca000b-8c12-4b7d-b150-3e17e99a4129` | 1200/1200 | 0 | 189.737 | PASS |
| 2 | `a8d09325-ef48-469b-87bf-b9ede521b884` | 1200/1200 | 0 | 231.535 | PASS |
| 3 | `68a7f9eb-307b-412a-bfa6-2e57689a2b08` | 1200/1200 | 0 | 229.168 | PASS |
| 4 | `03ca787d-2536-4c34-9271-d95bd7ed4244` | 1200/1200 | 0 | 211.589 | PASS |
| 5 | `7e32c3bf-fbec-4ca9-91bd-9f3beac4bff2` | 1200/1200 | 0 | 191.854 | PASS |
| 6 | `f99992dc-91a1-4bb4-aba7-777fb49d73f3` | 1200/1200 | 0 | 229.714 | PASS |
| 7 | `657b5459-0d90-4580-bf45-f3f030ca6f13` | 1200/1200 | 0 | 190.094 | PASS |
| 8 | `2359116b-bdf0-45ba-bb71-8c911677f059` | 1199/1200 | 0.001 | 230.574 | PASS |
| 9 | `f57be043-0366-4fe4-8f33-c14aefb07e23` | 1200/1200 | 0 | 230.825 | PASS |
| 10 | `a1fc69b1-fb2f-4631-a07f-ea4f12e40e07` | 1200/1200 | 0 | 230.087 | PASS |

Attempt 8 completed 1199/1200 cycles with one skipped period
(`deadline_miss_rate=0.001`, `valid_output_rate=0.999`), inside the unchanged
0.01 / 0.99 thresholds; it is reported, not hidden or retried. Recovery
duration: n = 10, min 189.737 ms, median 229.441 ms, max 231.535 ms, against
the unchanged 500 ms limit. Per-attempt receipts, logs and copied JSON are
under
`artifacts/qemu/reliability/final-series-20261206T153409Z-9498a1a7-512mib/`;
`artifacts/qemu/qemu-c02.json` holds attempt 10, and each attempt's
`events.ndjson` is retained under `artifacts/runs/<run_id>/`.

### Core rows (512 MiB image)

| Row | Run id | Events | Miss rate | Valid rate | Recovery ms | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| B01 | `e45e1d30-13bb-46e0-b76a-417b20f8af17` | 2,625 | 0 | 1 | none | PASS |
| B02 | `07e5783c-6573-4a34-9a14-046d5cc0426f` | 2,625 | 0 | 1 | none | PASS |
| C01 | `2ecaf16f-a530-45e3-a90c-6ff767c7244a` | 2,485 | 0 | 0.201 | none | PASS |
| D01 | `aeedb1a5-1694-450c-8136-a78a23b968c1` | 2,369 | 0.101 | 0.909 | none | PASS |
| D02 | `5e5471fe-fe8a-43f0-8fc7-e7cea1543485` | 2,519 | 0 | 1 | none (derived 1029.283) | PASS |

All six QEMU core rows now have a live run and an independent verifier PASS on
the same final build. N01 and E01-E05 plus the formal three-round matrix remain
VMware/host work: the QEMU commands are single-run smoke/probe/case checks, not
matrix rounds, and no QEMU result is entered in the VMware matrix. QEMU TCG
timings remain software-emulation measurements, not hardware or VMware results.

## Re-run on the FIX-010 build (history)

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

Those failures were the observed symptom. The root cause was found and fixed
on 2026-12-06; the sessions above are retained unchanged as history.

## Teardown-heartbeat fix and 10-run series on QEMU-only build (history)

The series below ran on QEMU-only build `20261206T150730Z-cbea4525`, which was
produced from an uncommitted tree and is superseded by the final
committed-tree build `20261206T153409Z-9498a1a7`. It is retained unchanged as
history and is not mixed with the final build's results.

### Root cause

Fusion sends a 50 ms heartbeat pulse to the supervisor. The supervisor's health
thread treats three missed pulses (150 ms) as a dead generation and sends
`SIGKILL` to the active Fusion process. At the common close
(`t0 + 12 s + 50 ms`), Fusion stopped its heartbeat thread and then did the
remaining shutdown work: stop telemetry, dump its evidence records to stdout,
send its `SOURCE_SUMMARY`, and exit. That work is part of a healthy run, but
the heartbeat was already silent.

On the FIX-010 build under QEMU/TCG, that teardown repeatedly took longer than
150 ms. In session `20261206T150302Z-75863026` (run
`cca1ae8a-8adc-428e-baa8-7ac3812217d6`) the run started at t0 = 50.842840 s,
the common close was at 62.892840 s, the supervisor recorded
`HEALTH_CHANGED fusion generation=2 state=LATCHED_FAILED
reason=heartbeat_missed` at 63.069629 s (176.789 ms after the close), then
`PROCESS_EXITED fusion generation=2 exit_status=9`, then
`RUN_END status=ABORTED`. The restarted Fusion generation had executed 365
cycles and was killed before its summary reached the supervisor, so
`run_finalize` returned `run-incomplete`. The Control loop in the same run
completed 1200/1200 cycles with 0 skipped and 0 misses, so this was not Control
starvation or a missed 5 ms deadline.

The same signature appears in the other two pre-fix failures:
`4c30c158-5a74-4ac2-b173-792bc4137a3a` (384 cycles) and
`ccad17e7-1e88-42c7-8b32-30361aae2ce0` (362 cycles), both killed by signal 9
before a generation-2 summary. The passing attempts' teardown completed inside
the 150 ms window. This is a target ordering defect: the heartbeat was stopped
before the work it was protecting, and QEMU/TCG made the protected work slow
enough to expose it. It is not a reason to loosen the 150 ms, 500 ms,
miss-rate, valid-rate or telemetry thresholds.

### Change

`target/workloads/fusion.cpp` now stops and joins the heartbeat thread only
after `report_summary`, immediately before process exit. The heartbeat
therefore covers the telemetry stop, evidence dump, summary report and
teardown. No threshold, experiment, preset, protected-mode assertion or
verifier rule changed.

The rebuild is `20261206T150730Z-cbea4525` (session
`20261206T150730Z-da62051e`). Only `rl-fusion` changed:
`b423ceb08d81f13ef2a9c9abcba5a901009a371aecada92f8f5fd52206c1c9e0` became
`dc911cb32153162bf4188274bd8755753cbe78a4db9a865f8c31fc610a18e715`. The other
14 release files are unchanged. This QEMU build differs from the VMware matrix
build `20261206T134007Z-6ce91bd9` only in that binary; the VMware matrix
evidence remains the `20261206T134007Z-6ce91bd9` evidence and was not rerun.

Deployment to QEMU: `qemu-deploy`, session `20261206T150752Z-f71c5d16`, PASS
(15 files, download hash verify). Smoke: session `20261206T150808Z-2d6ff174`,
PASS P00-P07.

### Reproduction before the fix

Build `20261206T134007Z-6ce91bd9`, five consecutive protected C02 attempts:

| # | Session | Run id | Result | Control | Fusion gen-2 | Verifier |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `20261206T150302Z-75863026` | `cca1ae8a-8adc-428e-baa8-7ac3812217d6` | FAIL `run-incomplete` | 1200/1200, 0 skipped, 0 misses | 365 cycles, signal 9 | not reached |
| 2 | `20261206T150324Z-0e4ac680` | `ca01d2e2-140b-4f7a-8f1d-9fc5fe7b36c0` | PASS | 1200/1200, 0 skipped, 0 misses | 390 cycles, exit 0 | PASS, 229.380 ms |
| 3 | `20261206T150347Z-1d1d4826` | `4c30c158-5a74-4ac2-b173-792bc4137a3a` | FAIL `run-incomplete` | 1200/1200, 0 skipped, 0 misses | 384 cycles, signal 9 | not reached |
| 4 | `20261206T150409Z-31b7ad41` | `b1ff94b2-3a57-49b7-a181-9ed160c7bf1a` | PASS | 1200/1200, 0 skipped, 0 misses | 390 cycles, exit 0 | PASS, 230.226 ms |
| 5 | `20261206T150432Z-d4e8f7e4` | `ccad17e7-1e88-42c7-8b32-30361aae2ce0` | FAIL `run-incomplete` | 1200/1200, 0 skipped, 0 misses | 362 cycles, signal 9 | not reached |

No other guest workload was started during these runs; every reproduction run's
Control loop completed 1200/1200 cycles with 0 skipped periods and 0 misses.
On the host, QEMU used about 0.71 of one logical CPU on a 24-logical-CPU
machine (162.8125 s of CPU over 228.37 s wall in the final series) and the
sampled system load was 2% before and 10% after the series, so host CPU
saturation was not the cause.

### Final 10-attempt series

Build `20261206T150730Z-cbea4525`, ten consecutive `qemu-c02` invocations,
no retries and no other guest work between them. Every attempt exited 0 and
every downloaded event log was independently verified by the host verifier.

| # | Session | Run id | Cycles completed/skipped | Miss rate | Recovery ms | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `20261206T152308Z-4d4bdf18` | `3730a29f-17fe-4d87-9e22-a728c9402403` | 1200/0 | 0 | 229.684 | PASS |
| 2 | `20261206T152331Z-bd469319` | `00d8aa87-e049-4495-a42e-67c704f8939d` | 1200/0 | 0 | 229.143 | PASS |
| 3 | `20261206T152354Z-3c78a692` | `be1f7d7e-9d36-4115-9772-2fafec69a746` | 1200/0 | 0 | 210.613 | PASS |
| 4 | `20261206T152416Z-56521dd3` | `73378bfd-b683-4420-8ab7-3aee414007f2` | 1200/0 | 0 | 230.121 | PASS |
| 5 | `20261206T152439Z-9977495b` | `3c615c19-d177-4cb9-b965-689f66eb47c5` | 1200/0 | 0 | 229.817 | PASS |
| 6 | `20261206T152502Z-0979c0d6` | `c176ed1a-6889-4817-a50f-7d9560259dd2` | 1200/0 | 0 | 210.131 | PASS |
| 7 | `20261206T152524Z-145b09c2` | `393acec9-9a86-44fe-a529-6aa5e9ec07b7` | 1200/0 | 0 | 208.903 | PASS |
| 8 | `20261206T152547Z-f33afa61` | `9bc52799-6de6-4e5b-97df-ff3d9d3104e1` | 1200/0 | 0 | 248.209 | PASS |
| 9 | `20261206T152610Z-5ec2f77c` | `07ee9afb-0501-4b76-93e3-30bb94d7f730` | 1199/1 | 0.001 | 229.791 | PASS |
| 10 | `20261206T152632Z-7332e6ca` | `d11e27e5-df15-4cb8-893e-2958606fb267` | 1200/0 | 0 | 189.828 | PASS |

Recovery duration: n = 10, min 189.828 ms, median 229.4135 ms, max 248.209
ms, against the unchanged 500 ms limit. Nine attempts completed 1200/1200
cycles; attempt 9 completed 1199/1200 with one skipped period
(`deadline_miss_rate=0.001`, `valid_output_rate=0.999`), which is inside the
unchanged 0.01 / 0.99 thresholds and is reported, not hidden. Every attempt
was a separate supervisor process, a separate run id and a separate verifier
verdict; nothing was retried or combined. `artifacts/qemu/qemu-c02.json` holds
attempt 10; the per-attempt receipts and summary are under
`artifacts/qemu/reliability/final-series-20261206T150730Z-cbea4525/`.

Two earlier post-fix series are also retained: the first passed 10/10 before
the generic-case runner refactor (same target binary, runs `65eace9b` through
`fef7b189`); the second reached 8 PASS then 2 `BLOCKED` on the guest's 64 MiB
`/data` volume (`LOW_DISK`, 3712/3692 KiB free against a 4096 KiB guard, no
run started). After verifying that 25 successful guest run directories were
already archived locally, those directories were removed from the fixed
release to restore space; failing-run directories and both older releases were
not touched. The fresh 10/10 series above then ran without interruption.

### Other core matrix rows

The QEMU runner now supports the six core rows with the same frozen
experiments, modes and presets as the host matrix. Each was run once on the
fixed build; all six got an independent verifier PASS.

| Row | Session | Run id | Result | Detail |
| --- | --- | --- | --- | --- |
| B01 baseline protected | `20261206T151428Z-1913fc45` | `37440e11-8d6a-4826-bf92-6378334d82dc` | PASS | 2,624 events, 1200/1200, miss rate 0 |
| B02 baseline unprotected | `20261206T151547Z-fe3f416f` | `8453d89d-2701-43b7-8669-d546d402b23e` | PASS | 2,626 events, 1200/1200, miss rate 0 |
| C01 crash unprotected | `20261206T151455Z-3ab6755f` | `558fd962-924c-4862-b221-1afd102a3fc8` | PASS | 2,485 events, 1200/1200, valid_output_rate 0.201 (expected unprotected) |
| C02 crash protected | see the 10-run table | `d11e27e5-df15-4cb8-893e-2958606fb267` | PASS | 1200/1200, recovery 189.828 ms |
| D01 delay unprotected | `20261206T151610Z-6481562a` | `02d6414c-a1c5-4fa9-a8b1-aa34a807cd5c` | PASS | 2,370 events, 1132/1200, 68 skipped, miss rate 0.1 (unprotected) |
| D02 delay protected | `20261206T151521Z-e602824c` | `a179d217-1b60-4842-9988-7ffdddad3ac3` | PASS | 2,519 events, 1200/1200, derived recovery 1028.849 ms |

Receipts are `artifacts/qemu/qemu-b01.json`, `qemu-b02.json`, `qemu-c01.json`,
`qemu-d01.json`, `qemu-d02.json` and `qemu-c02.json`. The rows not supported by
the QEMU runner are N01 and E01-E05, plus the formal three-round repeat matrix:
the QEMU commands are single-run smoke/probe/case checks, not matrix rounds,
and no QEMU result is entered in the VMware matrix. The QEMU TCG timings
remain software-emulation measurements, not hardware or VMware results.

### Final shutdown

`qemu-stop` session `20261206T152945Z-aaadfcd3` exited 0 and stopped PID 71884
(`qemu-stop: PASS`). After it, `Get-Process qemu-system-x86_64` returned no
process and `Get-NetTCPConnection -LocalPort 2222 -State Listen` returned no
listener. The QEMU target was left stopped.
