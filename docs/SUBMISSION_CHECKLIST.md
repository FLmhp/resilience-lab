# Submission checklist (QNX Global Hackathon 2026)

Mapped from the official rules as summarized in
[QNX_HACKATHON_2026_GUIDE.md](QNX_HACKATHON_2026_GUIDE.md) section 8 and the
official Devpost rules. Status values are only `DONE`, `HUMAN_REQUIRED` or
`BLOCKED`.

**Internal deadline: 2026-12-15 18:00 UTC+8.** The official closing is
2026-12-15 14:00 EST / 2026-12-16 03:00 UTC+8. The internal deadline leaves a
nine-hour buffer. Core functionality freezes on 2026-12-14.

G4 is **BLOCKED_HUMAN_REQUIRED** until every `HUMAN_REQUIRED` row below is
genuinely completed. `scripts/rl.ps1 release-check` lists these rows separately
and never counts them as a PASS.

## Repository and engineering

| Item | Status | Evidence |
| --- | --- | --- |
| Project is new or substantially upgraded during the contest, with a traceable history | HUMAN_REQUIRED | Local baseline `baseline-p0-g3` exists; the owner must confirm the contest history and approve the exact public version. |
| Public GitHub/GitLab/Bitbucket repository, anonymously reachable | HUMAN_REQUIRED | No remote exists. Publishing requires the owner's approval. |
| Recognizable open-source licence in the repository | DONE (local) | Apache-2.0 `LICENSE` and `NOTICE` (copyright 2026 Hanpeng Ma) are in the tree; GitHub detection is checked after publication. |
| Repo contains source, legally distributable assets and reproducible build/run instructions | DONE | `README.md`, `docs/TUTORIAL.md`, `docs/quickstart.md`, `scripts/rl.ps1`, `host/requirements.lock`, `ui/package-lock.json`. Clean-copy host/UI checks are recorded in `docs/STATUS.md` (T11). |
| QNX version, target and toolchain are stated | DONE | QNX 8.0.0 x86_64, `gcc_ntox86_64`, GCC 12.2.0; `docs/environment.md`, `docs/quickstart.md`, `target/sdv.mk`. |
| Real QNX association with source paths, functions and build/run evidence | DONE | `target/common/ipc.hpp`, `target/supervisor/main.cpp`, `target/workloads/control.cpp`; build/run IDs and the formal matrix are recorded in `docs/STATUS.md`. Raw logs stay local. |
| English project description explains function, value, implementation and limits | DONE | `README.md` (problem, demonstration, architecture, results, limitations). |
| English tests/usage documentation | DONE | `README.md`, `docs/TUTORIAL.md`, `host/tests/`, `ui/README.md`. |
| No keys, commercial data, private information, proprietary SDK, unauthorized images or malicious functionality | DONE | `release-check` private/secret scan; `.gitignore`; `docs/PUBLIC_FILE_LIST.md`. A human must still review the final evidence bundle. |
| Frozen contracts and experiment parameters are not modified after measurement | DONE | `schemas/`, `experiments/`, `tests/fixtures/contract/v1.ndjson`, `docs/T10_PERFORMANCE_PARAMETERS.md` SHA-256; `docs/STATUS.md` records no post-result threshold change. |
| Raw evidence retained and linked honestly (no mock as live) | DONE | `artifacts/matrix/20261205T170231Z-b4ac436f/MANIFEST.sha256` (74 entries), `artifacts/runs/<uuid>/events.ndjson`; mock is labelled HOST_ONLY in `ui/test-support/mock-host.mjs`. Local only. |

## Submission form and media

| Item | Status | Evidence |
| --- | --- | --- |
| Devpost registration completed and account confirmed | HUMAN_REQUIRED | External account action; nothing submitted here. |
| Eligibility, legal adult age, residence and team representative confirmed | HUMAN_REQUIRED | Official rules section 3; requires human confirmation. |
| One primary track selected and project name matches the repository | HUMAN_REQUIRED | Recommended: Developer Tooling & Host Tools. Owner decides. |
| Demo video under 3 minutes showing the real target platform, uploaded to YouTube, URL entered | HUMAN_REQUIRED | Storyboard and shot list in `docs/DEMO_SCRIPT.md`; no video recorded or uploaded. |
| Tutorial-prize fields and public tutorial URL (only if entering that prize) | HUMAN_REQUIRED | `docs/TUTORIAL.md` is ready to publish; the owner decides whether to enter and supplies the URL. |
| AI-use and third-party-code/asset disclosure completed accurately | HUMAN_REQUIRED | The project uses AI-assisted development and third-party components; the owner must write the disclosure from the actual contribution record. |
| Projects available free for judging through 2027-01-29 17:00 EST | HUMAN_REQUIRED | Keep the repository and a lawful environment available; do not delete the submission snapshot. |
| Final formal submission (not a draft); confirmation, page URL, Git tag and commit SHA saved | HUMAN_REQUIRED | Only a local baseline tag exists. No release tag, push or Devpost action has been performed. |
| No copyrighted music, trademarks or unauthorized material in the video | HUMAN_REQUIRED | Human recording decision; `docs/DEMO_SCRIPT.md` forbids it. |

## Verification commands and evidence

```powershell
.\scripts\rl.ps1 release-check   # read-only public-tree, claim and manifest audit
.\scripts\rl.ps1 host-test       # HOST_ONLY pytest
.\scripts\rl.ps1 ui-test         # HOST_ONLY typecheck, component tests, build
```

- Required docs: `README.md`, `docs/PUBLIC_FILE_LIST.md`, `docs/TUTORIAL.md`,
  `docs/DEMO_SCRIPT.md`, `docs/SUBMISSION_CHECKLIST.md`, `docs/STATUS.md`.
- Formal matrix: `artifacts/matrix/20261205T170231Z-b4ac436f/` (local, ignored);
  `SUMMARY.md` + `MANIFEST.sha256`.
- Gates: G0-G3 PASS in `docs/STATUS.md`; G4 is
  `BLOCKED_HUMAN_REQUIRED`.
- Licensing: pending; the repository owner must choose and add the licence.
  Do not publish under an implied licence before that decision.

## Human sign-off

| Decision | Owner | Status |
| --- | --- | --- |
| Choose the project licence and add `LICENSE` | Repository owner | HUMAN_REQUIRED |
| Approve publication of the repository and any evidence bundle | Repository owner | HUMAN_REQUIRED |
| Record, review and upload the video | Presenter / owner | HUMAN_REQUIRED |
| Complete Devpost registration, disclosures and final submission | Team representative | HUMAN_REQUIRED |
| Confirm eligibility, team authority and prize category | Team representative | HUMAN_REQUIRED |
