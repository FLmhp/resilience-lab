# Building a Real-Time Fault Recovery Experiment with QNX 8.0 Native IPC

This codelab is a task-oriented companion to [TUTORIAL.md](TUTORIAL.md). It
takes you from a named QNX channel to a supervised crash experiment that you
can reproduce against the ResilienceLab guest. The hands-on sections contain a
**checkpoint** with a pass condition; do not continue past a failed checkpoint.

Everything marked **recorded** below comes from the repository's local
`artifacts/` tree. Commands that require the QNX SDK, a QNX guest and SSH are
not runnable on the public tree alone. The codelab exercise under `codelab/`
compiles with the same QNX 8.0 x86_64 toolchain as the product and was run on
the project's QNX 8.0 VMware guest; section 10.3 holds that recorded output.

## 0. How to use this lab

- Use placeholders in commands: `<SDP>` is the QNX SDP installation root,
  `<project>` is this repository, `<guest-ip>` and `<guest-user>` identify the
  QNX guest account, and `<guest-workdir>` is a writable directory on the
  guest. Quote `<SDP>` and `<project>` if their real paths contain spaces.
- Run host commands from the repository root in PowerShell unless a step says
  CMD. Guest commands run in the QNX shell.
- Keep `artifacts/` read-only unless a step tells you to create new evidence.
  Never overwrite a recorded run.
- The product runner is the authority for PASS/FAIL. The codelab programs are
  teaching aids and do not produce acceptance evidence.

Checkpoint map:

| # | Checkpoint | Pass condition |
| --- | --- | --- |
| 0 | Environment | `doctor` exits 0, E00 and E01 PASS |
| 1 | Build and deploy | `target-build` and `target-deploy` exit 0 |
| 2 | Send/reply timeouts | codelab `stall` reports `ETIMEDOUT`; a late reply is `ESRCH` |
| 3 | Pulses | codelab prints heartbeat pulses and a disconnect pulse |
| 4 | Process death | codelab `kill` reports peer gone |
| 5 | Product crash case | protected and unprotected crash cases complete |
| 6 | Local fallback | protected crash shows degraded output, not missing output |
| 7 | Recovery and generation | protected crash recovers in under 500 ms |
| 8 | Timing | zero deadline misses at baseline; jitter measured on the guest |
| 9 | Reproducible experiment | protected vs unprotected verdicts and reports reviewed |

## 1. Required environment

| Item | Requirement |
| --- | --- |
| Host OS | Native Windows 11 x64 (the recorded host), with Windows OpenSSH and CPython 3.12 |
| QNX SDK | QNX Software Development Platform 8.0, x86_64 target, GCC 12.2.0 `gcc_ntox86_64` |
| SDK access | QNX's free non-commercial developer licence: [QNX Everywhere](https://www.qnx.com/products/everywhere/) (myQNX account required). Read and accept QNX's terms; this repository does not redistribute the SDK. |
| Guest | An isolated, project-owned QNX 8.0 x86_64 VM. The recorded setup uses VMware Workstation with a pinned `.vmx` identity; QEMU can host a QNX BSP image for the manual codelab, but the product runner's target receipt expects VMware, so a QEMU guest is a learning path, not a runner path. 2 vCPU and 2048 MiB were used for the recorded results. |
| Guest access | Non-root account, SSH reachable from the host, and either an SFTP subsystem or legacy SCP (`scp -O`). The runner pins the host key. |
| Project | `docs/`, `target/`, `scripts/` and the project `.venv` from this repository |

Two warnings before you start:

1. A virtual machine is not a hardware real-time platform. All numbers in this
   lab are VM observations, not a worst-case execution-time proof.
2. Nothing here is a functional-safety claim. QNX OS for Safety is a separate
   product and certification; ResilienceLab does not claim it.

Official references used throughout:

