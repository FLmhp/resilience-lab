# QNX 8.0 tutorial: from a timeout to a supervised recovery

This tutorial follows the code that actually runs in ResilienceLab. It teaches
the QNX primitives the project depends on - native message passing with real
send/reply timeouts, pulses, name registration, `waitpid`-based supervision,
generation handoff and bounded telemetry - and shows how to reproduce the
observed behaviour on a QNX 8.0 x86_64 guest.

Everything below is implemented in this repository. The observed values come
from the recorded runs in [STATUS.md](STATUS.md), not from a simulator.
VMware guest timing is not a hardware real-time guarantee.

## 0. What you will build

Three periodic QNX processes and one supervisor:

| Program | Source | Period / role |
| --- | --- | --- |
| `rl-sensor` | `target/workloads/sensor.cpp` | 10 ms producer of `speed_mm_s` samples |
| `rl-fusion` | `target/workloads/fusion.cpp` | 20 ms cache + RPC server for Control |
| `rl-control` | `target/workloads/control.cpp` | 10 ms consumer with a 10 ms deadline |
| `rl-supervisor` | `target/supervisor/main.cpp` | spawn, heartbeat, restart, generation handoff, collector |

The shared constants are in `target/common/timing.hpp` and
`target/common/ipc.hpp`. The supervisor and children share one absolute
`CLOCK_MONOTONIC` T0; a cycle is released at `T0 + i * period` and is never
caught up after a miss.

## 1. Create a channel you own, then register a name

`name_attach(NULL, name, flags)` allocates and owns a dispatch context and
channel, and its default flags can change reply behaviour. ResilienceLab needs
explicit ownership and no unblock pulses, so `ServerChannel::create`
(`target/common/ipc.hpp`) does the three steps itself:

```cpp
int chid = ChannelCreate(_NTO_CHF_DISCONNECT);   // no _NTO_CHF_UNBLOCK
dispatch_t* dpp = dispatch_create_channel(chid, 0);
name_attach_t* attach = name_attach(dpp, name, 0);
```

Why this matters:

- `_NTO_CHF_DISCONNECT` delivers a disconnect pulse when a client dies, so the
  server can detach the connection instead of leaking it.
- **Not** setting `_NTO_CHF_UNBLOCK` means a blocked sender that times out is
  not later unblocked by a server reply. The project's name check asserts that
  no `_PULSE_CODE_UNBLOCK` arrives (`unblock_pulse_seen=0`).
- Destruction follows the same ownership split: `name_detach(attach, 0)` owns
  `dpp`/`chid`; if only `dpp` exists, `dispatch_destroy(dpp)` owns `chid`; if
  only `chid` exists, `ChannelDestroy(chid)`.

The name is run-scoped, for example `rl-<32 hex>-fusion`, built by
`build_run_name`. A second attach for the same name in the same namespace fails
with `EEXIST`; the observed preflight rejected the duplicate instead of
overwriting it.

## 2. Freeze the wire format

Every business message is a fixed-width struct with a `static_assert`
(`target/common/ipc.hpp`):

```cpp
struct Request {
    uint32_t magic;       // 0x524c5432 "RLT2"
    uint16_t version;     // 1
    uint16_t type;        // SensorFetch | FusionControl
    uint32_t request_id;
    uint32_t generation;
};
struct Reply {              // 48 bytes, abridged
    uint32_t magic;
    uint16_t version;
    uint16_t type;
    uint32_t length;
    uint32_t request_id;
    uint32_t generation;
    int32_t  status;
    uint32_t sample_seq;
    /* reserved, sample_time_us and speed_mm_s follow */
};
static_assert(sizeof(Request) == 16, "Request must stay fixed width");
static_assert(sizeof(Reply) == 48, "Reply must stay fixed width");
```

The server checks `_msg_info.srcmsglen`, `msglen`, magic, version, type,
`request_id != 0`, generation and the registered peer PID before it treats a
request as valid. A short reply or a native error is never a usable sample.

`name_open` can send an `_IO_DEVCTL` probe before it returns a connection.
`reject_system_message` answers such messages with `ENOSYS` and keeps the
server alive; without this check the probe looks like a malformed workload
request.

