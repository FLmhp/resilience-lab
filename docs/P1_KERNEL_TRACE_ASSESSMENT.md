# P1-03 — QNX kernel tracing assessment (host SDK + bounded guest check)

- Date: 2026-12-06
- Environment: read-only inspection of the installed QNX SDP 8.0 x86_64 tree,
  plus a read-only inventory and one bounded 1 s capability probe on the
  project-owned VMware QNX 8.0.0 x86_64 guest under the ordinary project
  account. The guest check used the existing pinned SSH runner; the probe file
  was removed, and no kernel, boot image, system configuration or permission
  was changed.
- Guest-check session: `20261206T092952Z-b514ea67`, build
  `20261206T084503Z-ef972fb7`, source revision
  `ab65400a226da8b14281b94eb234ecb18027f10f`.
- Path convention: `$QNX_SDP` is the local QNX SDP 8.0 installation root.
- **Overall status: BLOCKED.** The host SDK ships the instrumented kernel and
  tracing tools (`PASS`), but the unprivileged project account cannot start
  `tracelogger` (`tracelog_start: Operation not permitted`), `pidin -p 1`
  introspection is denied, and the guest image has no `traceprinter` at the
  checked paths. No kernel trace was captured. Application event logs are not
  kernel trace.

## Result summary

### Host SDK

| Question | Host result | Evidence |
| --- | --- | --- |
| Instrumented x86_64 kernel shipped | Yes | `$QNX_SDP/target/qnx/x86_64/boot/sys/procnto-smp-instr` (69,979,000 bytes, SHA-256 `8b524d5f86b61211ef3bb7e5219731d31c8402e0b22c916c3a835ecdaff7176b`); package record `$QNX_SDP/.packages/metadata/com.qnx.qnx800.target.microkernel.core/2.8.0.00047T202610300907L/assets.list` lines 2–3 |
| `tracelogger` on the x86_64 target | Yes | `$QNX_SDP/target/qnx/x86_64/usr/sbin/tracelogger` (24,760 bytes, SHA-256 `e3358eec93de171958ae08bd6738be29fb454a42a6d589f6342cb7444d974911`); package record `$QNX_SDP/.packages/metadata/com.qnx.qnx800.target.microkernel.tools/0.2.0.06031T202610011839L/assets.list` lines 16–19 |
| `traceprinter` | Yes, target and host | `$QNX_SDP/target/qnx/x86_64/usr/bin/traceprinter` (177,848 bytes, SHA-256 `bfad15f21fb185682e30e428391b1f77b6a2ad499fd86da162ec01eb4bbb6fa9`) and `$QNX_SDP/host/win64/x86_64/usr/bin/traceprinter.exe` (512,253 bytes, SHA-256 `75b8f5a59d433418c90ba56ac4e7297b7f35f5345fbe60690d8fb0a5a740539f`) |
| `TraceEvent()` header and library | Yes; headers in the sysroot, implementation in libc | `$QNX_SDP/target/qnx/usr/include/sys/neutrino.h:960` declares `int TraceEvent(int __code, ...)`; `$QNX_SDP/target/qnx/usr/include/sys/trace.h` defines the event classes and `traceevent_t` (line 314). The API reference records the library as `libc` and linking as `-lc` (`$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.lib_ref/topic/t/traceevent.html` lines 189–195). No separate client trace library is required. |
| Trace-file parser | Yes; target library and headers | `$QNX_SDP/target/qnx/x86_64/usr/lib/libtraceparser.so.1` (34,512 bytes, SHA-256 `e76f0395090ebfb47c8f77995e557b6991370eef97d11f3642ac1ae0bf08c11c`), `libtraceparser.a`, `libtraceparserS.a`; `$QNX_SDP/target/qnx/usr/include/sys/traceparser.h`. `libtracelog.so.1` (37,208 bytes, SHA-256 `dcaae2536909564b26485d6e414d51cd858f20f59ccba8367a66a2c6a5613921`) and `sys/tracelog.h` are also present. |

`file` classifies the three executables as ELF 64-bit x86-64 QNX objects:
`procnto-smp-instr` is a relocatable kernel image, and
`tracelogger`/`traceprinter` are PIE executables whose interpreter is
`/usr/lib/ldqnx-64.so.2`.

### Guest check (ordinary project account, read-only except the 1 s probe)

Receipt: `artifacts/baseline/p0-g3/p1-03-trace-guest-check.json` (exact stdout,
stderr and exit codes for every command).

