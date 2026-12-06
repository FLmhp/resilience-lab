# Optional native resource manager (P2-02)

**Status: source, opt-in build wiring and host cross-compilation implemented;
live QNX validation: BLOCKED.** A real bounded probe on 2026-12-06
(session `20261206T094101Z-25740472`, build `20261206T093553Z-1c70036e`)
started `rl-sensor-resmgr -l 3` on the guest under the ordinary project
account. It exited `20` with:

```text
RESMGR_UNAVAILABLE reason=pathspace_denied node=/dev/resiliencelab errno=1 detail=Operation not permitted
```

No node was created, so the client read, devctl query and fault checks are
`NOT_RUN`; the node remained absent and no `rl-*` process survived. This is the
documented unprivileged-account failure mode, not a successful live validation.
Receipt: `artifacts/baseline/p0-g3/p2-02-resmgr-live.json`. The program is not
part of the default build, default release or frozen v1 event stream.

## Purpose

`rl-sensor-resmgr` is an optional, self-contained QNX resource manager that
exposes a virtual sensor through the real pathname space:

| Path | Type | Mode | Purpose |
| --- | --- | --- | --- |
| `/dev/resiliencelab` | directory attachment | `0755` | project-owned namespace prefix |
| `/dev/resiliencelab/sensor0` | character node | `0644` | read fixed-width sample records |
| `/dev/resiliencelab/sensor0.ctl` | character node | `0600` | write bounded fault commands |

The owner of all three nodes is the uid/gid of the running process
(`iofunc_attr_init(..., nullptr)` uses the resource manager's current
credentials). The program does not request setuid, does not call
`procmgr_ability()` and grants itself no privilege beyond what every ordinary
process already has.

The program is deliberately a *real* resource manager: it never creates a
regular file, FIFO or symlink as an imitation. If it cannot attach, it says so
and exits; there is no fallback path.

## Design

- `dispatch_create()` creates the dispatch channel.
- `resmgr_attach()` attaches the directory prefix with `_RESMGR_FLAG_DIR` and
  the two child nodes with flags `0`, all `_FTYPE_ANY`.
- `iofunc_func_init()`, `iofunc_attr_init()`, `resmgr_connect_funcs_t` and
  `resmgr_io_funcs_t` provide the standard connect/stat/open machinery.
- Custom handlers replace `io_funcs.read`, `read64`, `write`, `write64` and
  `devctl`; `iofunc_read_verify()`, `iofunc_write_verify()` and
  `iofunc_devctl_default()` perform the normal access checks.
- `dispatch_context_alloc()` / `dispatch_block()` / `dispatch_handler()` run a
  single-threaded message loop. All sample/fault state is therefore
  single-threaded and lock-free.
- A 1 s `CLOCK_MONOTONIC` timer (`timer_create` + `SIGEV_SIGNAL`/`SIGALRM`)
  wakes the loop for a telemetry heartbeat and enforces the hard lifetime.
- `SIGTERM`, `SIGINT` and the lifetime limit end the loop, then the program
  calls `resmgr_detach()` for the control node, data node and directory and
  `dispatch_destroy()`, and deletes the timer. No filesystem entry is created,
  so no `unlink()` is needed after detach.

The same ELF also implements two client-only modes so the node can be verified
without extra guest tooling: `--read COUNT` (plain `read()` of whole records)
and `--query` (the documented devctl). Client modes do not attach anything and
need no privilege.

## Sample record

Each successful read returns one fixed-width text record. A read buffer of at
least 78 bytes returns exactly one whole record; a shorter read is truncated
at the requested length (client modes always request whole records).

```text
seq=000000000001 ts_ns=0000001234567890123 speed_mm_s=+0008137 status=valid
```

The trailing newline is byte 77. `status` is left-justified and space-padded to
7 characters (`valid  `, `stale  `, `invalid`).

| Offset | Width | Field | Meaning |
| --- | --- | --- | --- |
| 0 | 16 | `seq=` + 12 digits | sample sequence, starts at 1 |
| 17 | 25 | `ts_ns=` + 19 digits | `CLOCK_MONOTONIC` nanoseconds |
| 43 | 19 | `speed_mm_s=` + `%+08d` | signed speed in mm/s |
| 63 | 14 | `status=` + 7 chars | `valid` / `stale` / `invalid` |
| 77 | 1 | newline | `\n` |

Normal speed is deterministic: `8000 + (seq * 137) % 2001` mm/s, i.e.
8000–10000 mm/s. A stale fault freezes `ts_ns` at fault activation while the
sequence and speed keep advancing. An invalid fault reports speed `0` and
`status=invalid`. An anomaly fault reports a bounded `200000 + seq % 1000`
mm/s (200000–200999 mm/s) with `status=valid`.

