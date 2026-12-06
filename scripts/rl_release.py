"""Read-only release checks for the ResilienceLab public tree (T11).

Every check reads repository files and returns PASS/FAIL. Nothing is committed,
published or modified. Human-only submission items are listed separately and
are never counted as an automated PASS.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MATRIX_ID = "20261206T134658Z-6b7c7edc"
MATRIX = ROOT / "artifacts" / "matrix" / MATRIX_ID
CASE_ORDER = ("B01", "B02", "C01", "C02", "D01", "D02")
METRIC_KEYS = (
    "control.deadline_miss_rate",
    "control.valid_output_rate",
    "recovery.duration_ms",
    "telemetry.required_dropped",
)

REQUIRED_DOCS = (
    "README.md",
    "docs/PUBLIC_FILE_LIST.md",
    "docs/TUTORIAL.md",
    "docs/DEMO_SCRIPT.md",
    "docs/SUBMISSION_CHECKLIST.md",
    "docs/STATUS.md",
    "docs/environment.md",
    "docs/quickstart.md",
    "docs/openapi.json",
    "schemas/event.schema.json",
    "schemas/experiment.schema.json",
    "schemas/protocol.schema.json",
    "schemas/report.schema.json",
    "experiments/baseline.yaml",
    "experiments/fusion-crash.yaml",
    "experiments/fusion-delay.yaml",
    "host/pyproject.toml",
    "host/requirements.lock",
    "ui/package.json",
    "ui/package-lock.json",
    "target/Makefile",
    "target/common/ipc.hpp",
)

# Private environment strings are derived at run time from the current host
# and the ignored local configuration. No personal profile name or guest
# account is committed. The profile name is a reminder, not a credential.
PRIVATE_PATTERNS = (
    ("users-path", re.compile(r"C:[\\/]+Users[\\/]", re.I)),
    ("ssh-key-name", re.compile(r"\bid_(?:rsa|ecdsa|ed25519)\b")),
    ("known-hosts", re.compile(r"known_hosts", re.I)),
)
# Common account names would make the host-derived reminder noisy on CI or a
# shared build machine. They are not evidence of a personal-data leak.
_HOME_NAME_EXCLUDE = {
    "admin", "builder", "build", "ci", "code", "dev", "guest", "home",
    "root", "runner", "runneradmin", "test", "ubuntu", "user", "windows",
}
_ENV_LOCAL_LIMIT = 65_536
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
SECRET_PATTERNS = (
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("api-token", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("password-assignment", re.compile(
        r"(?i)\b(?:password|passwd)\b\s*[:=]\s*[\"'][^\"']{8,}[\"']")),
)
TEST_HINTS = ("tests/", "test/", "fixtures/", "test-support/", "test_")
# These files define or report the sanitisation policy, so they contain the
# pattern names by design. They contain no actual private value.
PRIVATE_SCAN_EXCLUDE = {"scripts/rl_release.py", "docs/PUBLIC_FILE_LIST.md"}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), cwd=ROOT, capture_output=True, text=True, timeout=120,
        encoding="utf-8", errors="replace",
    )


def public_files() -> list[str]:
    """Return the exact non-ignored tree Git would publish (read-only)."""
    result = _run("git", "ls-files", "--cached", "--others", "--exclude-standard")
    if result.returncode != 0:
        raise RuntimeError("git ls-files failed")
    return sorted({line.strip() for line in result.stdout.splitlines() if line.strip()})


def _is_test_file(rel: str) -> bool:
    return any(hint in rel for hint in TEST_HINTS)


def _configured_guest_account(root: Path) -> str:
    """Read ``QNX_SSH_USER`` from the ignored local config, never echoing it."""
    try:
        raw = (root / ".env.local").read_bytes()
    except OSError:
        return ""
    if len(raw) > _ENV_LOCAL_LIMIT:
        return ""
    for line in raw.decode("utf-8", errors="replace").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip() == "QNX_SSH_USER":
            value = value.strip()
            return value if re.fullmatch(r"[A-Za-z0-9_-]{3,32}", value) else ""
    return ""


def _private_patterns(
    root: Path = ROOT, *, profile: str | None = None
) -> tuple[tuple[str, re.Pattern[str]], ...]:
    """Return committed plus host-derived private-string patterns.

    The Windows profile name comes from the current host, and the guest
    account comes from the ignored ``.env.local``. Neither value is written to
    this public file or to the release-check output.
    """
    patterns = list(PRIVATE_PATTERNS)
    name = profile
    if name is None and os.name == "nt":
        name = Path.home().name
    if name and 3 <= len(name) <= 64 and name.casefold() not in _HOME_NAME_EXCLUDE:
        patterns.insert(
            0,
            (
                "windows-profile",
                re.compile(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", re.I),
            ),
        )
    account = _configured_guest_account(root)
    if account:
        patterns.append(("qnx-account", re.compile(rf"\b{re.escape(account)}\b", re.I)))
    return tuple(patterns)


def check_private_strings(
    files: list[str], root: Path = ROOT, *, profile: str | None = None
) -> list[str]:
    problems: list[str] = []
    patterns = _private_patterns(root, profile=profile)
    for rel in files:
        if rel in PRIVATE_SCAN_EXCLUDE:
            continue
        path = root / rel
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            problems.append(f"{rel}: unreadable")
            continue
        if rel != ".gitignore":
            for name, pattern in patterns:
                if pattern.search(text):
                    problems.append(f"{rel}: private pattern {name}")
        for match in IPV4.finditer(text):
            if match.group(0) != "127.0.0.1":
                problems.append(f"{rel}: non-loopback IPv4 {match.group(0)}")
                break
    return problems


def check_secrets(files: list[str]) -> list[str]:
    problems: list[str] = []
    for rel in files:
        if _is_test_file(rel):
            continue
        try:
            text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for name, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                problems.append(f"{rel}: secret pattern {name}")
    return problems


def _parse_summary() -> tuple[dict[str, dict[str, str]], str]:
    text = (MATRIX / "SUMMARY.md").read_text(encoding="utf-8")
    build = re.search(r"\| Build ID \| `([^`]+)` \|", text)
    if build is None:
        raise ValueError("SUMMARY.md has no build id")
    parts = re.split(r"^### (B0[12]|C0[12]|D0[12])\s*$", text, flags=re.M)
    cases: dict[str, dict[str, str]] = {}
    for index in range(1, len(parts), 2):
        case, block = parts[index], parts[index + 1]
        rows: dict[str, str] = {}
        for line in block.splitlines():
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) != 5 or cells[0] not in METRIC_KEYS:
                continue
            try:
                count = int(cells[1].split("/")[0].strip())
            except ValueError:
                continue
            rows[cells[0]] = "null" if count == 0 else f"{cells[2]} [{cells[3]}, {cells[4]}]"
        cases[case] = rows
    return cases, build.group(1)


def _readme_results() -> list[list[str]]:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    start = text.find("<!-- release-check:results:start -->")
    end = text.find("<!-- release-check:results:end -->")
    if start < 0 or end < 0 or end <= start:
        raise ValueError("README.md has no release-check results block")
    rows: list[list[str]] = []
    for line in text[start:end].splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 6 and cells[0] in CASE_ORDER:
            rows.append(cells)
    return rows


def check_readme_results() -> list[str]:
    cases, build = _parse_summary()
    problems: list[str] = []
    rows = _readme_results()
    if len(rows) != len(CASE_ORDER):
        return [f"README results rows {len(rows)} != {len(CASE_ORDER)}"]
    for cells in rows:
        case, mode = cells[0], cells[1]
        expected_metrics = cases.get(case, {})
        if not expected_metrics:
            problems.append(f"SUMMARY.md is missing case {case}")
            continue
        if not mode:
            problems.append(f"README {case} has no mode label")
        for offset, key in enumerate(METRIC_KEYS, start=2):
            expected = expected_metrics.get(key)
            actual = cells[offset]
            if expected is None:
                problems.append(f"SUMMARY.md is missing {case} {key}")
            elif actual != expected:
                problems.append(f"{case} {key}: README {actual!r} != SUMMARY {expected!r}")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    status = (ROOT / "docs/STATUS.md").read_text(encoding="utf-8")
    if build not in readme:
        problems.append("README.md does not cite the matrix build id")
    if build not in status:
        problems.append("docs/STATUS.md does not cite the matrix build id")
    if not re.search(r"not (?:a )?hardware real-time guarantee", readme, re.I):
        problems.append("README.md lacks the VM timing disclaimer")
    return problems


def check_manifest() -> list[str]:
    manifest = MATRIX / "MANIFEST.sha256"
    if not manifest.is_file():
        return [f"missing {manifest.relative_to(ROOT)}"]
    problems: list[str] = []
    entries = 0
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2 or len(parts[0]) != 64:
            problems.append(f"malformed manifest line: {line[:80]}")
            continue
        digest, rel = parts
        target = (MATRIX / rel).resolve()
        if MATRIX.resolve() not in target.parents:
            problems.append(f"manifest path escapes bundle: {rel}")
            continue
        if not target.is_file():
            problems.append(f"manifest entry missing: {rel}")
        elif _sha256(target) != digest:
            problems.append(f"hash mismatch: {rel}")
        entries += 1
    if entries == 0:
        problems.append("manifest has no entries")
    return problems


def check_requirements_lock() -> list[str]:
    lock = ROOT / "host/requirements.lock"
    if not lock.is_file():
        return ["missing host/requirements.lock"]
    problems: list[str] = []
    count = 0
    for line in lock.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        count += 1
        if not re.search(r"--hash=sha256:[0-9a-f]{64}\b", line):
            problems.append(f"unhashed requirement: {line.split(' ')[0]}")
    if count == 0:
        problems.append("host/requirements.lock has no requirements")
    return problems


def check_npm_lock() -> list[str]:
    lock = ROOT / "ui/package-lock.json"
    if not lock.is_file():
        return ["missing ui/package-lock.json"]
    try:
        data = json.loads(lock.read_text(encoding="utf-8"))
    except ValueError:
        return ["ui/package-lock.json is not valid JSON"]
    problems: list[str] = []
    if "lockfileVersion" not in data:
        problems.append("ui/package-lock.json has no lockfileVersion")
    if not data.get("packages"):
        problems.append("ui/package-lock.json has no packages")
    return problems


def check_license_claim(files: list[str]) -> list[str]:
    problems: list[str] = []
    license_file = ROOT / "LICENSE"
    if not license_file.is_file():
        problems.append("LICENSE is missing")
    else:
        text = license_file.read_text(encoding="utf-8")
        if "Apache License" not in text or "Version 2.0, January 2004" not in text:
            problems.append("LICENSE is not the Apache License, Version 2.0 text")
    if not (ROOT / "NOTICE").is_file():
        problems.append("NOTICE is missing")
    for name in ("LICENSE", "NOTICE"):
        if name not in files:
            problems.append(f"{name} is not in the public file list")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    if "Apache License, Version 2.0" not in readme:
        problems.append("README.md does not state the Apache License, Version 2.0")
    if re.search(r"licen[cs]e pending", readme, re.IGNORECASE):
        problems.append("README.md still says the licence is pending")
    return problems


def check_status_gates() -> list[str]:
    text = (ROOT / "docs/STATUS.md").read_text(encoding="utf-8")
    problems: list[str] = []
    for gate in ("G0", "G1", "G2", "G3"):
        if not re.search(rf"\*\*{gate}: PASS", text):
            problems.append(f"STATUS.md does not record {gate}: PASS")
    if not re.search(r"\bG4\b", text):
        problems.append("STATUS.md has no G4 state")
    if "## T11" not in text:
        problems.append("STATUS.md has no T11 section")
    if "BLOCKED_HUMAN_REQUIRED" not in text:
        problems.append("STATUS.md does not state the G4 human blocker")
    return problems


def check_public_file_list(files: list[str]) -> list[str]:
    problems: list[str] = []
    if not files:
        return ["public file list is empty"]
    page = ROOT / "docs/PUBLIC_FILE_LIST.md"
    if not page.is_file():
        return ["missing docs/PUBLIC_FILE_LIST.md"]
    listed = page.read_text(encoding="utf-8")
    for rel in files:
        if rel not in listed:
            problems.append(f"public list does not mention {rel}")
    for local in ("docs/RESILIENCELAB_AGENT_PLAN_WINDOWS.md",
                  "docs/RESILIENCELAB_ENV_SETUP_PROMPT.md", ".env.local"):
        if local in files:
            problems.append(f"local-only path is public: {local}")
        if local not in listed:
            problems.append(f"public list does not name local-only {local}")
    return problems


def check_ignored_local_docs(files: list[str]) -> list[str]:
    problems: list[str] = []
    for rel in ("docs/RESILIENCELAB_AGENT_PLAN_WINDOWS.md",
                "docs/RESILIENCELAB_ENV_SETUP_PROMPT.md"):
        if not (ROOT / rel).is_file():
            problems.append(f"local document missing (expected ignored): {rel}")
        if rel in files:
            problems.append(f"ignored local document is public: {rel}")
        result = _run("git", "check-ignore", "--quiet", "--", rel)
        if result.returncode != 0:
            problems.append(f"path is not gitignored: {rel}")
    return problems


def human_required() -> list[str]:
    page = ROOT / "docs/SUBMISSION_CHECKLIST.md"
    if not page.is_file():
        return ["docs/SUBMISSION_CHECKLIST.md is missing"]
    items: list[str] = []
    for line in page.read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and cells[1] == "HUMAN_REQUIRED":
            items.append(cells[0].strip("* `"))
    return items


def release_check(evidence_root: Path | None = None, session: str | None = None) -> int:
    """Run every automated check and print PASS/FAIL plus human-only items."""
    checks: list[tuple[str, bool, str]] = []

    def add(name: str, problems: list[str], ok_detail: str) -> None:
        if problems:
            checks.append((name, False, "; ".join(problems[:6]) + (" …" if len(problems) > 6 else "")))
        else:
            checks.append((name, True, ok_detail))

    try:
        files = public_files()
    except Exception as exc:  # noqa: BLE001 - report the exact tool failure
        files = []
        checks.append(("public-file-list", False, f"git read failed: {exc}"))

    if files:
        add("public-file-list", check_public_file_list(files), f"{len(files)} files")
        add("private-strings", check_private_strings(files), "no private environment strings")
        add("secrets", check_secrets(files), "no credential patterns")

    add("required-docs", [f"missing {rel}" for rel in REQUIRED_DOCS
                          if not (ROOT / rel).is_file()], f"{len(REQUIRED_DOCS)} required files")
    try:
        add("readme-results", check_readme_results(), f"matches {MATRIX_ID}/SUMMARY.md")
    except Exception as exc:  # noqa: BLE001
        add("readme-results", [str(exc)], "")
    add("matrix-manifest", check_manifest(), f"hashes verified in {MATRIX_ID}")
    add("requirements-lock", check_requirements_lock(), "all requirements hash-pinned")
    add("npm-lock", check_npm_lock(), "ui/package-lock.json present")
    add("license-claim", check_license_claim(files), "Apache-2.0 LICENSE and NOTICE present and stated in README")
    add("status-gates", check_status_gates(), "G0-G3 PASS and G4 blocker recorded")
    add("ignored-local-docs", check_ignored_local_docs(files), "local plan/prompt stay ignored")

    failures = 0
    for name, ok, detail in checks:
        print(f"release-check: {'PASS' if ok else 'FAIL'} {name}" + (f" — {detail}" if detail else ""))
        failures += 0 if ok else 1
    humans = human_required()
    for item in humans:
        print(f"release-check: HUMAN_REQUIRED {item}")
    print(f"release-check: {len(checks) - failures}/{len(checks)} automated checks passed; "
          f"{len(humans)} human-required item(s) not counted")

    if evidence_root is not None and session is not None:
        record = {
            "schema": "resiliencelab.release-check/1",
            "session": session,
            "matrix_id": MATRIX_ID,
            "checks": [{"name": n, "result": "PASS" if ok else "FAIL", "detail": d}
                       for n, ok, d in checks],
            "human_required": humans,
            "automated_failures": failures,
            "result": "PASS" if failures == 0 else "FAIL",
        }
        target = evidence_root / "artifacts" / "env" / session / "release-check.json"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"release-check: evidence not written: {exc}", file=sys.stderr)

    return 0 if failures == 0 else 2