| Question | Guest result | Evidence |
| --- | --- | --- |
| Booted kernel variant | **UNCONFIRMED** | `pidin -p 1` returned only the header with stderr `piddspinfo: introspection_get_proc_info() failed: Operation not permitted`. `pidin info` and `uname -ak` report the release but not the `procnto` image name. The prior STATUS claim that the guest boots `procnto-smp-instr` was not re-confirmed by this session. |
| `tracelogger` present | Yes | `/system/bin/tracelogger`, root-owned, mode `-r-xr-xr-x`, 24,760 bytes; `command -v tracelogger` prints the same path. `/usr/sbin/tracelogger` does not exist. |
| `traceprinter` present | **No** at the checked paths | `ls -l` reports no such file for `/system/bin/traceprinter` and `/usr/bin/traceprinter`. The host SDK copy exists but was not used because no trace was captured. |
| Unprivileged trace permission | **DENIED** | `tracelogger -s 1 -k 1 -f /dev/shmem/rl-trace-probe.kev` exited `255` with `tracelogger: tracelog_start: Operation not permitted`. |
| Probe artifact | 0 bytes | `ls -l /dev/shmem/rl-trace-probe.kev` showed a 0-byte file owned by the project account; it was removed with `rm -f` (exit `0`). |
| `/dev/shmem` space | Not established by `df` | `df -k /dev/shmem` prints `0 0 0 100% (/dev/shmem)`. The 0-byte probe file could be created, but this output does not establish trace-buffer capacity. |
| `/data` space | 3,840 KiB available, 95% used | `df -k /data` prints `/dev/hd0t179 64132 60292 3840 95% /data/`. This is the old root filesystem; the separate 8 GiB project volume is not covered by this listed command. |
| Guest CPU/memory | 2 CPUs, 2047 MB total, 1835 MB free | `pidin info` output `CPU:X86_64 Release:8.0.0 FreeMem:1835MB/2047MB ...` and `Processor1`/`Processor2` lines. |

## Executed bounded guest commands

Only the commands listed in the earlier assessment (plus the documented
conditional `traceprinter` step, which was not reached) were run. Exact
redacted outputs:

```sh
$ ls -l /system/bin/tracelogger /usr/sbin/tracelogger \
      /system/bin/traceprinter /usr/bin/traceprinter 2>&1
ls: /usr/sbin/tracelogger: No such file or directory
ls: /system/bin/traceprinter: No such file or directory
ls: /usr/bin/traceprinter: No such file or directory
-r-xr-xr-x  1 root root 24760 2026-12-05 07:10 /system/bin/tracelogger
# exit 1 (the missing paths), but the tracelogger line is present

$ command -v tracelogger
/system/bin/tracelogger
# exit 0

$ pidin -p 1
     pid tid name                         prio STATE          Blocked
# stderr: piddspinfo: introspection_get_proc_info() failed: Operation not permitted
# exit 0, but the process row was not returned

$ pidin info
CPU:X86_64 Release:8.0.0  FreeMem:1835MB/2047MB BootTime:Dec 06 05:02:04 UTC 2026
Processes: 6, Threads: 6
Processor1: 721582 Intel 686 F6M183S1 2419MHz FPU
Processor2: 721582 Intel 686 F6M183S1 2419MHz FPU
# exit 0

$ uname -ak
QNX resiliencelab 8.0.0-2.8.0 2026/10/30-09:10:05EDT x86pc x86_64
# exit 0

$ df -k /dev/shmem /data
/dev/shmem                     0         0         0     100%  (/dev/shmem)
/dev/hd0t179               64132     60292      3840      95%  /data/
# exit 0

$ tracelogger -s 1 -k 1 -f /dev/shmem/rl-trace-probe.kev
# stderr: tracelogger: tracelog_start: Operation not permitted
# exit 255

$ ls -l /dev/shmem/rl-trace-probe.kev
-rw-r--r--  2 <target-user> <target-user> 0 2026-12-06 09:29 /dev/shmem/rl-trace-probe.kev
# exit 0; zero bytes

$ rm -f /dev/shmem/rl-trace-probe.kev
# exit 0; probe file removed
```

The `<target-user>` placeholder is the runner's redaction of the project
account. No `traceprinter` command ran because the capture was empty.

## SDK documentation basis

