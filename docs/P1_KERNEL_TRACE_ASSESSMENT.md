# P1-03 — QNX kernel tracing (live)

- Date: 2026-12-07
- Guest session: `20261206T172625Z-e86f15ec`
- Target: project-owned VMware QNX 8.0.0 x86_64 guest `resiliencelab`,
  ordinary account `qnxuser` (uid 1000) for every client and capture process
- Deployed build used by the traced run: `20261206T153409Z-9498a1a7`
  (source `f41d9cf1`), unchanged
- VM undo point: VMware snapshot `pre-trace-resmgr-20261207`
- **Status: PASS (LIVE_QNX, optional and advisory).** The guest boots an
  instrumented kernel, the real `tracelogger` captured a bounded kernel trace
  during a real protected C02 run, the SDK `traceprinter` rendered it on the
  host, and `scripts/rl_trace.py` summarised it with **zero dropped events**.
  Receipt:
  `artifacts/baseline/p0-g3/20261206T172625Z-e86f15ec/p1-03-trace-live.json`.

Kernel tracing remains optional and advisory: it does not feed the verdict,
assertions, recovery logic, frozen thresholds or the once-only matrix. It is
strictly separate from the application event stream (`events.ndjson`); neither
is presented as the other.

## Result summary

| Question | Result | Evidence |
| --- | --- | --- |
| Booted kernel | `/proc/boot/procnto-smp-instr` (instrumented) | `pidin -p 1` as root listed PID 1 as `/proc/boot/procnto-smp-instr`; same image listed in `/proc/boot` |
| `tracelogger` | present, `/system/bin/tracelogger` | 24,760 bytes, mode `-r-xr-xr-x` |
| Guest `traceprinter` | absent | `command -v traceprinter` exit 1 |
| Host `traceprinter` | SDK `host/win64/x86_64/usr/bin/traceprinter.exe`, version 1.02 | rendered the real `.kev` |
| Unprivileged trace start | **DENIED** | `tracelogger: tracelog_start: Operation not permitted`, exit 255, 0-byte file |
| Unprivileged self-grant | **DENIED** | `on -A pathspace,allow,all /system/bin/id` → `unable to apply requested abilities: Operation not permitted`, child killed |
| Live capture | PASS, 75 s, 2 CPUs, 16 buffers/CPU, 256 dynamic buffers, exit 0 | `/data/rl-volume/resiliencelab/live/trace/rl-trace-c02.kev`, 26,558,803 bytes, SHA-256 `f0ba1a5d34545462408d2c57a75cfb3230854cddfbc6e841238d0187602934b2` |
| Real project run inside the capture | PASS | protected C02 run `473f2a27-a638-4aca-b265-b76b5a2fb449`: `T04 run result=COMPLETED`, 2,644 events, 1,250,925 bytes, SHA-256 `b7263f3c4d6d43b642ac05a292001c44345308c8f69ad1546d8d4d25a00a1925` |
| Parsed events | 1,389,790 in 75.000499 s | `scripts/rl_trace.py` |
| Scheduler events | 582,133 (`THREAD` class) | same |
| IPC kernel calls | 182,346 (`KER_CALL` `MSG_*`, `SND_*`, `REC_*`, `REPLY_*`, `CONNECT_*`, …) | same |
| Dropped events | **0 buffers, 0 events** | no `CONTROL DROPPED` record; parser `dropped.detected=false` |
| Dropped-event detection | verified on a separate 60 s capture | 7 `DROPPED` records, 4,850 dropped events, correctly counted |
| Guest helper | PASS, exit 0, 282,192-byte `.kev` | `scripts/target/trace_session.sh` under the same one-ability launcher |
| Application/kernel time base | verified anchoring; no user-event identity join | two independent process-create/first-cycle anchors agree within 15.7 ms |

Event classes from the clean capture:

| Class | Events |
| --- | --- |
| `THREAD` | 582,133 |
| `KER_CALL` | 259,740 |
| `KER_EXIT` | 259,710 |
| `COMM` | 153,231 |
| `SYSTEM` | 108,970 |
| `INTERRUPT` | 20,297 |
| `CONTROL` | 5,244 |
| `PROCESS` | 465 |