## 3. Arm the timeout immediately before `MsgSend`

This is the core of the project (`rpc_send` in `target/common/ipc.hpp`):

```cpp
uint64_t timeout = timeout_ns;                 // 3,000,000 ns protected
int timer_rc = TimerTimeout(CLOCK_MONOTONIC,
                            _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY,
                            nullptr, &timeout, nullptr);
// ... record timer_rc/timer_errno ...
long rc = MsgSend(coid, request, sizeof(request), reply, sizeof(reply));
```

Rules that the code enforces:

1. Arm the timer **after** the connection is known good and **immediately
   before** `MsgSend`. Do not reuse a stale timer for several sends.
2. On timeout, `MsgSend` returns `-1` with `errno == ETIMEDOUT`. The observed
   preflight used a 3,000 µs timeout and returned `ETIMEDOUT` after 3,351 µs.
3. A server that replies after the client timed out gets `-1`/`ESRCH` from
   `MsgReply`. The preflight proves this with a real cross-process late reply.
4. Do not treat the timeout as "no data yet" without a policy. Control turns it
   into `DEGRADED` and a defined zero-speed output; the unprotected comparison
   keeps waiting and misses deadlines instead.

`RpcOutcome` records both the timer result and the send result, so the event
log can distinguish `TIMEOUT` from `BAD_REPLY`, `ERROR` or `PEER_GONE`.

## 4. Receive pulses and messages correctly

The server receive loop handles three cases:

```cpp
rcvid_t rcvid = MsgReceive(chid, &message, sizeof(message), &info);
if (rcvid == 0) {
    // pulse: _PULSE_CODE_DISCONNECT -> ConnectDetach(pulse.scoid)
} else if (rcvid > 0) {
    // message: validate, then MsgReply or MsgError
}
```

- `rcvid == 0` is a pulse, not a client request. A disconnect pulse means the
  peer connection is gone; detach it and do not reply.
- A valid `rcvid > 0` must always get exactly one `MsgReply` or `MsgError`.
- `TimerTimeout(..., _NTO_TIMEOUT_RECEIVE, ...)` bounds the receive slice so the
  server can check its own health and shutdown state.
- The client sets and checks `request_id`, and the server echoes it. This is how
  a late reply is matched to the request that already timed out.

## 5. Use absolute deadlines, not relative sleeps

`target/common/timing.hpp`:

```cpp
inline int sleep_until(int64_t deadline_ns) {
    struct timespec deadline{...};
    int rc;
    do {
        rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &deadline, nullptr);
    } while (rc == EINTR);   // retry with the SAME deadline
    return rc;
}
```

`clock_nanosleep` with `TIMER_ABSTIME` does not accumulate drift. `EINTR` is
retried against the same absolute deadline. A missed release is recorded as a
skip; the loop does not run two cycles back to back to "catch up".

The supervisor starts the children with a 2 s startup reservation and gives them
one common T0. A child that is not ready before T0 fails the run instead of
silently joining late.

## 6. Decide fallback locally, with a pure function

`target/workloads/fallback.hpp` is deliberately trivial:

```cpp
inline ControlOutput fallback() {
    return {0, OutputState::Degraded, true};
}
```

The decision to call it lives in the Control cycle (`target/workloads/control.cpp`).
A sample is usable only when all of these hold:

- generation equals the current registered Fusion generation;
- `sample_time_us` is not in the future;
- `now_us - sample_time_us <= 60,000 µs`;
- speed is in the frozen range (8000-10000 mm/s);
- the sample sequence did not regress, and a repeated sequence did not change
  its timestamp;
- the RPC reply is structurally valid, has status `Ok`, and matches
  `request_id`/generation.

If any check fails, the cycle ends with the fallback output. In protected mode
Control emits `DEGRADED` with `speed_mm_s = 0` and `output_valid = true`. In the
unprotected comparison it emits `UNAVAILABLE`, which is why its valid-output
rate is 0.2 after a crash.

A window is considered recovered only after **three consecutive valid cycles**
from the new generation, which emits `RECOVERY_STABLE`. This avoids calling one
lucky sample a recovery.

## 7. Supervise only what you spawned

