# QNX-specific technologies used by ResilienceLab

This page lists the QNX 8.0 mechanisms actually present in the source, with
file and function pointers, and separates:

- **implemented and exercised** in a live QNX run (labelled from
  `docs/STATUS.md`);
- **implemented and exercised on the host only** (HOST_ONLY/REPLAY);
- **optional**, live-validated only with an operator-granted guest privilege (resource manager, kernel tracing, HAM).

Line numbers are not quoted because they move; the function names are stable
and can be found with a search in the named file. Only public repository files
are cited.

## Summary

| QNX feature | API or primitive | Where | Status |
| --- | --- | --- | --- |
| Channel creation | `ChannelCreate`, `dispatch_create_channel` | `target/common/ipc.hpp`, `ServerChannel::create` | Implemented; live in the T02/T04 matrix |
| Name service | `name_attach`, `name_detach`, `name_open`, `name_close` | `target/common/ipc.hpp`, `ServerChannel`, `open_endpoint_once` | Implemented; live duplicate-name and peer checks |
| Message passing | `MsgSend`, `MsgReceive`, `MsgReply`, `MsgError` | `target/common/ipc.hpp`, workload servers | Implemented; live cross-process RPC |
| Send/reply timeout | `TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_SEND \| _NTO_TIMEOUT_REPLY, ...)` | `target/common/ipc.hpp`, `rpc_send` | Implemented; live `ETIMEDOUT` and late `ESRCH` |
| Receive timeout | `_NTO_TIMEOUT_RECEIVE` | `ServerChannel::receive`, supervisor `health_thread`, `delay_ack_thread` | Implemented; bounds server slices |
| Pulses | `MsgSendPulse`, `MsgReceive` with `rcvid == 0`, `SIGEV_PULSE_PRIO_INHERIT` | `fusion.cpp` heartbeat/delay ack, supervisor health channel | Implemented; live restart/heartbeat path |
| Disconnect notification | `_NTO_CHF_DISCONNECT`, explicit no `_NTO_CHF_UNBLOCK` | `ServerChannel::create` | Implemented; name check asserts no unblock pulse |
| Process creation | `posix_spawn`, `posix_spawn_file_actions_*`, `POSIX_SPAWN_SETSID` | `supervisor/main.cpp`, `gateway/main.cpp` | Implemented; live child spawn |
| Process supervision | `waitpid(..., WNOHANG)`, `kill` on owned PIDs | `supervisor/main.cpp`, `gateway/main.cpp` | Implemented; live crash/restart and cleanup |
| Scheduling | `pthread_setschedparam(SCHED_FIFO)`, read-back, `SCHED_OTHER` for non-critical threads | `workload_common.hpp`, `ipc.hpp`, `telemetry.hpp`, `cpuload.cpp` | Implemented; FIFO 10 live |
| Monotonic clock | `clock_gettime(CLOCK_MONOTONIC)`, `clock_nanosleep(TIMER_ABSTIME)`, `clock_getres` | `timing.hpp`, probes, supervisor | Implemented; live 1 ms resolution |
| Process CPU clock | `clock_gettime(CLOCK_PROCESS_CPUTIME_ID)` | `workloads/cpuload.cpp` | Implemented; P1 live |
| Wall clock | `clock_gettime(CLOCK_REALTIME)` | `gateway/main.cpp` boot UUID, supervisor evidence | Implemented |
| Pipes and poll | `pipe`, `poll`, non-blocking `write`, `PIPE_BUF` framing | `telemetry.hpp`, supervisor collector | Implemented; live telemetry |
| SDK OpenSSL | `EVP_DigestInit/Update/Final` with SHA-256 | `target/common/contracts.cpp`, supervisor `sha256_file` | Implemented |
| Resource manager | `resmgr_attach`, `iofunc_*` | optional `target/resmgr/`; `docs/RESOURCE_MANAGER.md` | **PASS, optional: live with an operator-granted path-space ability (session `20261206T172625Z-e86f15ec`)** |
| Kernel tracing | `tracelogger` / instrumented kernel | `scripts/rl_trace.py`, `scripts/target/trace_session.sh` | **PASS, optional: live with an operator-granted trace ability** |
| HAM | `libham`, `ha/ham.h`, `ham`, `hamctrl` | optional `target/ham/`, `target/ham.mk` | **PASS, optional: live in one bounded root session; supervisor stays default** |

## 1. Channels and explicit ownership