Every read, `--query`, devctl status and heartbeat produces a new sample and
advances `seq`. The timestamp is monotonic since boot, not wall time.

## devctl status

`DCMD_RL_SENSOR_STATUS` is a project command in the recommended misc class:

```c
#define DCMD_RL_SENSOR_STATUS \
    __DIOF(_DCMD_MISC, 0x42, ::rl::resmgr::SensorStatus)
```

Direction is device-to-client (`__DIOF`). The 32-byte payload layout is:

| Offset | Field | Type |
| --- | --- | --- |
| 0 | `seq` | `uint64` |
| 8 | `ts_ns` | `uint64` |
| 16 | `speed_mm_s` | `int32` |
| 20 | `mode` | `uint32` (`0` none, `1` stale, `2` invalid, `3` anomaly) |
| 24 | `remaining_ms` | `uint32` |
| 28 | `reserved` | `uint32`, zero |

The handler calls `iofunc_devctl_default()` first, rejects an undersized
client buffer with `EINVAL`, copies the struct after the reply header and
returns `_RESMGR_NPARTS(1)`. Any other dcmd returns `ENOTSUP`. The practical
client is the bundled mode:

```sh
<release>/rl-sensor-resmgr --query
```

It prints one `SENSOR status ...` line and exits 0, or prints
`SENSOR_QUERY_FAILED ...` and exits 24.

## Control protocol and bounded faults

Writes must be at most 64 bytes. Commands are ASCII, lower-case, with trailing
CR/LF/space/tab ignored:

```text
fault stale <seconds>
fault invalid <seconds>
fault anomaly <seconds>
clear
```

`<seconds>` must be 1–30; anything else returns `EINVAL`, writes a single
`RESMGR_CONTROL result=rejected ...` line and leaves the current state
unchanged. `clear` always succeeds. A newer fault command replaces the current
fault and its deadline.

Faults are self-expiring. The deadline is stored as a monotonic nanosecond
value; the next sample, read, devctl or heartbeat after the deadline clears
the fault and prints exactly one `RESMGR_FAULT result=expired mode=<mode>`
line. Faults can only be triggered through the local `0600` control node
owned by the running uid; there is no network, CLI duration, environment or
host-side trigger. Fault telemetry goes to stdout only and is not written to
the frozen v1 event stream.

## Lifecycle, telemetry and exit codes

Startup prints one line, then a heartbeat line each second:

```text
RESMGR_READY node=/dev/resiliencelab/sensor0 ctl=/dev/resiliencelab/sensor0.ctl uid=<uid> pid=<pid> data_mode=0644 ctl_mode=0600 record_bytes=78 max_lifetime_s=60
RESMGR status seq=... ts_ns=... speed_mm_s=... state=valid fault=none remaining_ms=0
```

The default hard lifetime is 60 s; `-l SECONDS` sets 1–300 s. Values above 300
are clamped to 300 with a `RESMGR_WARN lifetime_clamped ...` line, so the
process can never run indefinitely. `SIGTERM`/`SIGINT` request a clean stop.
A detached watchdog thread force-exits with code 23 if the clean loop cannot
reach its lifetime check within 5 s after the deadline (for example a blocked
stdout write); QNX removes pathname attachments when the process dies. The
final normal-path line is `RESMGR_STOP reason=<reason> seq=... uptime_ms=... exit=<n>`.

| Exit code | Meaning |
| --- | --- |
| 0 | clean shutdown (signal or lifetime) or successful client mode |
| 2 | usage error |
| 20 | `resmgr_attach()` returned `EPERM`/`EACCES`; pathspace privilege missing |
| 21 | another attach failure (for example `EEXIST` from a previous instance) |
| 22 | `dispatch_create`, context allocation, signal/timer or watchdog-thread setup failed |
| 23 | runtime dispatch failure, or last-resort watchdog force-exit |
| 24 | client mode could not open/read/query the node |

## Privilege requirements and `RESMGR_UNAVAILABLE`

On QNX 8.0, registering a pathname with `resmgr_attach()` requires the
`PROCMGR_AID_PATHSPACE` ability. Directory permissions on `/dev` do not grant
it. A stock unprivileged guest account usually lacks this ability, so the
expected first live result may be:

```text
RESMGR_UNAVAILABLE reason=pathspace_denied node=/dev/resiliencelab errno=13 detail=Permission denied
```

with exit code 20. That is the designed failure mode, not a bug and not a
successful live validation: it must be recorded as
`pathspace_denied`/`NOT_RUN`, not replaced by a fake file. Granting the
ability (for example through a guest security-policy change) is an
administrator action that requires the owner's approval and was not attempted
here.