`target/supervisor/main.cpp` owns the process lifecycle:

```cpp
constexpr int64_t kHeartbeatPeriodNs   = 50000000LL;   // 50 ms
constexpr int64_t kHeartbeatMissNs     = 150000000LL;  // 3 misses
constexpr int64_t kCrashBackoffNs      = 100000000LL;  // 100 ms
constexpr int     kCrashMaxRestarts    = 3;
constexpr int64_t kWatchdogNs          = 60000000000LL; // 60 s
```

- Children are started with `posix_spawn`; every PID is registered together
  with its service, run id and generation.
- `waitpid(pid, ..., WNOHANG)` is only called for registered children. The
  supervisor never calls `waitpid(-1)` and never signals a PID it did not
  spawn.
- Health is a 50 ms heartbeat; three missing heartbeats (150 ms) is the
  threshold. A real `waitpid` exit is an independent trigger.
- A restart waits 100 ms, increments the generation, registers the new PID with
  Sensor and Control, and emits `RECOVERY_STARTED`. More than three restarts
  latches `LATCHED_FAILED` and stops trying.
- The 60 s watchdog is the final cleanup bound. It is local to the supervisor;
  the host API and dashboard are not part of cleanup.

The frozen `fusion-restart-exhaust` preset kills each restarted generation
250 ms after it reports `Running`. The recorded matrix run for `E04` reached
`LATCHED_FAILED` after four generations with no fifth, which proves the budget
and latch path.

## 8. Hand off a generation without blocking the control loop

After a restart, Control must stop using the old endpoint and start using the
new one. Doing that on the critical thread would introduce an unbounded
`name_open`. `EndpointLink` (`target/common/ipc.hpp`) splits the work:

- A **non-critical discovery thread** runs at `SCHED_OTHER`. It calls
  `name_open`, then `ConnectServerInfo`, and accepts the connection only when
  the reported PID equals the registered PID, the generation matches, and the
  endpoint is not `_NTO_COF_DEAD`.
- The discovered `(coid, generation)` is published through a bounded handoff.
- The **critical consumer** calls `refresh()` at a safe point and swaps the coid
  only when it matches the current target generation.
- The old coid is retired by the non-critical thread after its last use; it is
  never closed while the critical thread might still use it.
- `update_target` only accepts a strictly newer generation, so a delayed notice
  from an old generation cannot roll the handoff backwards.

On the wire, every RPC still carries `request_id` and generation, so a late
reply from generation 1 is rejected while generation 2 is current.

## 9. Keep telemetry off the critical path

`target/common/telemetry.hpp`:

- each source gets its own fixed `SpscRing<Record>` with 8192 slots;
- the cycle thread only fills a fixed record and pushes it - no malloc, JSON,
  file or network I/O;
- one non-critical drain thread per producer encodes v1 NDJSON, frames it with
  a 36-byte header and a checksum, and writes it non-blocking;
- a run file is capped at 50 MiB; a full ring increments the dropped counter and
  emits `TELEMETRY_DROPPED` instead of blocking;
- the supervisor collector is the only writer of `runs/<run_id>/events.ndjson`,
  multiplexing supervisor records and child pipes.

The host verifier (`host/resiliencelab/evidence.py`) then checks sequences,
required sources, ordering, fault timing and recovery. Missing or truncated
telemetry makes the run `INVALID`; it is never filled in.

## 10. Reproduce it

On native Windows with the project `.venv` and a pinned QNX guest:

```powershell
.\scripts\rl.ps1 doctor
.\scripts\rl.ps1 target-build
.\scripts\rl.ps1 target-deploy
.\scripts\rl.ps1 integration --case t02-baseline
.\scripts\rl.ps1 integration --case t03-contract
.\scripts\rl.ps1 integration --case t04-crash-protected
.\scripts\rl.ps1 integration --case t04-delay-protected
```

`t02-baseline` runs the name-service preflight (duplicate `EEXIST`, endpoint PID
identity, 3 ms `ETIMEDOUT`, late `Reply`/`ESRCH`, no unblock pulse) and then the
12 s fault-free workload. `t04-crash-protected` injects `process_crash` at
+4.0 s and restarts Fusion. `t04-delay-protected` injects a 30 ms `ipc_delay`
for 1000 ms.