CPU split: CPU 0 = 700,941 events, CPU 1 = 688,849. No unknown class and no
unparsed event line.

## Privilege diagnosis and the approved route

The ordinary account cannot start tracing, by design:

```sh
$ tracelogger -s 1 -k 1 -f ./probe.kev
tracelogger: tracelog_start: Operation not permitted   # exit 255, 0-byte file
$ on -A pathspace,allow,all /system/bin/id
unable to apply requested abilities: Operation not permitted
Killed                                                  # exit 137
```

`tracelog_start()` requires `PROCMGR_AID_TRACE`; QNX grants it to root or to a
process a privileged parent has granted it to. With explicit owner approval and
the VMware snapshot above, root started one bounded child per capture and
dropped it to `qnxuser`. The child held exactly one extra ability and nothing
persisted:

```sh
on -u qnxuser -A trace,allow,all /system/bin/tracelogger \
  -s 75 -k 16 -b 256 -D 1 -n 0 -A RL_SESSION=<session> \
  -f /data/rl-volume/resiliencelab/live/trace/rl-trace-c02.kev
```

The helper needs `inherit` because the shell starts `tracelogger` as its own
child:

```sh
on -u qnxuser -A trace,allow,all,inherit /bin/sh \
  /data/rl-volume/resiliencelab/opt/scripts/trace_session.sh \
  -s 5 -k 8 -l helper-verify -o /data/rl-volume/resiliencelab/live/trace
TRACE_CAPTURE file=.../rl-trace-helper-verify.kev bytes=282192 seconds=5 buffers=8 log=...
```

The root route used the standard `mkqnximage` account behaviour for images
built by that SDK tool (see the `mkqnximage` utilities reference). The
credential is not stored in this repository or any receipt, and no account,
password, group, ability policy, boot image or kernel was changed.

## How to reproduce

1. Build the optional artifacts as usual; no new release is involved.
   `traceprinter` comes from the installed SDK and is used on the host, so it
   is not copied to the guest or redistributed.
2. With the approved one-shot launcher above, start `tracelogger` for a bounded
   duration into a project path on `/data`.
3. In a second ordinary SSH session, run the frozen preset, e.g.:

   ```sh
   cd /data/rl-volume/resiliencelab/bin/rl-20261206T153409Z-9498a1a7
   env RL_EXPERIMENT_MODE=1 ./rl-supervisor \
     --preset fusion-crash --mode protected --run-id <uuid>
   ```

