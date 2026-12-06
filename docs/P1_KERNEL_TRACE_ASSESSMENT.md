# P1-03 — QNX kernel tracing assessment (host SDK only)

- Date: 2026-12-06
- Environment: read-only inspection of the installed QNX SDP 8.0 x86_64 tree. The QNX guest was not accessed and no SDK or guest command was run for this assessment.
- Path convention: `$QNX_SDP` is the local QNX SDP 8.0 installation root.
- **Overall status: NEEDS_GUEST_CHECK.** Host-side capability is present (`PASS`); the booted kernel variant, guest image contents, free space and trace permission remain guest facts.

## Result summary

| Question | Host result | Evidence |
| --- | --- | --- |
| Instrumented x86_64 kernel shipped | Yes | `$QNX_SDP/target/qnx/x86_64/boot/sys/procnto-smp-instr` (69,979,000 bytes, SHA-256 `8b524d5f86b61211ef3bb7e5219731d31c8402e0b22c916c3a835ecdaff7176b`); package record `$QNX_SDP/.packages/metadata/com.qnx.qnx800.target.microkernel.core/2.8.0.00047T202610300907L/assets.list` lines 2–3 |
| `tracelogger` on the x86_64 target | Yes | `$QNX_SDP/target/qnx/x86_64/usr/sbin/tracelogger` (24,760 bytes, SHA-256 `e3358eec93de171958ae08bd6738be29fb454a42a6d589f6342cb7444d974911`); package record `$QNX_SDP/.packages/metadata/com.qnx.qnx800.target.microkernel.tools/0.2.0.06031T202610011839L/assets.list` lines 16–19 |
| `traceprinter` | Yes, target and host | `$QNX_SDP/target/qnx/x86_64/usr/bin/traceprinter` (177,848 bytes, SHA-256 `bfad15f21fb185682e30e428391b1f77b6a2ad499fd86da162ec01eb4bbb6fa9`) and `$QNX_SDP/host/win64/x86_64/usr/bin/traceprinter.exe` (512,253 bytes, SHA-256 `75b8f5a59d433418c90ba56ac4e7297b7f35f5345fbe60690d8fb0a5a740539f`) |
| `TraceEvent()` header and library | Yes; headers in the sysroot, implementation in libc | `$QNX_SDP/target/qnx/usr/include/sys/neutrino.h:960` declares `int TraceEvent(int __code, ...)`; `$QNX_SDP/target/qnx/usr/include/sys/trace.h` defines the event classes and `traceevent_t` (line 314). The API reference records the library as `libc` and linking as `-lc` (`$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.lib_ref/topic/t/traceevent.html` lines 189–195). No separate client trace library is required. |
| Trace-file parser | Yes, target library and headers | `$QNX_SDP/target/qnx/x86_64/usr/lib/libtraceparser.so.1` (34,512 bytes, SHA-256 `e76f0395090ebfb47c8f77995e557b6991370eef97d11f3642ac1ae0bf08c11c`), `libtraceparser.a`, `libtraceparserS.a`; `$QNX_SDP/target/qnx/usr/include/sys/traceparser.h`. `libtracelog.so.1` (37,208 bytes, SHA-256 `dcaae2536909564b26485d6e414d51cd858f20f59ccba8367a66a2c6a5613921`) and `sys/tracelog.h` are also present. |

`file` classifies the three executables as ELF 64-bit x86-64 QNX objects: `procnto-smp-instr` is a relocatable kernel image, and `tracelogger`/`traceprinter` are PIE executables whose interpreter is `/usr/lib/ldqnx-64.so.2`.

## What the SDK documentation states

- `tracelogger` must run as `root`, and the system must boot an instrumented `procnto`: `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.utilities/topic/t/tracelogger.html` lines 50–55. The same page gives the bounded-duration option `-s <seconds>`, the output file option `-f <file>` (default `/dev/shmem/tracebuffer.kev`), and the kernel-buffer option `-k <num>` (default 8 buffers per CPU, approximately 16 KB each).
- `procnto-smp-instr` is the instrumented SMP kernel for system analysis: `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.utilities/topic/p/procnto.html` lines 504–507.
- `TraceEvent()` buffer/control commands require the `PROCMGR_AID_TRACE` ability; user-generated event commands do not. The reference states `EPERM` when the required permission is absent: `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.lib_ref/topic/t/traceevent.html` lines 234–236, 826–831 and 1082–1084.
- `traceprinter` reads a `.kev` file with `-f` and writes text with `-o`: `$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.utilities/topic/t/traceprinter.html` lines 43–70.