`ServerChannel::create` in `target/common/ipc.hpp` does the three steps
explicitly instead of relying on a convenience wrapper:

```cpp
int chid = ChannelCreate(_NTO_CHF_DISCONNECT);
dispatch_t* dpp = dispatch_create_channel(chid, 0);
name_attach_t* attach = name_attach(dpp, name, 0);
```

Properties that matter:

- `_NTO_CHF_DISCONNECT` delivers a disconnect pulse when a client dies. The
  server handles `rcvid == 0` and detaches the connection instead of leaking
  it.
- `_NTO_CHF_UNBLOCK` is intentionally **not** set. A sender that times out is
  not later unblocked by a server reply. The T02 name check asserts that no
  `_PULSE_CODE_UNBLOCK` arrives (`unblock_pulse_seen=0`).
- `ServerChannel::destroy` follows the QNX 8 ownership split:
  `name_detach(attach, 0)` owns the dispatch context and channel; if only a
  dispatch context exists, `dispatch_destroy(dpp)` owns the channel; if only a
  channel exists, `ChannelDestroy(chid)`.
- `ServerChannel::receive` arms
  `TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_RECEIVE, ...)` when a bounded
  receive slice is requested, then calls `MsgReceive`.

Sensor and Fusion create their servers through this helper in
`target/workloads/sensor.cpp` (`main`) and `target/workloads/fusion.cpp`
(`main`). The run-scoped name is built by `build_run_name` as
`rl-<32 hex>-sensor` or `rl-<32 hex>-fusion`. A second attach for the same
name fails with `EEXIST`; the live preflight observed that rejection.

## 2. Name service and endpoint identity

- `open_endpoint_once` calls `name_open(name, 0)`, then
  `ConnectServerInfo(0, coid, &info)`, and accepts the connection only when
  the reported PID equals the registration PID, the connection is not
  `_NTO_COF_DEAD`, and the call succeeded for that exact coid.
- `open_endpoint_until` retries bounded discovery until a deadline and treats
  permission errors as terminal.
- `EndpointLink::start_discovery` runs the blocking `name_open` and
  `ConnectServerInfo` calls on a non-critical thread at `SCHED_OTHER`. The
  critical cycle consumes a bounded handoff and never performs a name lookup.
- `name_close` releases client connections; the server side uses
  `name_detach` as above.

Control uses `open_endpoint_until` in `target/workloads/control.cpp`; Fusion
uses it for its Sensor link. The T02 live check confirmed peer PID identity
and that a stale late reply is not usable.

## 3. Message passing and fixed wire format

The business protocol is two fixed-width structs in `target/common/ipc.hpp`:

- `Request`: 16 bytes, magic `0x524c5432` ("RLT2"), version 1, type,
  `request_id`, generation;
- `Reply`: 48 bytes, magic, version, type, length, `request_id`, generation,
  status, sample sequence, upstream status, sample time, speed and a reserved
  word.

Both have `static_assert` size checks; the sample-time offset is also
asserted. The server rejects a message unless `_msg_info.msglen`,
`srcmsglen`, magic, version, type, non-zero `request_id`, generation and
registered peer PID all match.

- `rpc_send` performs the client side with `TimerTimeout` followed
  immediately by `MsgSend`.
- `ServerChannel::receive` performs `MsgReceive`.
- Sensor's `sensor_server` and Fusion's `fusion_server` call `MsgReply` with
  the full fixed reply; malformed requests get `MsgError`.
- `reject_system_message` answers QNX name-service probes such as
  `_IO_DEVCTL` with `ENOSYS` instead of killing the server.
- A successful `rcvid > 0` always receives exactly one `MsgReply` or
  `MsgError`.

Observed live behavior (T02 preflight, quoted from `docs/STATUS.md` and
`docs/TUTORIAL.md`): a 3,000 µs SEND/REPLY timeout returned `ETIMEDOUT` after
3,351 µs; a server reply after that timeout returned `ESRCH`; the duplicate
name attach was refused with `EEXIST`.

## 4. TimerTimeout

Two distinct uses:

1. **Client SEND/REPLY bound** - `rpc_send` arms
   `_NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY` with `CLOCK_MONOTONIC`
   immediately before `MsgSend`. The configured bound is 3,000 µs protected
   and 30,000 µs unprotected. `RpcOutcome` records both the timer result and
   the send result so the event stream distinguishes `TIMEOUT`, `BAD_REPLY`,
   `ERROR` and `PEER_GONE`.
