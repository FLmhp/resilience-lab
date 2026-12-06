# Security policy and threat model

ResilienceLab is a local fault-recovery laboratory. It is not a production
service, a multi-user system, a sandbox, or a certified safety component.
This document states what is protected, what is not, and how to report a
problem.

## Scope and non-claims

- The project runs only project-owned simulated (`virtual_sdv`) workloads on
  an isolated QNX guest. There is no physical actuator, production plant or
  third-party target.
- No functional-safety certification is claimed. Nothing here is certified to
  ISO 26262, IEC 61508, IEC 62304 or any other standard.
- No security certification, penetration test, fuzzing campaign or supply-chain
  audit is claimed.
- VMware timing is not a hardware real-time guarantee. Security properties are
  separate from timing properties; neither is a certification.

## Assets

| Asset | Why it matters |
| --- | --- |
| Guest availability and local recovery | A malformed fault request must not be able to stop or corrupt unrelated processes |
| Raw event evidence | The verdict must be reproducible from the retained NDJSON, not from a screenshot or a UI claim |
| Host/guest SSH identity | The runner must talk only to the pinned project guest |
| Gateway session token | It authorizes the fixed control protocol for one session |
| Local configuration and receipts | They can contain a guest address, account and key paths; they must stay local |
| SDK and VM images | Licensed, non-redistributable, outside the public tree |

## Threat model

### In scope

1. **A local process or local user interacts with the REST API.** The API binds
   to loopback and has no authentication. Any local process that can connect
   can start or stop a run, read stored evidence and request analyses. The
   model assumes a single trusted operator on the host.
2. **A malformed request tries to escape a path, choose an arbitrary target or
   inject a command.** The design uses fixed allowlists, UUID validation and
   argument-vector process execution rather than a shell.
3. **A configuration claims a fault that is not part of the frozen set.** The
   config must match a canonical SHA-256 allowlist entry; the target also
   checks compiled-in name/hash pairs.
4. **Evidence is incomplete, truncated or tampered with after collection.**
   The verifier returns `INVALID` rather than repairing data; recorded SHA-256
   values allow an independent comparison.
5. **The dashboard displays stale or replay data as if it were live.** The API
   labels `data_mode`; the UI shows `LIVE`/`REPLAY` and `OFFLINE`/`STALE` when
   the API is unavailable.

### Out of scope

- A remote network attacker: the REST API, gateway and UI are loopback-only.
- A multi-tenant or hostile local user: the API has no authorization.
- A compromised host OS or a user with write access to the evidence tree: such
  a user can alter files and local hashes.
- Supply-chain compromise of Python, npm or the QNX SDK.
- Physical access to the guest, the VM image or the host.
- Denial of service through local resource exhaustion.
- Confidentiality of data at rest: evidence and configuration are not
  encrypted by this project.

## Trust boundaries and controls

### Host REST/SSE API

- `serve` calls uvicorn with `host="127.0.0.1"`; there is no configuration to
  bind another interface.
- CORS allows only `http://localhost:5173` and `http://127.0.0.1:5173`, does
  not allow credentials, and limits methods to `GET`, `POST` and `OPTIONS` and
  request headers to `Content-Type` and `Last-Event-ID`.
- CORS is a browser control, not authentication. A local non-browser client is
  not stopped by it.
- There is no API key, cookie, CSRF token, TLS, rate limit or audit log.
  Treat the API as a local operator console.
- Every error body is the bounded `{"error":{"code","message","retryable"}}`
  shape; unhandled errors return a generic message rather than a traceback.

### Gateway session token

- The host generates a 32-byte random token (`secrets.token_hex(32)`) per
  gateway session.
- The token is written as the first stdin line to `rl-gateway`. It is not
  accepted from argv, the environment or a log.
- The gateway compares it in constant time (`constant_time_equal`) and
  rejects before authentication with `UNAUTHORIZED`.
- The gateway listener accepts only the literal `127.0.0.1:8765`; stdio mode
  is the alternative. The host reaches the listener through a pinned SSH local
  forward.
- The token is zeroed after use in the gateway and replaced with
  `<redacted-token>` in host-visible sanitised text. API run views do not
  contain it.

### SSH and deployment

- The runner uses `StrictHostKeyChecking=yes` against a local pinned host-key
  file, `BatchMode=yes`, fixed `aes256-ctr` and
  `hmac-sha2-256-etm@openssh.com`, `HostKeyAlgorithms=ssh-ed25519`,
  `UpdateHostKeys=no`, `ForwardAgent=no`, `ClearAllForwardings=yes`,
  `ControlMaster=no`, `ProxyCommand=none` and `ProxyJump=none`.
- The local alias must resolve to the receipt endpoint; the runner rejects an
  indirection, a different account, a different port or a changed pin.
- Deployment refuses symlinked or existing release paths, rejects a stale or
  unverified build, uploads a fixed file set and verifies remote SHA-256.
- The target receipt contains a guest address and VMX identity. It is local
  and must not be committed.