- `tracelogger` must run as `root`, and the system must boot an instrumented
  `procnto`: `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.utilities/topic/t/tracelogger.html`
  lines 50–55. The same page gives `-s <seconds>`, `-f <file>` (default
  `/dev/shmem/tracebuffer.kev`) and `-k <num>` (default 8 buffers per CPU,
  approximately 16 KB each).
- `procnto-smp-instr` is the instrumented SMP kernel for system analysis:
  `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.utilities/topic/p/procnto.html`
  lines 504–507.
- `TraceEvent()` buffer/control commands require the `PROCMGR_AID_TRACE`
  ability; user-generated event commands do not. The reference states `EPERM`
  when the required permission is absent:
  `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.lib_ref/topic/t/traceevent.html`
  lines 234–236, 826–831 and 1082–1084.
- `traceprinter` reads a `.kev` file with `-f` and writes text with `-o`:
  `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.utilities/topic/t/traceprinter.html`
  lines 43–70.

## Findings and risk decision

- The observed `tracelog_start: Operation not permitted` matches the
  documented `root`/`PROCMGR_AID_TRACE` gate. The project account is not
  privileged. Granting a trace ability or running the tracer as `root` is a
  guest administrator action outside this task; no escalation was attempted.
- The 1 s probe created only a 0-byte file. It is not a trace: it contains no
  events and was removed. No `.kev` file was retained and no `traceprinter`
  summary exists.
- `pidin -p 1` was denied. This session therefore cannot confirm the booted
  `procnto` variant, including whether it is `procnto-smp-instr`. The prior
  STATUS/QNX_TECHNOLOGIES note remains historical and is not re-confirmed
  here. A non-instrumented kernel is a possible blocker, but it is not proven
  by this run; the proven blocker is the trace permission.
- `traceprinter` is absent from the guest image at `/system/bin` and
  `/usr/bin`. The host SDK copy is available, so rendering would still be
  possible on the host if a valid `.kev` were captured; that path is untested
  because no capture exists.
- `/dev/shmem` `df` reports zeroes and 100%; this is not a usable capacity
  figure. The `/data` root has only 3,840 KiB available (95% used), so it is
  not a comfortable trace destination; the separate 8 GiB project volume was
  not probed by the listed command and no claim is made about it.
- **Decision: P1-03 remains BLOCKED for kernel tracing.** It is an optional
  advisory capability: it must not feed the verdict, assertions, recovery
  logic or P0 acceptance. The Supervisor's existing application-level
  recovery and telemetry remain unchanged. Do not present application events
  as kernel trace.
- No clock mapping between kernel trace and application events was attempted,
  so no time correlation is claimed. If a human administrator later grants the
  required trace ability or changes the guest kernel, re-run exactly the
  bounded checks above and only then consider the minimal capture below.

## Minimal design proposal (not implemented)

The permission gate failed, so this remains a proposal:

1. Add an opt-in compile-time flag (default off) to the native
   Control/Supervisor build and emit `TraceEvent()` user events at cycle
   start/end, fault application, fallback and recovery boundaries. The
   user-event commands do not require `PROCMGR_AID_TRACE`; the event path must
   compile out when the flag is off.
2. Start one bounded `tracelogger -s <run limit + margin> -f /dev/shmem/<run>.kev
   -A RUN_ID=<id>` capture for the run, under the account that has the
   required permission. Keep the trace buffer count small and fixed.
3. Copy the `.kev` file and a `traceprinter` text rendering into the run's
   retained evidence, labelled separately as `KERNEL_TRACE`. Parse it with
   `libtraceparser` or `traceprinter.exe`, not with the application event
   parser.
4. Keep kernel tracing advisory only: it must not feed the verdict,
   assertions, recovery logic or P0 acceptance. If the probe fails, retain
   `kernel_trace: BLOCKED` and the recorded reason; do not substitute
   application logs for a kernel trace.

## Non-claims

- This assessment does not prove the guest boots a non-instrumented kernel.
  It proves that the ordinary project account cannot start `tracelogger` and
  cannot introspect PID 1 with `pidin -p 1`.
- No trace file was captured, rendered or retained; the 0-byte probe artifact
  was removed.
- Presence of `procnto-smp-instr`, `tracelogger`, `traceprinter` and the
  `TraceEvent()` headers in the SDK is not evidence that the guest image
  contains them or that the runner may trace.
- No SDK component is redistributed. The SDK remains subject to its QNX
  licence; local licence management is the `qlicense` utility
  (`$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.utilities/topic/q/qlicense.html`).