2. **Server receive slice** - `ServerChannel::receive`, `child_main`, the
   supervisor `health_thread` and the delay acknowledgement thread arm
   `_NTO_TIMEOUT_RECEIVE` so a server can check health/shutdown state instead
   of blocking forever.

The timer is armed after the connection is known good and immediately before
the call; it is not reused for several sends. A timeout is a policy input, not
"no data yet": protected Control degrades, unprotected Control keeps waiting.

## 5. Pulses

- `fusion.cpp` `heartbeat_thread` sends a 50 ms heartbeat pulse to the
  supervisor channel with `MsgSendPulse(..., SIGEV_PULSE_PRIO_INHERIT,
  kFusionHeartbeatPulse, generation)`.
- `fusion.cpp` `send_delay_ack` sends `kDelayAppliedPulse` and
  `kDelayClearedPulse` for the delay window.
- `supervisor/main.cpp` `run_fusion_experiment` creates a private health
  channel with `ChannelCreate(0)`, starts `health_thread`, and treats a
  missing heartbeat after 150 ms as a fusion failure.
- `run_fusion_delay` creates an acknowledgement channel and waits for the
  applied/cleared pulses before reporting success.
- Both supervisor threads call `MsgReceive`; `rcvid == 0` is a pulse. A real
  message (`rcvid > 0`) gets `MsgError(ENOSYS)` because these channels accept
  only pulses.

Pulse codes are application values based on `_PULSE_CODE_MINAVAIL` in
`target/common/ipc.hpp` (`+12` fusion heartbeat, `+20` delay applied, `+21`
delay cleared). The system disconnect pulse is handled by the server receive
loops.

## 6. Process creation and supervision

- Supervisor `create_pipes` builds registration, report and telemetry pipes,
  then calls `posix_spawn(&pid, child.executable, ...)`. The executable is a
  fixed literal (`./rl-sensor`, `./rl-fusion`, `./rl-control`, optional
  `./rl-cpuload`), never user input.
- Gateway `any_active_run` uses `posix_spawn` and
  `posix_spawnattr_setflags(POSIX_SPAWN_SETSID)` (with a fallback path) so the
  supervisor survives a gateway exit or client disconnect. It starts
  `./rl-supervisor`.
- Supervisor `reap_nonblocking` calls `waitpid(child.pid, &status, WNOHANG)`
  only for registered children. The source comment and code confirm the
  supervisor never calls `waitpid(-1)` and never signals a PID it did not
  spawn.
- Supervisor `cleanup_children` sends `SIGTERM`, then `SIGKILL`, only to its
  registered children. Gateway `STOP_RUN` sends `SIGTERM` to the registered
  supervisor PID.
- The gateway also reaps its exact supervisor child with `waitpid` in
  `service_run` and `any_active_run`.

The 60-second local watchdog is a supervisor deadline, not a host timeout. A
dedicated diagnostic observed it fire after 60.009870707 s of QNX monotonic
time, emit `RL_WATCHDOG_TIMEOUT`, and reap all three children with no
survivors (`docs/STATUS.md`, FIX-003).

## 7. Scheduling policy and priority

- `request_fifo_priority` in `target/workloads/workload_common.hpp` queries
  `sched_get_priority_min/max(SCHED_FIFO)`, clamps the requested priority,
  calls `pthread_setschedparam(pthread_self(), SCHED_FIFO, ...)`, then reads
  the policy and priority back with `pthread_getschedparam`. The record keeps
  requested and actual values plus the error.
- The project workloads request FIFO priority 10. The live matrix environment
  records `SCHED_FIFO`, policy code 1, priority 10, `sched_error=0`
  (`docs/STATUS.md` T10 environment record).
- Non-critical threads deliberately drop to `SCHED_OTHER`:
  `EndpointLink` discovery (`ipc.hpp`), telemetry drain (`telemetry.hpp`),
  Fusion delay/heartbeat helper threads, and the CPU-load worker
  (`cpuload.cpp`). This keeps name lookups, JSON encoding and load generation
  off the real-time path.
- The supervisor, gateway and CPU-load worker run at `SCHED_OTHER`; the
  Sensor/Fusion/Control loops at FIFO 10 preempt them.
- `target/probes/priority_probe.c` is a standalone probe that reads the
  original policy/priority, requests a non-highest FIFO priority, reads it
  back, and restores the original parameters. Permission failure is exit 3
  (BLOCKED), not PASS.