### Process execution and command injection

- Host SSH/SCP invocations are argument vectors (`subprocess` with a list),
  not shell strings. There is no `shell=True` path.
- Remote commands are fixed program names and fixed modes. The small number of
  receipt-derived values (work directory, release directory) are quoted with
  `_sh_quote` before being embedded in a POSIX shell command.
- The gateway exposes exactly `HELLO`, `PING`, `START_RUN`, `GET_STATUS`,
  `STOP_RUN` and `GET_EVENTS`; it validates every frame against the shared v1
  contract.
- The supervisor accepts only fixed `--preset` values and `posix_spawn`s fixed
  executable names. It never accepts an arbitrary PID, command or path.
- The supervisor reaps and signals only PIDs it spawned; it does not call
  `waitpid(-1)`.
- The gateway spawns the supervisor in its own session, so a gateway exit or
  client disconnect cannot terminate the run.

### Fault-injection safety

- Only four fault types exist: `process_crash`, `ipc_delay`, `cpu_load` and
  `sensor_fault`. Faults default to `null`.
- Fault targets are literals (`fusion`, `sensor`, `cpuload`); there is no
  user-selected PID.
- Bounds are enforced by the contract: crash at a fixed instant, delay 1-30 ms
  for at most 2000 ms, CPU load 1-100% for at most 30,000 ms, sensor program at
  most 5000 ms with at most four modes.
- A fault is accepted only when the canonical config hash matches a frozen
  allowlist entry. The QNX gateway independently recomputes the hash and
  accepts only compiled-in presets.
- The CPU-load worker runs at `SCHED_OTHER`, so FIFO Sensor/Fusion/Control
  preempt it; it cannot starve the supervisor.
- No fault is injected into a production process, a third-party workload or a
  physical device.

### Path traversal and bounded input

The following checks are implemented and can be verified in source:

- `validate_run_id` requires a canonical lowercase UUID and is used before any
  run path is built.
- `RunPaths.file` rejects `/`, `\`, empty, `.` and `..` names.
- `EvidenceFile` rejects absolute paths, drive paths and any `..` component.
- Batch ids must be canonical UUIDs; batch result file names must be plain
  names without separators or `..`.
- A suite experiment path must be exactly `experiments/<allowlisted>.yaml`,
  not absolute and without `..`.
- An inline experiment is capped at 65,536 bytes; a run event file is capped
  at 50 MiB; API event pages are capped at 500 entries.
- The API and verifier parse JSON/NDJSON with strict duplicate-key and
  non-finite-number rejection where the frozen contracts require it.

### Evidence integrity

- The verifier consumes the raw NDJSON and returns `INVALID` for sequence
  gaps, duplicates, mixed run/boot ids, missing required summaries, truncation,
  dropped required records or a missing terminal event. It never invents data.
- `run.json` records `events.sha256` and the report SHA-256. The integrity
  route recomputes them and reports `sha256_matches`.
- The matrix `MANIFEST.sha256` and `release-check` verify retained files.
- These controls detect accidental corruption and many deliberate edits. They
  do not protect against an attacker who can rewrite both the evidence and the
  local metadata/manifest.

## Data handling

- Run views, health and capability responses do not include the gateway token
  or host paths.
- Live transport diagnostics are sanitised: the token and target-specific
  values are replaced before they are written to evidence.
- Diagnosis citations are filtered against real event ids; the default
  provider is local and rule-based. An external provider is only used when the
  application is explicitly created with one and `allow_external_diagnosis` is
  true.
- Raw logs, receipts, SDK paths, guest identity and credentials stay local.
  Do not paste unreviewed logs into a public issue.

## Reporting a vulnerability

Do not open a public issue that contains credentials, a token, a guest
address, a private path or raw evidence. Report the issue privately to the
repository owner through the contact channel published with the repository at
publication time. Contact details are provided by the repository owner on
publication and are intentionally not embedded in this file.

Include:

- the affected commit or file;
- the minimal reproduction;
- the impact (for example evidence integrity, command execution, guest
  availability);
- whether a credential or guest identity may have been exposed.

No personal contact address, token or secret should be committed to this
repository.

## Secure deployment checklist for an operator

1. Keep `.env.local`, `artifacts/`, the SDK and VM images out of version
   control.
2. Confirm the guest host key in the console before accepting it; never
   disable strict host-key checking.
3. Run the API on loopback only; do not put a proxy or port-forward in front of
   it.
4. Do not run as administrator; use a dedicated non-root guest account.
5. Review retained evidence before sharing it; it can contain guest identity
   and PIDs.
6. Keep the guest and host patched according to their vendors; this project
   does not manage their security updates.
7. Treat a capability marked `unsupported`, `disabled`, `BLOCKED` or
   `NOT_RUN` as unavailable, not as an implemented security control.

## No warranty

This repository is provided for experimentation. The absence of a `LICENSE`
file means no licence is granted; licensing is the repository owner's
decision. Nothing in this document is a warranty, a service-level agreement or
a safety case.