Other startup failures print the same one-line form with
`reason=attach_failed`, `reason=dispatch_create`, `reason=dispatch_context` or
`reason=signal_timer` and exit 21/22 as appropriate. There is no `open(...,
O_CREAT)` or `fopen()` path in the program.

## Build

The default build is unchanged: `target/Makefile`, `target/sdv.mk`,
`scripts/rl_build.py`'s `ELFS`/`ARTIFACTS` and the default `all` target do not
mention this program. The standalone `target/resmgr.mk` is the only build
definition.

Opt in through the project runner (PowerShell):

```powershell
$env:RL_BUILD_RESMGR = '1'
.\.venv\Scripts\python.exe scripts\rl.py target-build
Remove-Item Env:RL_BUILD_RESMGR
```

With the variable set to exactly `1`, `scripts/rl_build.py` additionally
passes `MAKEFILES=target/resmgr.mk` to the same fixed
`scripts/qnx-env.cmd build` command, so the existing `all` target also builds
`rl-sensor-resmgr` into the same new build directory. The verified ELF digest
is recorded in the build manifest's top-level `optional_files` map, and the
resource-manager source hashes are added to `sources`. The deployable
`files` map is unchanged, so the normal deploy validation is byte-compatible;
`target-deploy` does **not** copy the optional ELF.

To build only the resource manager into an isolated directory without touching
`artifacts/build`, initialize the SDK in one CMD process and run the
standalone makefile with the same variables the runner uses:

```bat
call "<sdk>\qnxsdp-env.bat"
"%QNX_HOST%\usr\bin\make.exe" -f target/resmgr.mk ^
  "BUILD_DIR=artifacts/env/<session>/resmgr-bin" ^
  "CXX_DRIVER=q++.exe" "CXX_MODE="
```

HOST_ONLY evidence from the implementation session
`20261206T130010Z-a3b00200`:

- cross-build exit `0`:
  `artifacts/env/20261206T130010Z-a3b00200/0013-p2-02-resmgr-cross-build.log`
  (earlier attempts failed on the built-in `CXX` default and a C++ handler
  type mismatch; both are retained);
- ELF check passed (ELF64, little-endian, x86-64, interpreter
  `/usr/lib/ldqnx-64.so.2`):
  `artifacts/env/20261206T130010Z-a3b00200/0014-p2-02-resmgr-readelf.log`;
  47,848 bytes;
- opt-in merge dry run shows `rl-sensor-resmgr` in `all` only when
  `MAKEFILES=target/resmgr.mk` is set:
  `artifacts/env/20261206T130010Z-a3b00200/0006-p2-02-resmgr-optin-make-dry-run.log`.

These are host cross-compile receipts, not live QNX evidence.

## Deploy, run and verify

Commands use the verified `qnx-target` SSH alias (user, host, port and pinned
host key come from the local receipt). Replace `<build-id>`, `<release>` (the
deployed `bin/rl-<build-id>` directory), `<session>`, `<count>` and `<pid>`
with local values. Run `target-deploy` first so the release directory exists.
Keep `scp -O` only when the guest needs the legacy SCP protocol; omit it for
SFTP.

```sh
# Optional artifact: copy manually into the deployed release directory.
scp -O artifacts/build/<build-id>/rl-sensor-resmgr \
  qnx-target:<release>/rl-sensor-resmgr
ssh qnx-target "chmod 755 <release>/rl-sensor-resmgr"
```

Start the server in terminal A, bounded to 60 s, and leave it in the
foreground so the heartbeat and fault lines are visible. `-t` allocates a
remote pty so Ctrl-C is delivered as SIGINT; without it, rely on the lifetime
or the SIGTERM command below:

```sh
ssh -t qnx-target "<release>/rl-sensor-resmgr -l 60"
```

Expected server output (values vary; the field names and widths do not):

```text
RESMGR_READY node=/dev/resiliencelab/sensor0 ctl=/dev/resiliencelab/sensor0.ctl uid=<uid> pid=<pid> data_mode=0644 ctl_mode=0600 record_bytes=78 max_lifetime_s=60
RESMGR status seq=1 ts_ns=<ns> speed_mm_s=8137 state=valid fault=none remaining_ms=0
RESMGR status seq=2 ts_ns=<ns> speed_mm_s=8274 state=valid fault=none remaining_ms=0
```

In terminal B, read whole records and query the devctl status:

```sh
ssh qnx-target "<release>/rl-sensor-resmgr --read 3"
ssh qnx-target "<release>/rl-sensor-resmgr --query"
```

Expected record read (three lines; `status` padded to 7 characters):

```text
seq=000000000001 ts_ns=<19 digits> speed_mm_s=+0008137 status=valid
seq=000000000002 ts_ns=<19 digits> speed_mm_s=+0008274 status=valid
seq=000000000003 ts_ns=<19 digits> speed_mm_s=+0008411 status=valid
```