4. Copy the `.kev` to the host and render/summarise it:

   ```powershell
   $env:QNX_SDP_PATH = '<sdk>'
   .\.venv\Scripts\python.exe scripts\rl_trace.py `
     --kev artifacts/env/<session>/trace-live/rl-trace-c02-clean.kev `
     --out artifacts/env/<session>/trace-live `
     --json artifacts/env/<session>/trace-live/summary.json --root .
   ```

   The tool runs the SDK `traceprinter.exe` with
   `-p "t:%t CPU:%C %Z %z"`, streams the text into the parser, records SHA-256
   and byte counts for both files, and exits 0 only for a non-empty rendering.
5. Delete the guest working files. The `.kev`, rendering, parser JSON, the
   traced run's `events.ndjson`, supervisor log and receipts are retained on
   the host under `artifacts/`.

The 2,644-line application event stream of the traced run was downloaded and
hash-checked against the supervisor terminal marker; it is stored separately
and is **not** a kernel trace.

## Dropped-event handling

A first 60 s diagnostic capture used 4 buffers/CPU and produced 7
`CONTROL DROPPED` records:

```text
t:2.837.605us CPU:1 CONTROL DROPPED dropped_events = 349
...
t:2.987.781us CPU:1 CONTROL DROPPED dropped_events = 780
```

The parser summed 4,850 dropped events and set `dropped.detected=true`; that
capture is retained only as a detection demonstration, not as run evidence.
The clean capture used 16 buffers/CPU, 256 dynamic buffers and `-D 1`; it has
no `CONTROL DROPPED` record and zero drops.

## Time base and correlation

The `.kev` header provides `TRACE_DATE`, `TRACE_BOOT_DATE`,
`TRACE_CYCLES_PER_SEC` and a trace-relative microsecond timeline (`%t`).
`CONTROL TIME` cycle counts are **not** used as an absolute base: after the
VMware snapshot suspended the VM, the cycle-derived value reads 187.82 s ahead
of `CLOCK_MONOTONIC`.

A verified offset was anchored with two independent pairs — each service's
`PROCCREATE_NAME` event time in the trace and its first T0 `release_us` in the
supervisor log:

| Anchor | Trace time | First cycle `release_us` | Derived trace start |
| --- | --- | --- | --- |
| `rl-control` | 3,070,102 µs | 45,519,793,438 µs | 45,516,723,336 µs |
| `rl-sensor` | 3,054,396 µs | 45,519,793,438 µs | 45,516,739,042 µs |

The two estimates differ by 15,706 µs over the 75 s capture, so kernel events
can be placed on the application's `CLOCK_MONOTONIC` timeline with an anchor
uncertainty of about 16 ms (plus normal scheduling jitter). The deployed
`rl-supervisor`, `rl-sensor`, `rl-fusion` and `rl-control` process-create events
appear at trace times 3.0445 s, 3.0544 s, 3.0616 s and 3.0701 s, proving the
protected run is inside the capture.

No `TraceEvent()` user markers were emitted, so this is a **time base**, not a
per-event application/kernel identity join; no such join is claimed.

## Tooling

- `scripts/target/trace_session.sh` — guest helper. Refuses to run as root,
  bounds duration 1–120 s and buffers 1–64, writes only below
  `/data/rl-volume/resiliencelab`, removes empty captures, and reports
  `TRACE_UNAVAILABLE reason=tracelogger_failed exit=255 detail=... Operation
  not permitted` instead of substituting application data.
- `scripts/rl_trace.py` — host renderer/parser. It never reimplements the
  binary format, never reads `events.ndjson`, validates a real traceprinter
  rendering, counts classes, scheduler states, IPC kernel calls, per-CPU
  counts, dropped events and the capture interval, and writes a hashed JSON
  receipt.
- `scripts/tests/test_trace_parse.py` — HOST_ONLY tests of the parser over a
  clearly synthetic rendering (13 tests). The synthetic text is not evidence.

All temporary guest working files (the 26.5 MB `.kev`, the 5 s helper
capture, renderings and logs under `/data/rl-volume/resiliencelab/live/`) were
removed after the host copies and SHA-256 values were recorded. The two
supervisor run directories created by the traced/adjacent C02 runs remain as
normal project run outputs.

## Non-claims and limits

- This is optional live evidence, not a new matrix row. The frozen 24/24
  matrix and the v1 release are unchanged; no core source, supervisor,
  gateway, contract or preset was modified.
- Only one 75 s capture with one protected C02 run and one 5 s helper capture
  were made. No claim is made about long runs, other presets or other targets.
- The guest image has no `traceprinter`; rendering happens on the host with the
  SDK tool. The SDK is not redistributed.
- The `.kev` is bounded by the 75 s duration and buffer configuration, not by a
  hard file-size guarantee; the observed file is 26,558,803 bytes. `/data` had
  7.76 GB free.
- Trace content includes unrelated system activity (sshd, slogger2, kernel
  threads); only the project process-create events and the run window are used
  to anchor the run.
- VM timing is not hard real time. Kernel trace does not change the verdict or
  any recovery decision.
- The host capability surface still reports `kernel_trace: unsupported`; that
  response belongs to a different change set and must cite this receipt when
  it is updated.

## History

The earlier read-only probe (session `20261206T092952Z-b514ea67`) could not
start tracing, could not introspect PID 1 and found no guest `traceprinter`.
Its conclusion was correct for the unprivileged account. The kernel variant
was unconfirmed then; it is now confirmed as instrumented, and the permission
gate was passed only through the separately approved, bounded, transient
ability grant described above.
