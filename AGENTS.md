# ResilienceLab agent instructions

- Read the local Windows implementation plan and setup prompt under `docs/` when available; consult `docs/QNX_HACKATHON_2026_GUIDE.md` for competition compliance. Do not publish the local implementation documents.
- Use native Windows and an isolated project-owned VMware x86_64 QNX 8.0 guest. Use `scripts/rl.ps1` or the project CPython 3.12 runner. Initialize the lawful QNX SDP in the same CMD process as SDK commands.
- Inspect the workspace and respect existing work. Use the earliest unblocked task and its dependencies in `docs/STATUS.md`; stay within approved scope. Setup covers T00/T01 only. Report G0 and wait for separate approval before T02.
- Run acceptance checks, preserving real exit codes, relative evidence paths and source revision. Mark unrun checks explicitly; never present host tests, fixtures or replay as live QNX.
- Run only bounded, allowlisted operations on registered, project-owned simulated workloads. No arbitrary PID, command or endpoint, production system or physical actuator. Faults default off; keep recovery local and independent of UI, host and AI.
- Do not reinstall tools, change host security settings, run as administrator, or rebuild existing VMs. External account actions, initial SSH fingerprints, permission changes, destructive actions, licensing and publication require human action or approval.
- Keep credentials, license data, private paths and unreviewed logs local. Do not redistribute the SDK or VM images. Record blockers and unverified behavior instead of fabricating evidence.