Expected query:

```text
SENSOR status node=/dev/resiliencelab/sensor0 seq=... ts_ns=... speed_mm_s=... state=valid fault=none remaining_ms=0
```

Still in terminal B, exercise each bounded fault, then confirm self-expiry:

```sh
ssh qnx-target "echo 'fault stale 5' > /dev/resiliencelab/sensor0.ctl"
ssh qnx-target "<release>/rl-sensor-resmgr --read 2; <release>/rl-sensor-resmgr --query"
ssh qnx-target "sleep 6; <release>/rl-sensor-resmgr --query"
ssh qnx-target "echo 'fault invalid 5' > /dev/resiliencelab/sensor0.ctl"
ssh qnx-target "<release>/rl-sensor-resmgr --query"
ssh qnx-target "echo 'fault anomaly 5' > /dev/resiliencelab/sensor0.ctl"
ssh qnx-target "<release>/rl-sensor-resmgr --query"
ssh qnx-target "echo 'fault stale 31' > /dev/resiliencelab/sensor0.ctl; echo rc=\$?"
ssh qnx-target "echo clear > /dev/resiliencelab/sensor0.ctl"
```

For `fault stale 5`, reads must show `status=stale` and a frozen `ts_ns` across
the two records; after 6 s the query must show `state=valid` again. `fault
invalid 5` must show `status=invalid` and speed 0. `fault anomaly 5` must show
`status=valid` with speed 200000–200999. `fault stale 31` must be rejected
(the shell write reports failure) and terminal A must show one
`RESMGR_CONTROL result=rejected reason=invalid_fault ...` line.

Stop with Ctrl-C in terminal A (SIGINT), or send SIGTERM from terminal B after
finding the pid with `pidin`:

```sh
ssh qnx-target "pidin | grep rl-sensor-resmgr"
ssh qnx-target "kill -TERM <pid>"
```

Expected shutdown line in terminal A:

```text
RESMGR_STOP reason=signal:sigint seq=... uptime_ms=... exit=0
```

or `reason=signal:sigterm`. A foreground `-l 3` run (`ssh -t qnx-target
"<release>/rl-sensor-resmgr -l 3"`) must also exit by itself after about 3 s
with `RESMGR_STOP reason=max_lifetime ... exit=0`; this proves the hard limit,
including when no client ever connects.

If instead the client exits 24 with `SENSOR_QUERY_FAILED ... errno=2`, the
node was not attached: inspect terminal A for `RESMGR_UNAVAILABLE` and
interpret `reason=pathspace_denied` as described above. The server's 60 s
lifetime is a second safety net if both terminals are lost.

## Limits

- Live QNX validation: **BLOCKED**. The 3 s guest probe exited `20` with
  `RESMGR_UNAVAILABLE reason=pathspace_denied errno=1 detail=Operation not
  permitted`; no node was created and read/query/fault checks are `NOT_RUN`.
  Only host cross-compilation and this bounded attach probe exist.
- Not part of the default build, default manifest, default deploy or v1 event
  stream; the optional ELF must be copied manually and is not signed,
  versioned or included in release accounting.
- No `secpol_resmgr_attach()`, ACL, ability request or administrator setup.
  Node permissions are only the `0644`/`0600`/`0755` attributes above; the
  directory is world-traversable by design so the data node is reachable.
- Path attachment needs `PROCMGR_AID_PATHSPACE`; an ordinary account will
  normally be refused (exit 20). This is expected and cannot be worked around
  by creating `/dev/resiliencelab` in advance.
- Single instance of the pathname. A second instance attaches the same names
  and fails with `EEXIST`/exit 21 or may fail on the directory attach.
- Single-threaded dispatch; each heartbeat and query consumes sequence
  numbers. Short reads truncate a record; use 78-byte buffers.
- Fault duration is capped at 30 s and process lifetime at 300 s. Fault
  telemetry is stdout only; there is no integration with the Host, Gateway,
  UI, Supervisor or the frozen event schema.
- The record contains monotonic time since boot, not wall-clock time, and no
  checksum; a client must validate field boundaries and `seq` continuity
  itself.

## References

- QNX 8.0 `resmgr_attach()`:
  https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/r/resmgr_attach.html
- QNX 8.0 resource-manager and devctl guide:
  https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.getting_started/topic/s1_resmgr.html
- QNX 8.0 ability reference (`PROCMGR_AID_PATHSPACE`):
  https://www.qnx.com/developers/docs/8.0/com.qnx.doc.security.system/topic/manual/abilities_reference.html
- QNX 8.0 `iofunc_attr_init()`:
  https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/i/iofunc_attr_init.html