## What only the guest can confirm

1. That the guest actually boots `procnto-smp-instr` (the SDK shipping it does not prove the guest image uses it).
2. That the guest image includes `tracelogger` (and optionally `traceprinter`) and at which path. The SDK installs `tracelogger` under `/usr/sbin`; an image may place it under `/system/bin`.
3. That `/dev/shmem` and the run volume have enough space for a bounded trace file and buffers.
4. Whether the unprivileged project account has the required trace permission or runs as `root`. The SDK documentation requires `root`; a prior recorded probe failed with `tracelog_start: Operation not permitted` (see below), so the expected result is `BLOCKED` for that account.

Recorded prior guest observation, **not re-run by this assessment**: `docs/STATUS.md` (P1-03 entry) and `docs/QNX_TECHNOLOGIES.md` §12 report that the guest booted `procnto-smp-instr`, shipped `/system/bin/tracelogger`, and that `tracelogger -s 1` as the project account failed with `tracelog_start: Operation not permitted` and wrote 0 bytes. That is guest evidence from an earlier session, not a result of this host-only assessment.

## Bounded guest checks for a later session

Run these only on the project-owned guest, as the ordinary project account, and do not use administrator privileges. The guest checks are `NOT_RUN`: they are listed here and were not executed.

```sh
# 1. Read-only inventory: booted kernel, tools and space.
ls -l /system/bin/tracelogger /usr/sbin/tracelogger \
      /system/bin/traceprinter /usr/bin/traceprinter 2>&1
command -v tracelogger
pidin -p 1
uname -ak
df -k /dev/shmem /data

# 2. One 1-second capability/permission probe. -k 1 allocates one ~16 KiB
#    kernel buffer per CPU; -s 1 bounds the capture in time; -f bounds the
#    output to a named file in shared memory.
tracelogger -s 1 -k 1 -f /dev/shmem/rl-trace-probe.kev
echo "tracelogger_exit=$?"
ls -l /dev/shmem/rl-trace-probe.kev
rm -f /dev/shmem/rl-trace-probe.kev
```

Expected interpretation: a non-zero exit with `Operation not permitted` and no non-empty `.kev` file confirms the documented `root`/`PROCMGR_AID_TRACE` gate. A zero exit and a non-empty file confirms that the account can capture, after which a 1-second trace can be rendered with `traceprinter -f /dev/shmem/rl-trace-probe.kev -o /dev/shmem/rl-trace-probe.txt` before removing both files. Granting a trace ability to the account is an administrator action outside this project's approved scope.

## Minimal design proposal (not implemented)

Do not implement while the guest permission is unconfirmed. If the bounded probe succeeds, the smallest useful slice is:

1. Add an opt-in compile-time flag (default off) to the native Control/Supervisor build and emit `TraceEvent()` user events at cycle start/end, fault application, fallback and recovery boundaries. The user-event commands do not require `PROCMGR_AID_TRACE`; the event path must compile out when the flag is off.
2. Start one bounded `tracelogger -s <run limit + margin> -f /dev/shmem/<run>.kev -A RUN_ID=<id>` capture for the run, under the account that has the required permission. Keep the trace buffer count small and fixed.
3. Copy the `.kev` file and a `traceprinter` text rendering into the run's retained evidence, labelled separately as `KERNEL_TRACE`. Parse it with `libtraceparser` or `traceprinter.exe`, not with the application event parser.
4. Keep kernel tracing advisory only: it must not feed the verdict, assertions, recovery logic or P0 acceptance. If the probe fails, retain `kernel_trace: unsupported` and the recorded reason; do not substitute application logs for a kernel trace.

## Non-claims

- This assessment did not boot or inspect the guest, did not run `tracelogger`, and did not verify any trace file.
- Presence of `procnto-smp-instr`, `tracelogger`, `traceprinter` and the `TraceEvent()` headers in the SDK is not evidence that the guest image contains them or that the runner may trace.
- No SDK component is redistributed. The SDK remains subject to its QNX licence; local licence management is the `qlicense` utility (`$QNX_SDP/target/qnx/usr/help/eclipse/plugins/com.qnx.doc.neutrino.utilities/topic/q/qlicense.html`).