- [ChannelCreate()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/c/channelcreate.html)
- [ConnectAttach()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/c/connectattach.html)
- [MsgSend()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsend.html)
- [MsgReceive()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgreceive.html)
- [MsgReply()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgreply.html)
- [TimerTimeout()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/t/timertimeout.html)
- [MsgSendPulse()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsendpulse.html)
- [name_attach()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/n/name_attach.html)
- [name_open()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/n/name_open.html)
- [QNX 8.0 product documentation](https://www.qnx.com/developers/docs/index.html)

### Checkpoint 0 — environment ready

```powershell
.\scripts\rl.ps1 doctor
```

Recorded PASS shape (values from `artifacts/env/20261206T100001Z-a3b00101/doctor.json`;
the printed lines come from `scripts/rl.py`):

```text
E00 host: PASS
E01 SDK: PASS — Toolchain: gcc Version: 12.2.0; variant gcc_ntox86_64; ...
```

Pass when the command exits `0` and both checks say `PASS`. Exit `3` means the
SDK, host or VM discovery is incomplete; fix that before continuing. Do not
weaken SSH host-key checking to make this step pass.

## 2. Learning objectives

By the end you should be able to:

1. Create a QNX channel, register a name, and connect to it without relying on
   `name_attach()`'s default flags.
2. Send and receive fixed-width messages, and validate the sender and payload
   before trusting a reply.
3. Arm `TimerTimeout()` on the SEND and REPLY blocked states and distinguish
   `ETIMEDOUT` from `ESRCH`, `EBADF` and a malformed reply.
4. Use pulses for a heartbeat and for death notification, and explain why a
   pulse is not a reliable data channel.
5. Supervise a child process, restart it with a new generation, and keep the
   control loop non-blocking during endpoint handoff.
6. Measure period, start jitter and deadline misses with `CLOCK_MONOTONIC`,
   and state what the measurement does *not* prove.
7. Run the same crash experiment with and without local recovery and read the
   verdict from recorded evidence.

## 3. Native message passing

The product uses three explicit server steps in `ServerChannel::create`
(`target/common/ipc.hpp`):

```cpp
int chid = ChannelCreate(_NTO_CHF_DISCONNECT);
dispatch_t* dpp = dispatch_create_channel(chid, 0);
name_attach_t* attach = name_attach(dpp, name, 0);
```

The flags matter:

- `_NTO_CHF_DISCONNECT` asks the kernel to deliver a disconnect pulse when a
  client connection dies. The server uses that to clean up.
- The product deliberately does **not** set `_NTO_CHF_UNBLOCK`. With the
  default unblock behaviour, a client that times out can be held in `MsgSend`
  until the server replies; the product wants the timer to unblock the client
  immediately. The name-check evidence records `without_unblock_flag=1` and
  `unblock_pulse_seen=0`.

A client connects by name:

```cpp
const int coid = name_open(name, 0);
```

`name_open()` is the named form of `ConnectAttach()`. When the channel ID is
already known (for example, a client telling a server where to send a pulse),
the explicit form is `ConnectAttach(0, pid, chid, _NTO_SIDE_CHANNEL, 0)`.
`_NTO_SIDE_CHANNEL` keeps the connection out of the file-descriptor range, so a
later `printf()` cannot accidentally write into it.

`name_open()` can probe the channel with an `_IO_*` message before it returns.
A server that treats every received message as a workload request will answer
the probe incorrectly or exit. The product's `reject_system_message()` answers
non-workload messages with `ENOSYS` and keeps serving.

The codelab server (`codelab/server.cpp`) implements the same three steps and
the same probe rejection. Its receive loop is:

```cpp
rcvid_t rcvid = MsgReceive(chid, &message, sizeof(message), &info);
if (rcvid == 0) {
    /* pulse, not a request */
} else if (rcvid > 0) {
    /* validate, then MsgReply(rcvid, ...) or MsgError(rcvid, ...) */
}
```

The product freezes its wire format with fixed-width structs and a
`static_assert` (`target/common/ipc.hpp`). The codelab does the same in
`codelab/common.hpp`:

```cpp
struct Request {
    uint32_t magic;
    uint16_t version;
    uint16_t type;
    uint32_t seq;
    int32_t client_pid;
    int32_t client_chid;
};
static_assert(sizeof(Request) == 20, "Request must stay fixed-width");
```

The server checks `info.msglen`, the magic, the version and that the payload
PID matches the kernel's `_msg_info.pid` before it replies. The authorization
decision uses `_msg_info.pid`, not the payload field; the payload comparison is
only an early reject for a stale or spoofed structure.

> **Why not `name_attach(NULL, ...)`?** That form allocates a dispatch context
> and a channel whose ownership and reply flags are implicit.
> The product needs explicit ownership and no unblock pulses, so it creates the
> channel and dispatch context itself and passes them to `name_attach()`.

### Checkpoint 1 — build and deploy the product

```powershell
.\scripts\rl.ps1 target-build
.\scripts\rl.ps1 target-deploy
```

Recorded build header (`artifacts/env/20261206T100004Z-d6e30493/0012-e04-sdk-cross-build.log`,
SDK path redacted to `<SDP>`):

```text
[rl] init 0
"<SDP>/host/win64/x86_64/usr/bin/qcc.exe" -Vgcc_ntox86_64 -Wall -Wextra -std=gnu17 "target/probes/hello_qnx.c" -o "artifacts/build/<build-id>/hello_qnx"
"<SDP>/host/win64/x86_64/usr/bin/q++.exe"  -Vgcc_ntox86_64 -Wall -Wextra -std=gnu++17 "target/workloads/sensor.cpp" -o "artifacts/build/<build-id>/rl-sensor"
```

Recorded successful deploy result
(`artifacts/env/20261205T111020Z-56f96b29/0069-e04-deploy-result.log`; file count
depends on the release):

```text
build_id=20261205T111051Z-134e9be3
files=10
scp_mode=sftp
remote_verify=download
result=PASS
```

Pass when `target-build` prints `PASS: verified QNX build ...` and
`target-deploy` prints `target-deploy: PASS (...)`. A `BLOCKED: Build inputs
changed after the verified build` means you edited a source after building;
rebuild first, then deploy.

## 4. TimerTimeout on send and receive

The core pattern in `rpc_send()` (`target/common/ipc.hpp`) is:

```cpp
RpcOutcome outcome;
uint64_t timeout = timeout_ns;
errno = 0;
outcome.timer_rc = TimerTimeout(CLOCK_MONOTONIC,
                                _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY,
                                nullptr, &timeout, nullptr);
outcome.timer_err = outcome.timer_rc == -1 ? errno : 0;
if (outcome.timer_rc == -1) { /* timer setup failed */ }
errno = 0;
outcome.rc = MsgSend(coid, request, request_size, reply, reply_size);
outcome.err = outcome.rc < 0 ? errno : 0;
```

Rules that the product enforces, and that the codelab copies:

1. Arm the timer **immediately before** `MsgSend()`. Any intervening kernel
   call can disarm or replace the timeout; QNX documents this explicitly.
2. The timeout is one-shot. Re-arm it for every request.
3. Use `CLOCK_MONOTONIC`. A wall-clock adjustment must not change a control
   deadline.
4. Treat a timer setup failure as an error, not as "no timeout".
5. Record both the timer result and the send result. `ETIMEDOUT` means the
   timer fired; a native error such as `ESRCH` means the peer or connection is
   gone.

The server uses the same call with `_NTO_TIMEOUT_RECEIVE` to bound an idle
receive without blocking shutdown forever:

```cpp
uint64_t slice_ns = 1000000000ULL;   /* 1 s */
TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_RECEIVE, nullptr, &slice_ns, nullptr);
rcvid_t rcvid = MsgReceive(chid, &message, sizeof(message), &info);
```

Recorded 3 ms send timeout and late-reply result
(`artifacts/env/20261206T100001Z-a3b00113/0025-t02-supervisor-name-check.log`, stdout):

```text
T02 name-check live rpc timeout_ns=3000000 timer_rc=0 timer_errno=OK timer_errno_value=0 send_rc=-1 send_errno=ETIMEDOUT send_errno_value=260 elapsed_us=3686 reply_timeout=1
T02 name-check live late_reply rc=-1 errno=ESRCH errno_value=3
T02 name-check live pulse_check unblock_pulse_seen=0 disconnect_pulses=0 error=OK without_unblock_flag=1
```

Recorded 250 ms probe timeout
(`artifacts/env/20261206T100001Z-a3b00111/0028-p03-send-run.log`, stdout; the
reply case is `0029-p03-reply-run.log`):

```text
P03 timeout_ns=250000000 timer_rc=0 timer_errno=OK timer_errno_value=0 send_rc=-1 send_errno=ETIMEDOUT send_errno_value=260 elapsed_ns=251679047 elapsed_ms=251 timing_ok=1 timing_envelope_ns=200000000..2000000000
```

In the reply case the server does receive the request; when it finally calls
`MsgReply()`, the client has already returned and the reply fails with `ESRCH`:

```text
P03 late_reply_rc=-1 late_reply_errno=ESRCH late_reply_errno_value=3 late_reply_rcvid=4611686022722355201 late_reply_after_client_return=1 late_reply_ok=1
```

### Checkpoint 2 — reproduce the timeout locally

```powershell
# On the host, build the codelab (details in section 10):
cmd /d /v:off /c "call <SDP>\qnxsdp-env.bat && mkdir codelab\build && make -f codelab/Makefile BUILD_DIR=codelab/build CXX_DRIVER=q++.exe"
```

Copy both binaries to `<guest-workdir>`, then on the guest:

```sh
./codelab-server --stall-ms 500 &
./codelab-client stall
```

Pass when the client prints `expected=ETIMEDOUT ... ok=1`, then
`recovery_ok=1`, then `result=PASS`. The server must print
`late_reply ... errno=ESRCH`. Section 10.3 holds the output recorded on a
QNX 8.0 guest.

## 5. Pulses: heartbeat and death notification

A pulse is a small kernel notification: a code and an integer value. It is
received with `rcvid == 0` and must never be passed to `MsgReply()`. It is
useful for "something happened", not for data transport.

The product defines application pulse codes above the system range
(`target/common/ipc.hpp`):

```cpp
inline constexpr int kFusionHeartbeatPulse = _PULSE_CODE_MINAVAIL + 12;
inline constexpr int kDelayAppliedPulse = _PULSE_CODE_MINAVAIL + 20;
inline constexpr int kDelayClearedPulse = _PULSE_CODE_MINAVAIL + 21;
```

The codelab defines one heartbeat code in `codelab/common.hpp` and sends it
from the server after each reply. A pulse needs a connection; the client tells
the server its channel ID, and the server creates a sender-side connection to
that channel:

```cpp
int pulse_coid = ConnectAttach(0, info.pid, request.client_chid,
                               _NTO_SIDE_CHANNEL, 0);
MsgSendPulse(pulse_coid, SIGEV_PULSE_PRIO_INHERIT,
             kHeartbeatPulse, static_cast<int>(request.seq));
ConnectDetach(pulse_coid);
```

The client receives it with a receive timeout:

```cpp
uint64_t timeout = 100000000ULL;   /* 100 ms */
TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_RECEIVE, nullptr, &timeout, nullptr);
rcvid_t rcvid = MsgReceive(pulse_chid, &pulse, sizeof(pulse), &info);
if (rcvid == 0 && pulse.code == kHeartbeatPulse) { /* heartbeat */ }
```

Death notification uses a different mechanism: the server created its channel
with `_NTO_CHF_DISCONNECT`, so when a client connection dies the server
receives `_PULSE_CODE_DISCONNECT` and calls `ConnectDetach(pulse.scoid)`. A
server that omits this flag leaks the kernel connection object and never learns
that the client vanished.

Recorded pulse delivery
(`artifacts/env/20261206T100001Z-a3b00111/0030-p04-run.log`, stdout):

```text
P04 pulse_send_rc=0 pulse_send_errno=OK pulse_send_errno_value=0 pulse_code=0 pulse_value=42
P04 server_recv_rcvid=0 server_pulse_code=0 server_pulse_value=42 server_recv_msglen=0 server_src_pid=0 pulse_ok=1
```

Two cautions:

- Pulse delivery is best-effort. If the receiver cannot keep up, the kernel can
  return `EAGAIN`, and pulses can be compressed or dropped under pressure. Do
  not use a pulse stream as the only copy of a measurement.
- A pulse sent to a process with a different user ID needs the
  `PROCMGR_AID_CONNECTION` ability. The codelab assumes the same project
  account for client and server, which is the normal lab setup.

### Checkpoint 3 — observe a heartbeat and a disconnect

On the guest, run the server in one shell:

```sh
./codelab-server
```

In a second shell:

```sh
./codelab-client ping --count 5
```

Expected shape: five replies, five `pulse=HEARTBEAT` lines, and a final
`ping ok=5/5 heartbeats=5 result=PASS`. Then start a client that stays
connected and kill it:

```sh
./codelab-client hold --seconds 60
# from a third shell, after noting the printed PID:
kill <client-pid>
```

The server must print `pulse=DISCONNECT scoid=...`. The disconnect pulse is the
server's proof that the client's connection ended; it is not an application
message and must not be replied to.

## 6. Process failure: what the client sees

A dead peer does not produce one universal errno. It depends on where the
client was when the peer disappeared and what state the connection is in.

| Observation | Meaning | Typical source |
| --- | --- | --- |
| `MsgSend` returns `-1` / `ETIMEDOUT` | The timer fired while the client was blocked in SEND or REPLY | Server is alive but slow or not replying |
| `MsgSend` returns `-1` / `ESRCH` | The peer process or connection is gone | Server exited or was killed |
| `MsgSend` returns `-1` / `EBADF` | The connection ID no longer refers to a valid connection | Connection closed or reused incorrectly |
| `MsgSend` returns `-1` / `ENOTCONN` or `EPIPE` | The connection is no longer usable | Peer death detected at the transport layer |
| `MsgReply` returns `-1` / `ESRCH` | The client already timed out or exited | Late reply after the client's timer fired |
| `name_open` returns `-1` / `ENOENT` | No server currently owns the name | Server released its name and exited |

The product maps these into telemetry categories rather than collapsing them
(`target/workloads/control.cpp`):

```cpp
if (outcome.err == ETIMEDOUT) {
    ipc_result = telemetry::IpcResultCode::Timeout;
} else if (outcome.err == ESRCH || outcome.err == EBADF ||
           outcome.err == ENOTCONN || outcome.err == EPIPE) {
    ipc_result = telemetry::IpcResultCode::PeerGone;
} else {
    ipc_result = telemetry::IpcResultCode::Error;
}
```

The distinction matters for recovery. A timeout may be transient and the same
endpoint can still answer. `ESRCH`/`EBADF` means the endpoint is dead, so the
supervisor's restart path is required. Treating both as "retry" hides a dead
peer; treating both as "fatal" turns a slow reply into an outage.

### Checkpoint 4 — kill the server

On the guest:

```sh
./codelab-server
# second shell:
./codelab-client kill
```

The client sends a `KILL` request, receives the reply, then sends again on the
same connection. Expected shape:

```text
CLB client kill reply_ok=1 errno=OK (0)
CLB client kill next_send rc=-1 errno=EBADF (9) peer_gone=1
CLB client kill reopen_ok=0 errno=ENOENT (2)
CLB client kill result=PASS
```

On the recorded run the second send failed with `EBADF`. The client also
accepts `ESRCH` and `ETIMEDOUT` and prints the one it saw. `reopen_ok=0`
proves the name was released. Section 10.3 holds the full recorded output.

### Checkpoint 5 — the product crash case

```powershell
.\scripts\rl.ps1 integration --case t04-crash-protected
.\scripts\rl.ps1 integration --case t04-crash-unprotected
```

Recorded protected result (selected fields;
`artifacts/env/20261206T100001Z-a3b00114/integration-t04-crash-protected.json`):

```json
"metrics": {
  "control.deadline_miss_rate": "0",
  "control.valid_output_rate": "1",
  "telemetry.required_dropped": "0",
  "recovery.duration_ms": "190.534"
}
```

Recorded unprotected comparison (selected fields;
`artifacts/env/20261205T171454Z-a4182ef2/integration-t04-crash-unprotected.json`):

```json
"metrics": {
  "control.deadline_miss_rate": "0",
  "control.valid_output_rate": "0.2",
  "telemetry.required_dropped": "0",
  "recovery.duration_ms": null
}
```

The unprotected run still exits `0` because the experiment completed and its
verdict is `PASS`; the advisory assertion
`control.valid_output_rate >= 0.99` is marked `FAIL`. That is the comparison:
without recovery, four out of five control cycles have no usable output.

## 7. Local fallback

The fallback decision is deliberately a pure function
(`target/workloads/fallback.hpp`), so it can be unit-tested and reasoned about
without a live system:

```cpp
inline ControlOutput fallback() {
    ControlOutput output;
    output.speed_mm_s = 0;
    output.state = OutputState::Degraded;
    output.output_valid = true;
    return output;
}
```

`Control` calls it only when the current sample is unusable. A sample is usable
only if all of these hold:

- the generation matches the current registered Fusion generation;
- the timestamp is not stale and not in the future;
- the sequence did not regress, and reuse of the same sequence has the same
  timestamp;
- the value is in the accepted range;
- the reply structure is valid and the server's status is `Ok`.

If any check fails, the cycle ends with the fallback output. In protected mode
the output is `DEGRADED` with `speed_mm_s = 0` and `output_valid = true`. In the
unprotected comparison the output is `UNAVAILABLE`, so its valid-output rate is
`0.2` after a crash. That is why "no output" is not the same as "safe output".

Fallback is local. It does not require the host, the dashboard, the gateway or
an AI service. A control loop that must ask the network for permission to
degrade is not a local safety mechanism.

### Checkpoint 6 — inspect one degraded cycle

The recorded protected crash log
(`artifacts/env/20261206T100001Z-a3b00114/0027-t04-supervisor-fusion-crash-protected.log`)
shows Fusion's original process exiting on signal 9 and a new one starting:

```text
T02 supervisor service=fusion pid=4227097 ready_error=0 report=ready summary=0 completed=0 skipped=0 valid=0 degraded=0 rpc_ok=0 misses=0 ... exit=signal:9
T02 supervisor service=control pid=4227098 ... completed=1200 skipped=0 valid=1200 degraded=17 rpc_ok=1186 misses=0 ... exit=exit:0
T02 supervisor service=fusion pid=4231193 ready_error=0 report=summary summary=1 completed=392 skipped=0 valid=392 degraded=0 rpc_ok=392 misses=0 ... exit=exit:0
```

Pass when you can point to all three facts: the old Fusion died, Control
continued with 17 degraded cycles, and a new Fusion generation completed its
remaining cycles. The exact PID values are incidental.

## 8. Service recovery with generation

Recovery is more than `posix_spawn()` after `waitpid()`. The new server must be
distinguishable from the old one, or a late reply from generation 1 can be
mistaken for a current sample in generation 2.

The product does four things:

1. **Supervise only spawned children.** `target/supervisor/main.cpp` records
   every PID it spawned and reaps only those. It never scans arbitrary PIDs.
2. **Restart with a new generation.** The supervisor increments the generation
   and passes it to the child. The endpoint name is run-scoped, e.g.
   `rl-<32 hex>-fusion`; the generation travels in the endpoint record and in
   every RPC, not in the name itself.
3. **Keep the handoff off the critical thread.** `EndpointLink` in
   `target/common/ipc.hpp` uses a non-critical discovery thread to call
   `name_open()` until the new endpoint appears. The control thread never
   performs an unbounded `name_open()`.
4. **Require stable evidence.** A window is recovered only after three
   consecutive valid cycles from the new generation, which emits
   `RECOVERY_STABLE`. One lucky reply is not a recovery.

On the wire, every RPC carries `request_id` and `generation`. A late reply is
rejected while the new generation is current. The supervisor's restart budget
is bounded: the `fusion-restart-exhaust` preset reaches `LATCHED_FAILED` after
four generations with no fifth, rather than restarting forever.

### Checkpoint 7 — verify the recovery window

From the recorded protected crash:

```text
T04 run result=COMPLETED run_id=c73134b7-5aab-438d-a01b-9df1e3250a66 mode=protected events=2644 bytes=1235759 events_sha256=d1db6f147f731a837726184cb9ed786fca8a4b233a0006107c79774d8a5f410f
```

and these selected verification fields from
`artifacts/env/20261206T100001Z-a3b00114/integration-t04-crash-protected.json`:

```json
"recovery.duration_ms": "190.534"
"control.valid_output_rate": "1"
"assertions": [
  {"metric": "recovery.duration_ms", "op": "<=", "expected": "500", "actual": "190.534", "status": "PASS"}
]
```

Pass when the recovery duration is present (not `null`), at or below 500 ms, and
the valid-output rate is 1. A `null` recovery with valid output 1 means "no
fault occurred", not "recovery was instantaneous".

## 9. Timing measurements

Use `CLOCK_MONOTONIC` for every interval and deadline:

- `clock_gettime(CLOCK_MONOTONIC)` gives a non-adjustable timestamp.
- `clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, ...)` sleeps until an
  absolute deadline, so it does not accumulate drift.
- A missed release is recorded, not caught up. Running two cycles back to back
  to "catch up" creates a burst that is worse than the original miss.

The definitions used in this lab:

- **Release** — the absolute time `T0 + i * period` at which cycle `i` should
  start.
- **Start jitter** — `actual_start - release`. Positive means late.
- **Finish time** — the timestamp after the cycle's work and RPC complete.
- **Deadline miss** — the cycle finishes after the next release
  (`finish > release + period`). A cycle can start late and still finish within
  its period; report both numbers rather than hiding one.

Recorded timing-probe jitter
(`artifacts/env/20261206T100001Z-a3b00111/0032-p05-ordinary-run.log`, stdout):

```text
P05 mode=ordinary expected=100 completed=100 skipped=0 samples=100
P05 jitter_ns min=527487 max=1642615 mean=881167.050
P05 monotonic=yes
P05 result=PASS
```

Recorded fault-free workload timing
(`artifacts/env/20261206T100001Z-a3b00113/integration-t02-baseline.json`):

```json
"timing": {
  "control_deadline_us": 10000,
  "control_max_finish_us": 5982,
  "sensor_max_finish_us": 2163,
  "fusion_max_finish_us": 1814
}
```

Recorded 30 ms IPC-delay comparison, round 1
(`artifacts/matrix/20261206T153820Z-20b12e7f/SUMMARY.md`):

| Case | Mode | Deadline miss rate | Valid output rate | Cycles |
| --- | --- | --- | --- | --- |
| D01 | unprotected | 0.101 | 0.909 | 1132/1200 |
| D02 | protected | 0 | 1 | 1200/1200 |

The unprotected delay case has a 10.1% miss rate because the 30 ms delay
exceeds the 10 ms period and it neither times out early nor degrades. The
protected case times out, degrades to fallback, and returns to valid output.

The codelab `bench` command performs the same measurement on a small scale:

```sh
./codelab-client bench --count 200 --period-ms 10
```

It prints `cycles`, `period_ms`, `rtt_min_us`, `rtt_max_us`,
`start_jitter_max_us` and `misses`. A `PASS` means every reply was structurally
valid, not that the platform is hard real-time.

### Checkpoint 8 — timing sanity check

```powershell
.\scripts\rl.ps1 integration --case t02-baseline
```

Pass when the JSON at
`artifacts/env/<session>/integration-t02-baseline.json` contains these selected fields:

```json
"marker": {
  "completed": 1200,
  "skipped": 0,
  "rpc_ok": 1200,
  "normal": 1200,
  "degraded": 0,
  "misses": 0,
  "reaped": 3
}
```

and `control_max_finish_us` is below `control_deadline_us` (10000 in the
recorded run). Do not compare these microseconds with a hardware datasheet.

## 10. The codelab exercise

`codelab/` is a minimal, self-contained client/server pair:

| File | Purpose |
| --- | --- |
| `codelab/common.hpp` | Fixed-width request/reply, pulse code, monotonic clock, absolute sleep |
| `codelab/server.cpp` | Named channel, receive loop, late reply, heartbeat pulse, disconnect, kill |
| `codelab/client.cpp` | Connect, timed RPC, heartbeat receive, ping/bench/stall/kill/hold |
| `codelab/Makefile` | Same `qcc`/`q++`, `gcc_ntox86_64`, `-std=gnu++17` conventions as `target/Makefile` and `target/sdv.mk` |

### 10.1 Compile (verified)

The QNX SDK environment must be initialized in the same CMD process as the
compiler. This is the supported build command; the compile check in this
checkout used the same toolchain and flags with a temporary output directory
(exit `0`, two QNX ELF64 x86-64 binaries):

```bat
cmd /d /v:off /c "call <SDP>\qnxsdp-env.bat && mkdir codelab\build && make -f codelab/Makefile BUILD_DIR=codelab/build CXX_DRIVER=q++.exe"
```

If your SDK installs `qcc.exe` but not `q++.exe`, use the product runner's
fallback driver:

```bat
cmd /d /v:off /c "call <SDP>\qnxsdp-env.bat && mkdir codelab\build && make -f codelab/Makefile BUILD_DIR=codelab/build CXX_DRIVER=qcc.exe CXX_MODE=-lang-c++"
```

If `make` is not on `PATH` after the SDK initialization, replace `make` with
`"%QNX_HOST%\usr\bin\make.exe"` in the commands above.

Direct one-file invocation, useful when debugging the Makefile:

```bat
cmd /d /v:off /c "call <SDP>\qnxsdp-env.bat && qcc -Vgcc_ntox86_64 -lang-c++ -Wall -Wextra -std=gnu++17 codelab\server.cpp -o codelab\build\codelab-server"
```

The output is a dynamically linked QNX x86-64 executable. Confirm it with the
SDK's `ntox86_64-readelf.exe`; the compile check for this codelab saw
`Machine: Advanced Micro Devices X86-64`, `Type: DYN` (PIE) and the interpreter
`/usr/lib/ldqnx-64.so.2` in both binaries.

### 10.2 Deploy and run (needs a QNX guest)

```powershell
scp codelab\build\codelab-server <guest-user>@<guest-ip>:<guest-workdir>/
scp codelab\build\codelab-client <guest-user>@<guest-ip>:<guest-workdir>/
```

If the guest has no SFTP subsystem, use legacy SCP for both commands:

```powershell
scp -O codelab\build\codelab-server <guest-user>@<guest-ip>:<guest-workdir>/
```

On the guest:

```sh
cd <guest-workdir>
chmod +x codelab-server codelab-client
./codelab-server
```

In a second shell:

```sh
./codelab-client ping --count 5
./codelab-client bench --count 200 --period-ms 10
./codelab-client stall
./codelab-client kill
```

`stall` can use the running server; `kill` makes the server exit, so start a
fresh server before repeating the kill demo.

### 10.3 Recorded output

This output was recorded on the project's QNX 8.0 x86_64 VMware guest from the
binaries built by the command above (`artifacts/env/20261206T110001Z-a3b00161/`).
Process IDs and timings vary from run to run. The server was started as
`./codelab-server --stall-ms 500`.

```text
CLB client reply seq=1 server_pid=40947737 rtt_us=35
CLB client pulse=HEARTBEAT value=1
...
CLB client ping ok=5/5 heartbeats=5 result=PASS
CLB client bench cycles=200 period_ms=10 rtt_min_us=14 rtt_max_us=106 start_jitter_max_us=1244 misses=0 result=PASS
CLB client stall expected=ETIMEDOUT rc=-1 errno=ETIMEDOUT (260) ok=1
CLB client stall recovery_ok=1 errno=OK (0)
CLB client stall result=PASS
CLB client kill reply_ok=1 errno=OK (0)
CLB client kill next_send rc=-1 errno=EBADF (9) peer_gone=1
CLB client kill reopen_ok=0 errno=ENOENT (2)
CLB client kill result=PASS
```

Server side, in the same run:

```text
CLB server late_reply seq=1 errno=ESRCH (3)
CLB server pulse=DISCONNECT scoid=65537
CLB server exit_on_kill seq=1
CLB server stopped
```

Two details differ from what you might expect. After the server exits, the
client's next `MsgSend` on the old connection fails with `EBADF`, not `ESRCH`.
`ESRCH` appears on the server side, when it replies to a client whose send had
already timed out. The jitter figure is a VMware guest measurement, not a
real-time guarantee.

An early version of this exercise answered every message with `ENOSYS` because
the guard for the `_IO_*` probe was inverted. It is fixed in `codelab/server.cpp`;
that failure was caught by this live run.

### 10.4 Validation status of this exercise

- Cross-compile: **PASS** with the QNX 8.0 `q++` driver, `-Vgcc_ntox86_64`,
  `-Wall -Wextra -std=gnu++17`.
- Guest execution: **PASS** on the VMware guest for `ping`, `bench`, `stall`
  and `kill` as recorded above (exit `0` each). The guest directory used was
  removed afterwards and no project processes remained.
- Not run on QEMU or physical hardware for this codelab exercise. The separate
  QEMU target was brought up later and, on the final build with a rebuilt
  512.56 MiB data image, passed image build, boot, authenticated SSH, deploy,
  smoke, 10/10 protected C02 attempts and each core row once
  (`docs/QEMU_TARGET.md`). This exercise itself was not
  deployed there. Physical hardware was not tested.

## 11. Reproducible product experiment

This is the path a new user should follow to reproduce the crash experiment
end to end. Run each command from the repository root.

```powershell
# 1. Host, SDK and VM discovery; exits 3 if something is missing.
.\scripts\rl.ps1 doctor

# 2. Cross-build and deploy the fixed QNX programs.
.\scripts\rl.ps1 target-build
.\scripts\rl.ps1 target-deploy

# 3. Fault-free baseline: name-service checks, 12 s workload, 1200 cycles.
.\scripts\rl.ps1 integration --case t02-baseline

# 4. Fault injection: kill Fusion at +4.0 s, protected and unprotected.
.\scripts\rl.ps1 integration --case t04-crash-protected
.\scripts\rl.ps1 integration --case t04-crash-unprotected

# 5. IPC delay: 30 ms for 1000 ms, protected.
.\scripts\rl.ps1 integration --case t04-delay-protected
```

Each integration command prints one line and writes a session JSON under
`artifacts/env/<session>/`. The host verifier runs automatically inside the
case; there is no separate `verify` action. The verdict is in the JSON and in
the final `RL_RESULT` line when you use the host `run` action:

```powershell
.\scripts\rl.ps1 run --config experiments/fusion-crash.yaml --mode protected
```

Recorded `RL_RESULT` from a real host run
(`artifacts/env/20261205T153146Z-b6b4a45b/0029-t08-t08-cli-run.log`; one line,
wrapped here for readability):

```text
RL_RESULT {"action": "run", "build_id": "20261205T143329Z-3e08191e",
"config_hash": "7c3fe4cb4bbd52131e1a30e805001ac702773ec345ab400be383fa2b57ef275f",
"data_mode": "live", "events": {"count": 2644, "path": "artifacts/runs/fc168fbe-5920-45e6-87db-98ab49230af4/events.ndjson", ...},
"exit_code": 0, "mode": "protected", "reasons": [], "run_id": "fc168fbe-5920-45e6-87db-98ab49230af4",
"scenario_id": "fusion-crash", "source_revision": "UNBORN", "state": "COMPLETED", "verdict": "PASS"}
```

Read the report:

```powershell
.\scripts\rl.ps1 report --run-id <run-id> --format html
```

The command prints `report <run-id>: <path> sha256=<hash>` and writes/points at
`artifacts/runs/<run-id>/report.html` and `report.json`. Re-verify stored events
without contacting QNX:

```powershell
.\scripts\rl.ps1 replay --run-id <run-id>
```

A replay prints `verdict=... identical=... data_mode=replay`. It is a
re-verification of recorded data, never a live QNX claim.

For the full formal matrix (three rounds of B01/B02/C01/C02/D01/D02, then
N01/E01-E05):

```powershell
.\scripts\rl.ps1 matrix --rounds 3
```

The matrix writes `artifacts/matrix/<matrix-id>/SUMMARY.md` and stops below its
free-space floor instead of deleting guest evidence.

### Checkpoint 9 — read the comparison

Pass when you can answer all of these from the JSON, not from memory:

1. Which run had `recovery.duration_ms = null` and why that is not a passing
   recovery? (Look for the unprotected C01 row.)
2. Which protected run has `control.valid_output_rate = 1` after a crash, and
   what was its recovery duration?
3. Which case has `control.deadline_miss_rate > 0`, and what fault caused it?
4. Which verdicts are `PASS` with an advisory assertion `FAIL`, and what does
   "advisory" mean for the verdict?

## 12. Expected output from recorded artifacts

Every value in this section is from a local artifact. The artifact paths are
relative and contain no credentials. Where a shape comes from the runner's
`print()` rather than a captured log, the caption says so.

### 12.1 Name-service and IPC checks

`artifacts/env/20261206T100001Z-a3b00113/0025-t02-supervisor-name-check.log`,
stdout (exact):

```text
T02 name-check live attach ok=1 chflags=DISCONNECT
T02 name-check live duplicate_attach rejected=1 errno=EEXIST errno_value=17
T02 name-check live open ok=1 endpoint_pid=3600408 connect_server_info=ok dead=0
T02 name-check live rpc timeout_ns=3000000 timer_rc=0 timer_errno=OK timer_errno_value=0 send_rc=-1 send_errno=ETIMEDOUT send_errno_value=260 elapsed_us=3686 reply_timeout=1
T02 name-check live server_received ok=1 rcvid=4611967497699065857 msglen=16 srcmsglen=16 src_pid=3592215 expected_pid=3592215 magic=524c5432 version=1 type=1 request_id=1 generation=1 system_messages_rejected=1 error=OK
T02 name-check live late_reply rc=-1 errno=ESRCH errno_value=3
T02 name-check live pulse_check unblock_pulse_seen=0 disconnect_pulses=0 error=OK without_unblock_flag=1
T02 name-check live child_reap ok=1 exit=0
T02 name-check result=PASS run_id=0b547ea9-f08b-458b-8b94-a5f760f36132
```

This one block demonstrates almost the whole contract: a live channel, a
duplicate name rejected with `EEXIST`, a verified endpoint PID, a 3 ms send
timeout, a structurally valid request, a late reply rejected with `ESRCH`, no
unblock pulse, and clean child reaping.

### 12.2 Fault-free baseline

`artifacts/env/20261206T100001Z-a3b00113/integration-t02-baseline.json` (selected fields):

```json
"baseline": {
  "exit_code": 0,
  "marker": {
    "completed": 1200, "skipped": 0, "rpc_ok": 1200,
    "normal": 1200, "degraded": 0, "misses": 0, "reaped": 3
  },
  "cycles": {
    "counts": {"sensor": 1200, "fusion": 600, "control": 1200},
    "timing": {
      "control_deadline_us": 10000,
      "control_max_finish_us": 5982,
      "sensor_max_finish_us": 2163,
      "fusion_max_finish_us": 1814
    }
  }
},
"result": "PASS",
"exit_code": 0
```

The runner's success line has this shape (from `scripts/rl_target.py`); the
marker values are the ones above:

```text
integration t02-baseline: PASS (build <build-id>, completed=1200 skipped=0 rpc_ok=1200 normal=1200 degraded=0 misses=0)
```

### 12.3 Protected crash

`artifacts/env/20261206T100001Z-a3b00114/0027-t04-supervisor-fusion-crash-protected.log`,
stdout tail (exact) and stderr service lines (unchanged priority fields elided as `...`):

```text
T04 run result=COMPLETED run_id=c73134b7-5aab-438d-a01b-9df1e3250a66 mode=protected events=2644 bytes=1235759 events_sha256=d1db6f147f731a837726184cb9ed786fca8a4b233a0006107c79774d8a5f410f
```

```text
T02 supervisor service=sensor pid=4227096 ready_error=0 report=summary summary=1 completed=1200 skipped=0 valid=1200 degraded=0 rpc_ok=592 misses=0 requested_priority=10 policy=1 priority=10 sched_error=0 exit=exit:0
T02 supervisor service=fusion pid=4227097 ready_error=0 report=ready summary=0 completed=0 skipped=0 valid=0 degraded=0 rpc_ok=0 misses=0 ... exit=signal:9
T02 supervisor service=control pid=4227098 ready_error=0 report=summary summary=1 completed=1200 skipped=0 valid=1200 degraded=17 rpc_ok=1186 misses=0 ... exit=exit:0
T02 supervisor service=fusion pid=4231193 ready_error=0 report=summary summary=1 completed=392 skipped=0 valid=392 degraded=0 rpc_ok=392 misses=0 ... exit=exit:0
```

The corresponding verification is the 190.534 ms recovery and 1.0 valid-output
rate quoted in section 8.

### 12.4 Unprotected crash

`artifacts/env/20261205T171454Z-a4182ef2/integration-t04-crash-unprotected.json` (selected fields):

```json
"mode": "unprotected",
"metrics": {
  "control.deadline_miss_rate": "0",
  "control.valid_output_rate": "0.2",
  "telemetry.required_dropped": "0",
  "recovery.duration_ms": null
},
"assertions": [
  {"metric": "control.valid_output_rate", "op": ">=", "expected": "0.99",
   "actual": "0.2", "status": "FAIL", "advisory": true}
],
"result": "PASS",
"exit_code": 0
```

This is the intended comparison, not a broken test: the experiment completed,
the advisory target was missed, and no recovery occurred.

### 12.5 Formal matrix summary

`artifacts/matrix/20261206T153820Z-20b12e7f/SUMMARY.md`:

| Case | Mode | Deadline miss rate | Valid output rate | Recovery ms | Dropped | Cycles |
| --- | --- | --- | --- | --- | --- | --- |
| B01 | protected | 0 | 1 | null | 0 | 1200/1200 |
| B02 | unprotected (advisory) | 0 | 1 | null | 0 | 1200/1200 |
| C01 | unprotected (advisory) | 0 | 0.201 | null | 0 | 1200/1200 |
| C02 | protected | 0 | 1 | 190.556 / 190.375 / 189.513 | 0 | 1200/1200 |
| D01 | unprotected (advisory) | 0.101 | 0.92 / 0.916 / 0.912 | null | 0 | 1132/1200 |
| D02 | protected | 0 | 1 | null | 0 | 1200/1200 |

C02's three rounds are listed individually; the cross-round median in the
matrix is 190.375 ms. The unprotected rows are the frozen naive comparison and
are not averaged into the protected results. The previous matrix
`20261206T134658Z-6b7c7edc` is retained as superseded history.

## 13. Troubleshooting

These are issues that actually occurred in this project, with the check that
found them.

### 13.1 Guest disk full (`ENOSPC`)

**Symptom:** a run aborts with `collector failed`; the guest is at 100%.

**Recorded cause:** the 63 MB `/data` volume filled. Each run leaves about
1.2 MB under the guest `runs/` directory. The runner's deployment preflight
needs the verified payload plus a 2 MiB reserve; fixed live presets need 4 MiB,
and larger acceptance runs need more. The formal matrix stops below an 8 MiB
floor.

**Check:**

```sh
df -k /data
```

**Fix:** stop, free only project-owned old releases or run files with explicit
approval, and never delete unrelated guest data. The current runner refuses to
start under the reserve; it does not silently delete evidence. A new volume
must be mounted and pinned before large back-to-back runs. See
`docs/STATUS.md` and `docs/DEFECT_REGISTER.md` for the recorded storage state.

### 13.2 SSH/SCP mode mismatch

**Symptom:** deployment ends with `SCP upload failed` or `target-deploy:
BLOCKED`.

**Recorded cause:** the target receipt records `scp_mode` as `sftp` or
`legacy`. Modern OpenSSH uses the SFTP subsystem by default; an older QNX
`sshd` may not provide it. The runner retries with legacy SCP (`scp -O`) only
when the SFTP error matches a missing-subsystem pattern. A cipher/MAC mismatch
or a missing host pin fails earlier.

**Check:** use the same pinned SSH options the runner uses, do not disable
`StrictHostKeyChecking`, and confirm both `ssh` and `scp` can reach the guest
with the project account. The recorded environment uses `aes256-ctr` and
`hmac-sha2-256-etm@openssh.com` with an Ed25519 host pin.

**Fix:** correct the receipt's `scp_mode` or install/configure the guest's SFTP
subsystem. Do not "fix" it by accepting an unknown host key or by copying the
SDK onto the guest.

### 13.3 SDK environment not initialized in the same process

**Symptom:** `qcc` is not found, the wrong compiler is used, or `doctor` reports
E01 BLOCKED.

**Cause:** the SDK's `qnxsdp-env.bat` sets `QNX_HOST`, `QNX_TARGET` and `PATH`
for the current CMD process. `scripts/qnx-env.cmd` also calls `setlocal`, so
variables do not leak back into the parent shell. A new terminal, a new
PowerShell session or a separate `cmd /c` does not inherit them.

**Check:**

```bat
cmd /d /v:off /c "call <SDP>\qnxsdp-env.bat && echo QNX_HOST=%QNX_HOST% && qcc -V"
```

**Fix:** run the environment script and the SDK command in the same CMD
invocation, exactly as the runner does. Do not hard-code a compiler path from a
different SDK installation.

### 13.4 Permissions and the non-root account

**Symptom:** a probe reports `EPERM`/`EACCES`, a smoke probe returns `3`, or
kernel tracing fails with `Operation not permitted`.

**Recorded examples:** P06 is classified `BLOCKED` when it cannot get the
real-time priority (`EPERM`/`EACCES`); `tracelogger -s 1` as the project
account failed with `tracelog_start: Operation not permitted`. The runner maps
permission errors to exit `3` (BLOCKED), not `FAIL`.

**Fix:** use the confirmed non-root project account, do not run as
administrator, and do not change host security settings. If RT priority or
tracing is required, that is a guest-administrator decision, not something the
runner should bypass.

### 13.5 Build inputs changed after the verified build

**Symptom:** `target-deploy` prints `BLOCKED: Build inputs changed after the
verified build.`

**Cause:** a source, Makefile or SDK file changed after the build manifest was
created, so the outputs no longer match the verified hashes.

**Fix:** rebuild with `target-build`, then deploy. Do not edit the manifest or
reuse an older deployment receipt.

### 13.6 Duplicate name (`EEXIST`)

**Symptom:** `name_attach` fails with `EEXIST`.

**Cause:** another process in the same namespace still owns the name. The
name-check deliberately attempts a duplicate attach and expects this failure;
outside the check, it means a previous run did not clean up.

**Fix:** stop the old project process, confirm it exited, and rerun. Names are
run-scoped (`rl-<32 hex>-fusion`) so two concurrent runs should not collide
unless they use the same run ID.

### 13.7 A server that dies on `name_open`

**Symptom:** `name_open` succeeds but the server exits or logs a malformed
request.

**Cause:** `name_open` may send an `_IO_*` probe before returning. A server that
assumes every received message is a 20-byte workload request will `MsgError` or
crash.

**Fix:** reject non-workload messages with `ENOSYS` and continue; see
`reject_system_message()` in `target/common/ipc.hpp` and `codelab/server.cpp`.

## 14. Limitations

Read these before quoting any number from this lab.

1. **A VM is not hard real-time evidence.** VMware/QEMU scheduling, host load,
   the guest's 2 vCPU configuration and the instrumented kernel
   (`procnto-smp-instr`) all affect the measurements. The recorded values show
   this configuration behaved as designed; they do not bound a physical target.
2. **No functional-safety claim.** ResilienceLab is not certified, not
   assessed to ISO 26262/IEC 61508, and not a substitute for QNX OS for Safety.
   A local fallback is a design pattern, not a safety case.
3. **No hardware validation.** No physical actuator, ECU, board or production
   network is in the loop. Faults are injected only into registered,
   project-owned simulated workloads.
4. **Pulses are best-effort.** The kernel may return `EAGAIN`, compress pulses
   or lose them if the receiver cannot keep up. Do not use a pulse as the only
   record of a measurement or a control decision.
5. **`name_open` has a spoofing caveat.** QNX documents that another server can
   own the name first. The product adds an endpoint-PID check through
   `ConnectServerInfo`, but this is not a general security boundary. For a
   production service, use a resource manager and a security policy.
6. **The codelab is teaching code.** It has no authentication, no resource
   manager, no rate limiting and no crash-safe persistence. Do not deploy it.
7. **Clock resolution is finite.** The recorded supervisor launch reports
   `clock_resolution_ns=1000000` (1 ms). Sub-millisecond claims need a
   higher-resolution timer and a measured platform, not an assumption.
8. **Evidence is local.** The public tree does not include the SDK, guest image,
   credentials or raw guest logs. `replay` re-verifies stored events and is
   labelled `data_mode=replay`; it is not a live QNX run.

## 15. Self-check

Before calling the lab complete, answer these without looking back:

1. Why does the product call `ChannelCreate()` itself instead of using
   `name_attach(NULL, ...)`?
2. What does `_NTO_CHF_DISCONNECT` deliver, and what does the server do with
   it?
3. Why must `TimerTimeout()` be armed immediately before `MsgSend()`?
4. What is the difference between `ETIMEDOUT`, `ESRCH` and `EBADF` in this
   design, and which one triggers a restart?
5. Why does a late `MsgReply()` return `ESRCH` after the client times out?
6. Why is a pulse unsuitable for carrying a sensor sample?
7. What makes a protected crash recover while an unprotected crash does not?
8. Why is a 190 ms recovery in a VM not a hard real-time guarantee?
9. Which matrix case has a deadline-miss rate above zero, and what fault
   produced it?
10. What does `data_mode=replay` prove, and what does it not prove?

## 16. Where to read next

- `target/common/ipc.hpp` — wire structs, channel creation, timeout RPC,
  endpoint handoff, name checks.
- `target/common/timing.hpp` — absolute `CLOCK_MONOTONIC` sleeps and the
  10 ms/20 ms periods.
- `target/supervisor/main.cpp` — spawn, `waitpid`, generation handoff,
  watchdog.
- `target/workloads/control.cpp` — sample validation, fallback, degraded state.
- `target/workloads/fallback.hpp` — the pure fallback function.
- [TUTORIAL.md](TUTORIAL.md) — the code walk-through this lab turns into
  checkpoints.
- [quickstart.md](quickstart.md) — the Windows runner and evidence layout.
- [QNX 8.0 documentation](https://www.qnx.com/developers/docs/index.html) —
  the authoritative API semantics; this lab summarizes, it does not replace it.