The API does not accept a scheduling policy, priority or CPU affinity from a
caller.

## 8. Clocks and absolute deadlines

- `target/common/timing.hpp` `monotonic_ns` uses
  `clock_gettime(CLOCK_MONOTONIC)`.
- `sleep_until` uses `clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, ...)`
  and retries `EINTR` against the same absolute deadline. A missed release is
  recorded as a skip; the loop does not run two cycles to catch up.
- The supervisor reads `clock_getres(CLOCK_MONOTONIC)` and gives all children
  one absolute T0. The recorded guest resolution is 1 ms.
- `target/probes/timing_probe.c` measures 100 absolute 10 ms releases in idle
  and ordinary-load modes; jitter is reported, never thresholded.
- `cpuload.cpp` uses `CLOCK_PROCESS_CPUTIME_ID` for its bounded duty cycle.
- `gateway/main.cpp` uses `CLOCK_REALTIME` and `CLOCK_MONOTONIC` to build the
  boot UUID; it does not use wall time for control.

All control decisions are monotonic. A wall-clock jump cannot move a release,
a deadline or the watchdog.

## 9. Pipes, non-blocking telemetry and poll

`target/common/telemetry.hpp` defines one `SpscRing` of 8192 records per
producer. The cycle thread pushes a fixed record only. A non-critical drain
thread:

- encodes the v1 NDJSON envelope;
- prefixes a 36-byte frame header carrying source, generation, sequence and
  cumulative produced/dropped counters;
- writes the whole frame with a single non-blocking `write`;
- treats `EAGAIN`/a full pipe as back-pressure, increments the dropped
  counter and emits `TELEMETRY_DROPPED` instead of blocking the cycle.

A frame is bounded to `36 + 4096` bytes and QNX `PIPE_BUF` is 5120, so a frame
is delivered whole or rejected. The supervisor collector is the only writer
of `events.ndjson`, multiplexes supervisor and child streams with `poll`, and
caps a run at 50 MiB. A preserved live overflow run recorded `ring_full` with
154 dropped Control records and was independently reverified `INVALID`
(`docs/STATUS.md`); this demonstrates the drop path, not a fresh controlled
overflow experiment.

## 10. SDK OpenSSL

The native side does not vendor a crypto library. It links the SDK's OpenSSL:

- `target/common/contracts.cpp` recomputes canonical SHA-256 with
  `EVP_DigestInit_ex(EVP_sha256())` for config and fixture hashing.
- `target/supervisor/main.cpp` `sha256_file` hashes evidence files with the
  same EVP API before reporting them.

`target/Makefile` links `rl-supervisor`, `rl-gateway` and
`rl-contract-check` with `-lcrypto` (gateway also `-lsocket`). The OpenSSL
library itself is part of the licensed QNX SDP and is not redistributed here.

## 11. Build and probe coverage

The target build (`target/Makefile`, `target/sdv.mk`) cross-compiles with
`gcc_ntox86_64`:

| Binary | Purpose |
| --- | --- |
| `rl-sensor`, `rl-fusion`, `rl-control` | Periodic workloads |
| `rl-cpuload` | Optional bounded CPU load |
| `rl-supervisor` | Process supervision, recovery, collector |
| `rl-gateway` | Six-operation control surface |
| `rl-contract-check` | Native v1 contract verification |
| `hello_qnx` | `uname`/`confstr` platform check |
| `cpp17_probe` | C++17 runtime check |
| `ipc_probe` | Channel, timeout, late reply, pulse cases |
| `timing_probe` | 100 absolute monotonic releases |
| `priority_probe` | FIFO request and read-back, then restore |

The probes exist to prove platform and primitive behavior. They are not part
of the control loop and cannot inject an arbitrary fault.

## 12. What is not used

### Resource manager

The default build does not produce a resource manager. The optional tree `target/resmgr/` (own `target/resmgr.mk`, 47,848 B, SHA-256 `50fa5362...`) registers `/dev/resiliencelab/sensor0` (0644) and `sensor0.ctl` (0600) with `resmgr_attach`, `iofunc_*` and `dispatch_*`. Without the path-space ability it exits 20 with `RESMGR_UNAVAILABLE reason=pathspace_denied`. Started once through `on -u qnxuser -A pathspace,allow,all`, it served real `stat`, `read`, `devctl`, stale-freeze, expiry, anomaly and out-of-range checks (9/9 PASS), and SIGTERM and SIGKILL both removed the node. It is not in the default build, deploy or v1 event contract. Receipt: `artifacts/baseline/p0-g3/20261206T172625Z-e86f15ec/p2-02-resmgr-live.json`. Details: `docs/RESOURCE_MANAGER.md`.