The host evidence verifier runs automatically; check the final `RL_RESULT` line
and the session JSON under `artifacts/env/<session>/`. Raw runs live under
`artifacts/runs/<run_id>/`.

Useful inspections (Python is in the project venv):

```powershell
# Count event kinds in a run
.\.venv\Scripts\python.exe -c "import json,collections,pathlib; p=pathlib.Path('artifacts/runs/RUN_ID/events.ndjson'); print(collections.Counter(json.loads(l)['kind'] for l in p.read_text().splitlines()))"

# Show the fault, process and recovery records in time order
.\.venv\Scripts\python.exe -c "import json,pathlib; p=pathlib.Path('artifacts/runs/RUN_ID/events.ndjson'); [print(e['kind'], e.get('generation'), e.get('reason','')) for e in map(json.loads,p.read_text().splitlines()) if e['kind'] in ('FAULT_APPLIED','PROCESS_EXITED','RECOVERY_STARTED','RECOVERY_STABLE','FALLBACK_ENTER','FALLBACK_EXIT')]"
```

For the full automated matrix:

```powershell
.\scripts\rl.ps1 matrix --rounds 1 --pilot   # excluded from G3 statistics
.\scripts\rl.ps1 matrix --rounds 3
```

## 11. Observed outcomes

From the formal matrix `20261206T153820Z-20b12e7f` (three rounds, protection
mode) and the T02 name preflight:

| Observation | Value |
| --- | --- |
| Name-service duplicate attach | rejected with `EEXIST` |
| 3,000 µs SEND/REPLY timeout | `ETIMEDOUT` at 3,351 µs |
| Late `MsgReply` after timeout | `ESRCH` |
| Unblock pulse with `_NTO_CHF_UNBLOCK` clear | `0` |
| Requested / effective scheduling | `SCHED_FIFO` priority 10 / policy 1, priority 10, `sched_error=0` |
| Clock | `CLOCK_MONOTONIC`, 1 ms resolution |
| Crash recovery (C02) | 190.375 ms median `[189.513, 190.556]`, n=3 |
| Crash valid-output rate (C02) | 1.0 |
| Protected deadline-miss rate (C02/D02) | 0 |
| Unprotected crash valid-output rate (C01) | 0.201 |
| Unprotected 30 ms delay miss rate (D01) | 0.101 |
| Restart budget | latched after 4 generations, no fifth |

These are VMware guest measurements. They show the policy works under this VM's
timing; they do not certify physical hardware.

## 12. Troubleshooting

| Symptom | Cause and check |
| --- | --- |
| `name_attach` fails with `EEXIST` | Another run still owns the run-scoped name. Confirm the previous run is gone before reusing an id. |
| `ChannelCreate`/`name_attach` fails with `EPERM`/`EACCES` | The account or security policy cannot create the channel/name. The runner reports a permission blocker (exit 3); do not weaken host or guest policy to work around it. |
| `MsgSend` returns `ETIMEDOUT` immediately | The timer was armed earlier and already expired. Arm it immediately before the send. |
| `MsgReply` returns `ESRCH` | The client timed out and its reply context was released. This is expected for late replies; the server must not treat it as success. |
| `sched_setscheduler` fails | The process did not get FIFO priority. Requested and actual priority are both recorded; a permission failure is a blocker, not a PASS. |
| `ENOSPC` on `/data` | The 63 MB guest volume filled. Stop, ask for approval, and remove only project-owned old releases/run files. |
| `collector failed` | The run file hit a transport or size limit. The run is `INVALID`; inspect `TELEMETRY_DROPPED` and the collector log. |

## 13. Where to read next

- `target/common/ipc.hpp` - wire structs, timeouts, endpoint handoff, name check.
- `target/supervisor/main.cpp` - spawn, heartbeat, restart, collector.
- `target/workloads/control.cpp` - the 10 ms decision path and fallback.
- `host/resiliencelab/evidence.py` - what the verifier accepts as a real run.
- `docs/STATUS.md` - the exact commands, run IDs and observed failures.
- `docs/DEMO_SCRIPT.md` - a three-minute live/replay demo plan.
