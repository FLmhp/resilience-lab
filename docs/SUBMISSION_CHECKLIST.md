# Submission checklist (QNX Global Hackathon 2026)

Mapped from the official rules as summarized in
[QNX_HACKATHON_2026_GUIDE.md](QNX_HACKATHON_2026_GUIDE.md) section 8 and the
official Devpost rules. Status values are only `DONE`, `HUMAN_REQUIRED` or
`BLOCKED`.

**Internal deadline: 2026-12-15 18:00 UTC+8.** The official closing is
2026-12-15 14:00 EST / 2026-12-16 03:00 UTC+8. The internal deadline leaves a
nine-hour buffer. Core functionality freezes on 2026-12-14.

G4 is **PASS (submitted)**. One ongoing obligation remains `HUMAN_REQUIRED`:
judging availability through 2027-01-29 17:00 EST. `scripts/rl.ps1
release-check` lists human items separately and never counts them as a PASS.

## Repository and engineering

| Item | Status | Evidence |
| --- | --- | --- |
| Project is new or substantially upgraded during the contest, with a traceable history | DONE | Public history at https://github.com/FLmhp/resilience-lab, release `v1.0.1`; the owner confirmed the contest history. |
| Public GitHub/GitLab/Bitbucket repository, anonymously reachable | DONE | https://github.com/FLmhp/resilience-lab is public and anonymously reachable. |
| Recognizable open-source licence in the repository | DONE | Apache-2.0 `LICENSE` and `NOTICE` (copyright 2026 FLmhp) are in the public repository at https://github.com/FLmhp/resilience-lab. |
| Repo contains source, legally distributable assets and reproducible build/run instructions | DONE | `README.md`, `docs/TUTORIAL.md`, `docs/quickstart.md`, `scripts/rl.ps1`, `host/requirements.lock`, `ui/package-lock.json`. Clean-copy host/UI checks are recorded in `docs/STATUS.md` (T11). |
| QNX version, target and toolchain are stated | DONE | QNX 8.0.0 x86_64, `gcc_ntox86_64`, GCC 12.2.0; `docs/environment.md`, `docs/quickstart.md`, `target/sdv.mk`. |
| Real QNX association with source paths, functions and build/run evidence | DONE | `target/common/ipc.hpp`, `target/supervisor/main.cpp`, `target/workloads/control.cpp`; build/run IDs and the formal matrix are recorded in `docs/STATUS.md`. Raw logs stay local. |
| English project description explains function, value, implementation and limits | DONE | `README.md` (problem, demonstration, architecture, results, limitations). |
| English tests/usage documentation | DONE | `README.md`, `docs/TUTORIAL.md`, `host/tests/`, `ui/README.md`. |
| No keys, commercial data, private information, proprietary SDK, unauthorized images or malicious functionality | DONE | `release-check` private/secret scan; `.gitignore`; `docs/PUBLIC_FILE_LIST.md`. A human must still review the final evidence bundle. |
| Frozen contracts and experiment parameters are not modified after measurement | DONE | `schemas/`, `experiments/`, `tests/fixtures/contract/v1.ndjson`, `docs/T10_PERFORMANCE_PARAMETERS.md` SHA-256; `docs/STATUS.md` records no post-result threshold change. |
| Raw evidence retained and linked honestly (no mock as live) | DONE | `artifacts/matrix/20261206T153820Z-20b12e7f/MANIFEST.sha256`, `artifacts/runs/<uuid>/events.ndjson`; mock is labelled HOST_ONLY in `ui/test-support/mock-host.mjs`. The matrix evidence ships in the release package. |

## Submission form and media

| Item | Status | Evidence |
| --- | --- | --- |
| Devpost registration completed and account confirmed | DONE | Devpost project `1334576-resiliencelab` was submitted on 2026-12-07. |
| Eligibility, legal adult age, residence and team representative confirmed | DONE | The owner confirmed eligibility, age, residence and team representation at submission. |
| One primary track selected and project name matches the repository | DONE | Developer Tooling & Host Tools; project name `ResilienceLab` matches https://github.com/FLmhp/resilience-lab. |
| Demo video under 3 minutes showing the real target platform, uploaded to YouTube, URL entered | DONE | `https://youtu.be/kdrzzoQC0I4` (public v3, 176.967 s, manual English captions); v2 https://youtu.be/8C4u0ioQIxo and v1 https://youtu.be/5wkb4GwDWhM are Unlisted and superseded. |
| Tutorial-prize fields and public tutorial URL (only if entering that prize) | DONE | Public tutorial https://github.com/FLmhp/resilience-lab/blob/master/docs/CODELAB.md; the owner decided the prize entry. |
| AI-use and third-party-code/asset disclosure completed accurately | DONE | Disclosures entered on the Devpost submission; wording in `docs/DEVPOST_SUBMISSION.md`. |
| Projects available free for judging through 2027-01-29 17:00 EST | HUMAN_REQUIRED | Keep the repository and a lawful environment available; do not delete the submission snapshot. |
| Final formal submission (not a draft); confirmation, page URL, Git tag and commit SHA saved | DONE | Devpost project `1334576-resiliencelab` submitted 2026-12-07; release `v1.0.1` and its tag commit are recorded in `docs/STATUS.md`. |
| No copyrighted music, trademarks or unauthorized material in the video | DONE | The owner reviewed the cut before upload; narration is locally synthesised and no third-party music, logo or trademark is used. |

## Verification commands and evidence

```powershell
.\scripts\rl.ps1 release-check   # read-only public-tree, claim and manifest audit
.\scripts\rl.ps1 host-test       # HOST_ONLY pytest
.\scripts\rl.ps1 ui-test         # HOST_ONLY typecheck, component tests, build
```

- Required docs: `README.md`, `docs/PUBLIC_FILE_LIST.md`, `docs/TUTORIAL.md`,
  `docs/DEMO_SCRIPT.md`, `docs/SUBMISSION_CHECKLIST.md`, `docs/STATUS.md`.
- Formal matrix: `artifacts/matrix/20261206T153820Z-20b12e7f/` (local, ignored);
  `SUMMARY.md` + `MANIFEST.sha256`.
- Gates: G0-G3 PASS in `docs/STATUS.md`; G4 is `PASS (submitted)`.
- Licensing: Apache-2.0 `LICENSE` and `NOTICE` are in the public repository.

## Human sign-off

| Decision | Owner | Status |
| --- | --- | --- |
| Choose the project licence and add `LICENSE` | Repository owner | DONE (owner-confirmed 2026-12-07) |
| Approve publication of the repository and any evidence bundle | Repository owner | DONE (owner-confirmed 2026-12-07) |
| Record, review and upload the video | Presenter / owner | DONE (owner-confirmed 2026-12-07) |
| Complete Devpost registration, disclosures and final submission | Team representative | DONE (owner-confirmed 2026-12-07) |
| Confirm eligibility, team authority and prize category | Team representative | DONE (owner-confirmed 2026-12-07) |