### Kernel tracing

The guest boots `procnto-smp-instr` and ships `tracelogger`; `traceprinter` runs on the host. As the unprivileged account, `tracelogger` fails with `tracelog_start: Operation not permitted`. With a trace ability granted through `on -u qnxuser -A trace,allow,all`, a 75 s capture during a protected C02 run produced 1,389,790 events (582,133 scheduler, 182,346 IPC kernel calls) with 0 dropped. A separate 60 s capture proves dropped-event detection (4,850 dropped). Kernel trace and application events stay separate. The trace start is anchored by two process-create events that agree within 15.7 ms; there are no `TraceEvent()` user markers, so no identity join is claimed. Receipt: `artifacts/baseline/p0-g3/20261206T172625Z-e86f15ec/p1-03-trace-live.json`.

### HAM

HAM is an optional QNX add-on package (`com.qnx.qnx800.target.os_services.ham` 0.0.2) installed into the host SDP (23 files, exit 0, no new EULA) and deployed to the guest for one bounded root session (session `20261206T181053Z-8238f0b9`, VMware snapshot `pre-ham-20261207`). HAM's own log shows a HAM-owned probe dying at 34.403950 s and being restarted at 34.404554 s (604 us); `rl-ham` measured 739 us death-to-restart signal. A supervisor-owned C02 run on the same guest took 103,738 us from exit to restart, which includes the frozen 100 ms backoff. The two numbers measure different things (HAM restarts a fixed probe, the supervisor restarts Fusion with a generation handoff) and are not a benchmark. One-owner guards refuse a run the supervisor already owns (exit 5) and refuse without explicit opt-in (exit 64). HAM is deprecated in the QNX 8.0 documentation in favour of QPLMS.

Receipt: `artifacts/baseline/p0-g3/20261206T181053Z-8238f0b9/p1-04-ham-live.json`.

### Other unused primitives

- `sched_setscheduler` is not called; the project uses
  `pthread_setschedparam` and reads back with `pthread_getschedparam`.
- `MsgDeliverEvent` is not called; pulses are sent with `MsgSendPulse`.
- `ThreadCtl`, `InterruptWait`, `procmgr_*`, interrupt attachment and
  hardware I/O are not used.
- There is no physical sensor, actuator, CAN, Ethernet field bus or
  production service. The workload is `virtual_sdv` only.

## 13. What the live evidence actually covers

From `docs/STATUS.md` and the T10 matrix:

- **LIVE_QNX:** native name service, channel creation, `MsgSend`/`MsgReply`,
  SEND/REPLY timeout, late-reply `ESRCH`, process crash/restart, generation
  handoff, delay window, CPU-load and sensor-fault presets, watchdog expiry,
  telemetry loss, gateway loss and local completion.
- **REPLAY / DERIVED:** mutation tests of preserved real logs (gap, duplicate,
  reorder, truncation, corrupt record, missing terminal event) and analysis
  endpoints over stored evidence. These are explicitly labelled, not new live
  faults.
- **HOST_ONLY:** host API/UI tests, synthetic fixtures and the mock dashboard
  server. They are not QNX evidence.
- **NOT_RUN:** a
  fresh controlled telemetry overflow and a physical board. The full matrix was
  also not run on the separate QEMU target. See
  [REPRODUCIBILITY.md](REPRODUCIBILITY.md) and
  `docs/HARDWARE_PORTABILITY.md` for the exact non-claims.
- **QEMU (separate target): PASS on the final build, not matrix evidence.**
  Image build, boot, authenticated SSH, deploy and smoke passed at 3 vCPU /
  1 GiB; the data image was rebuilt to a 512.56 MiB `/data` with
  `--data-size=510`. Ten consecutive protected C02 attempts passed with
  independent verifier verdicts (median 229.441 ms, limit 500), and
  B01/B02/C01/D01/D02 each passed once. The earlier one-PASS-in-three result was
  the FIX-011 Fusion teardown-heartbeat defect, not TCG non-determinism; those
  runs are retained as pre-fix history. See
  [QEMU_TARGET.md](QEMU_TARGET.md).
