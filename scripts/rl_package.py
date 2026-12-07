"""REL-03: build a reproducible public release package and verify it offline.

The package has two parts.  ``source/`` is a deterministic ``git archive`` of a
ref, restricted to the public file list.  ``evidence/`` is a strict-allowlist
copy of the final matrix evidence: summary, matrix record, original manifest,
each live run's raw event log plus its verification result, the build manifest,
the provenance chain and the key live receipts.  Nothing outside the allowlist
is copied.

Raw event logs are hash-bound by the matrix manifest.  They are shipped
unaltered only when the privacy scan finds no private data.  A receipt that
contains a local-only field is copied through a documented field replacement;
the original and shipped SHA-256 values are both recorded in
``evidence/SANITIZATION.json``.  The originals under ``artifacts/`` are never
modified.

``package --verify <dir>`` re-hashes every shipped file against
``SHA256SUMS`` and ``evidence/MANIFEST.release.sha256``, checks the shipped
matrix files against the original ``MANIFEST.sha256`` and runs the host
verifier (``host/resiliencelab/evidence.py`` ``verify_run``) on every shipped
raw event log, comparing the computed verdict with the shipped verification
record.  No guest, network or SDK is used.

This module is additive: it does not create git tags.  ``--tag-name`` is only a
directory label and a field in the build record.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tarfile
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent.parent
HOST = ROOT / "host"
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

from resiliencelab.contracts import (  # noqa: E402
    ContractError,
    Experiment,
    load_experiment_yaml,
)
from resiliencelab.evidence import RunEvidence, verify_run  # noqa: E402

PUBLIC_LIST = Path("docs/PUBLIC_FILE_LIST.md")
CHANGELOG = Path("CHANGELOG.md")
ACCEPTANCE = Path("docs/FINAL_ACCEPTANCE_REPORT.md")
MATRIX_ROOT = Path("artifacts/matrix")
BUILD_ROOT = Path("artifacts/build")
BASELINE = Path("artifacts/baseline/p0-g3")
QEMU_C02 = Path("artifacts/qemu/qemu-c02.json")
RELEASE_ROOT = Path("artifacts/release")

DEFAULT_MATRIX = "20261206T153820Z-20b12e7f"
MATRIX_ID_RE = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}")
RUN_ID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
SHA256_LINE = re.compile(r"([0-9a-f]{64})  (.+)")

SOURCE_PREFIX = "resilience-lab-"
EVIDENCE_MANIFEST = "MANIFEST.release.sha256"
MATRIX_MANIFEST = "MANIFEST.sha256"
SCAN_FILE = "SANITIZATION.json"

SCENARIO_EXPERIMENTS = {
    "baseline": "experiments/baseline.yaml",
    "fusion-crash": "experiments/fusion-crash.yaml",
    "fusion-delay": "experiments/fusion-delay.yaml",
    "fusion-restart-exhaust": "experiments/fusion-restart-exhaust.yaml",
}
# Rows that do not record a scenario or mode: E02 runs the protected baseline.
ROW_DEFAULTS = {"E02": ("baseline", "protected")}
RECEIPTS = (
    "fix003-watchdog-hostloss.json",
    "fix004-dashboard-inspection.json",
    "fix008-gateway-kill.json",
    "p1-07-overhead.json",
    "p1-03-trace-guest-check.json",
    "20261206T172625Z-e86f15ec/p1-03-trace-live.json",
    "20261206T172625Z-e86f15ec/p2-02-resmgr-live.json",
    "20261206T181053Z-8238f0b9/p1-04-ham-live.json",
    "LLM_DIAGNOSTICS_RECEIPT.md",
    "llm-diagnostics/citation-check.json",
)
# Receipt names that sanitize_document rewrites; every other receipt ships as is.
SANITIZE_RULE_NAMES = frozenset({"p1-03-trace-guest-check.json", "qemu-c02.json"})

ENV_LOCAL_LIMIT = 65_536
HOME_NAME_EXCLUDE = {
    "admin", "builder", "build", "ci", "code", "dev", "guest", "home",
    "root", "runner", "runneradmin", "test", "ubuntu", "user", "windows",
}
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

PASS = 0
FAIL = 2
BLOCKED = 3


class PackageError(RuntimeError):
    """A release package input or output failed its integrity checks."""


class PackageBlocked(PackageError):
    """The package cannot be built or verified in this environment."""


@dataclass(frozen=True)
class ScanResult:
    """Counts only.  No matched value is ever retained or printed."""

    private: dict[str, int] = field(default_factory=dict)
    informational: dict[str, int] = field(default_factory=dict)
    distinct: dict[str, int] = field(default_factory=dict)

    @property
    def clean(self) -> bool:
        return not self.private


@dataclass(frozen=True)
class SourcePlan:
    ref: str
    commit: str
    listed: tuple[str, ...]
    shippable: tuple[str, ...]
    listed_not_in_ref: tuple[str, ...]
    tracked_not_listed: tuple[str, ...]


@dataclass(frozen=True)
class MatrixBundle:
    root: Path
    matrix_id: str
    data: dict[str, Any]
    summary: str
    build_id: str
    source_revision: str
    manifest_sha256: str
    build_manifest: Path


@dataclass(frozen=True)
class PrivateIdentity:
    profile: str = ""
    hostname: str = ""
    guest_account: str = ""
    guest_host: str = ""
    local_paths: tuple[str, ...] = ()


@dataclass
class ShippedFile:
    path: str
    role: str
    source: str
    sha256: str
    size: int
    original_sha256: str
    derived: bool
    sanitized: bool
    scan_source: ScanResult
    scan: ScanResult


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode("utf-8")


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PackageBlocked(f"git is unavailable: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()
        raise PackageError(
            "git command failed: " + (detail[0][:200] if detail else "no detail")
        )
    return result


def _validate_ref(ref: str) -> str:
    value = ref.strip()
    if not value or len(value) > 200 or value.startswith("-"):
        raise PackageError("invalid --ref")
    if any(character.isspace() or ord(character) < 32 for character in value):
        raise PackageError("invalid --ref")
    return value


def resolve_ref(root: Path, ref: str) -> str:
    value = _validate_ref(ref)
    result = _git(root, "rev-parse", "--verify", f"{value}^{{commit}}")
    commit = result.stdout.strip().splitlines()
    if not commit or not COMMIT_RE.fullmatch(commit[0]):
        raise PackageError(f"--ref does not resolve to a commit: {value}")
    return commit[0]


def _validate_relative(path: str) -> str:
    value = path.strip()
    if not value or "\\" in value or "\x00" in value:
        raise PackageError("public file list contains an invalid path")
    parts = value.split("/")
    if value.startswith("/") or any(part in {"", ".", ".."} for part in parts):
        raise PackageError("public file list contains an unsafe path")
    return value


def parse_public_list(text: str) -> list[str]:
    """Return the sorted paths from the complete-list fenced block."""
    marker = "## Complete public file list"
    if marker not in text:
        raise PackageError("public file list has no complete-list section")
    tail = text[text.index(marker):]
    match = re.search(r"```text\r?\n(.*?)\r?\n```", tail, re.S)
    if match is None:
        raise PackageError("public file list has no text block")
    paths = {
        _validate_relative(line)
        for line in match.group(1).splitlines()
        if line.strip()
    }
    if not paths:
        raise PackageError("public file list is empty")
    return sorted(paths)


def public_list_paths(root: Path) -> list[str]:
    page = root / PUBLIC_LIST
    try:
        text = page.read_text(encoding="utf-8")
    except OSError as exc:
        raise PackageError(f"cannot read {PUBLIC_LIST.as_posix()}: {exc}") from exc
    return parse_public_list(text)


def tree_paths(root: Path, commit: str) -> list[str]:
    result = _git(root, "ls-tree", "-r", "--name-only", "--full-tree", commit)
    return sorted({line for line in result.stdout.splitlines() if line})


def plan_source(root: Path, ref: str = "HEAD") -> SourcePlan:
    commit = resolve_ref(root, ref)
    listed = set(public_list_paths(root))
    tracked = set(tree_paths(root, commit))
    shippable = sorted(listed & tracked)
    if not shippable:
        raise PackageError("no public files exist at the requested ref")
    return SourcePlan(
        ref=ref,
        commit=commit,
        listed=tuple(sorted(listed)),
        shippable=tuple(shippable),
        listed_not_in_ref=tuple(sorted(listed - tracked)),
        tracked_not_listed=tuple(sorted(tracked - listed)),
    )


def build_source_archive(
    root: Path, plan: SourcePlan, destination: Path
) -> dict[str, Any]:
    """Write a deterministic git archive containing only the public allowlist."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    prefix = f"{SOURCE_PREFIX}{plan.commit[:12]}/"
    command = [
        "git", "-c", "tar.umask=0022", "archive",
        "--format=tar.gz", f"--prefix={prefix}",
        "-o", str(destination), plan.commit, "--", *plan.shippable,
    ]
    try:
        result = subprocess.run(
            command, cwd=root, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PackageBlocked(f"git archive is unavailable: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr.strip().splitlines() or ["no detail"])[0]
        raise PackageError("git archive failed: " + detail[:200])
    if not destination.is_file() or destination.stat().st_size == 0:
        raise PackageError("git archive produced no output")
    _check_source_archive(destination, prefix, set(plan.shippable))
    return {
        "path": destination.name,
        "bytes": destination.stat().st_size,
        "sha256": sha256_file(destination),
        "files": len(plan.shippable),
        "prefix": prefix,
    }


def _check_source_archive(path: Path, prefix: str, allowed: set[str]) -> None:
    """Reject an archive that contains anything outside the allowlist."""
    seen: set[str] = set()
    try:
        with tarfile.open(path, "r:gz") as archive:
            for member in archive.getmembers():
                if member.name.rstrip("/") == prefix.rstrip("/"):
                    continue
                if not member.name.startswith(prefix):
                    raise PackageError("source archive member escapes the prefix")
                relative = member.name[len(prefix):]
                if not (member.isfile() or member.isdir()):
                    raise PackageError(
                        f"source archive has an unsupported member: {relative}"
                    )
                if member.isdir():
                    prefix_path = relative.rstrip("/") + "/"
                    if not any(item.startswith(prefix_path) for item in allowed):
                        raise PackageError(
                            f"source archive contains a non-public directory: {relative}"
                        )
                    if member.mode & 0o777 != 0o755:
                        raise PackageError("source archive directory mode is not 0755")
                    continue
                if relative not in allowed:
                    raise PackageError(
                        f"source archive contains a non-public file: {relative}"
                    )
                if member.mode & 0o777 not in (0o644, 0o755):
                    raise PackageError("source archive file mode is not 0644/0755")
                seen.add(relative)
    except (tarfile.TarError, OSError) as exc:
        raise PackageError(f"source archive is unreadable: {exc}") from exc
    missing = allowed - seen
    if missing:
        raise PackageError(
            "source archive is missing " + ", ".join(sorted(missing)[:3])
        )


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PackageError(f"cannot read JSON {path.name}: {exc}") from exc
    if not isinstance(value, dict):
        raise PackageError(f"{path.name} is not a JSON object")
    return value


def _summary_value(summary: str, label: str) -> str:
    match = re.search(rf"^\| {re.escape(label)} \| `([^`]+)` \|", summary, re.M)
    if match is None:
        raise PackageError(f"SUMMARY.md has no {label} value")
    return match.group(1)


def manifest_entries(path: Path) -> dict[str, str]:
    """Parse a ``sha256  relative/path`` manifest without accepting escapes."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PackageError(f"cannot read {path.name}: {exc}") from exc
    entries: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        match = SHA256_LINE.fullmatch(line)
        if match is None:
            raise PackageError(f"{path.name} has a malformed line")
        digest, relative = match.groups()
        if relative in entries:
            raise PackageError(f"{path.name} repeats {relative}")
        _validate_relative(relative)
        entries[relative] = digest
    if not entries:
        raise PackageError(f"{path.name} has no entries")
    return entries


def load_matrix(root: Path, matrix_id: str) -> MatrixBundle:
    if not MATRIX_ID_RE.fullmatch(matrix_id):
        raise PackageError("invalid --matrix id")
    bundle = root / MATRIX_ROOT / matrix_id
    if not bundle.is_dir():
        raise PackageError(f"matrix bundle does not exist: {MATRIX_ROOT.as_posix()}/{matrix_id}")
    summary_path = bundle / "SUMMARY.md"
    matrix_path = bundle / "matrix.json"
    manifest_path = bundle / MATRIX_MANIFEST
    for required in (summary_path, matrix_path, manifest_path):
        if not required.is_file():
            raise PackageError(f"matrix bundle is missing {required.name}")
    summary = summary_path.read_text(encoding="utf-8")
    data = _read_json(matrix_path)
    if data.get("matrix_id") != matrix_id:
        raise PackageError("matrix.json id differs from --matrix")
    environment = data.get("environment")
    if not isinstance(environment, dict):
        raise PackageError("matrix.json has no environment record")
    build_id = str(environment.get("build_id", ""))
    source_revision = str(environment.get("source_revision", ""))
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}", build_id):
        raise PackageError("matrix.json build id is invalid")
    if not re.fullmatch(r"[0-9a-f]{40}", source_revision):
        raise PackageError("matrix.json source revision is invalid")
    if _summary_value(summary, "Build ID") != build_id:
        raise PackageError("SUMMARY.md build id differs from matrix.json")
    if _summary_value(summary, "Source revision") != source_revision:
        raise PackageError("SUMMARY.md source revision differs from matrix.json")
    build_manifest = root / BUILD_ROOT / build_id / "manifest.json"
    if not build_manifest.is_file():
        raise PackageError("build manifest is missing")
    manifest_data = _read_json(build_manifest)
    if manifest_data.get("build_id") != build_id:
        raise PackageError("build manifest id differs from matrix.json")
    if manifest_data.get("source_revision") != source_revision:
        raise PackageError("build manifest source revision differs from matrix.json")
    manifest_sha = sha256_file(manifest_path)
    provenance_path = root / BASELINE / "provenance-chain.json"
    if not provenance_path.is_file():
        raise PackageError("provenance-chain.json is missing")
    provenance = _read_json(provenance_path)
    expected = {
        "matrix_id": matrix_id,
        "build_id": build_id,
        "git_sha": source_revision,
        "matrix_manifest_sha256": manifest_sha,
    }
    for key, value in expected.items():
        if provenance.get(key) != value:
            raise PackageError(f"provenance-chain.json {key} differs from the matrix")
    if provenance.get("result") != "PASS":
        raise PackageError("provenance-chain.json does not record PASS")
    _check_live_rows(bundle, data, manifest_entries(manifest_path))
    return MatrixBundle(
        root=bundle,
        matrix_id=matrix_id,
        data=data,
        summary=summary,
        build_id=build_id,
        source_revision=source_revision,
        manifest_sha256=manifest_sha,
        build_manifest=build_manifest,
    )


def _live_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = data.get("rows")
    if not isinstance(rows, list):
        raise PackageError("matrix.json has no rows")
    return [row for row in rows if isinstance(row, dict) and row.get("run_id")]


def _check_live_rows(
    bundle: Path, data: dict[str, Any], manifest: dict[str, str]
) -> None:
    seen: set[str] = set()
    for row in _live_rows(data):
        run_id = str(row["run_id"])
        if not RUN_ID_RE.fullmatch(run_id):
            raise PackageError("matrix.json has an invalid run id")
        if run_id in seen:
            raise PackageError("matrix.json repeats a run id")
        seen.add(run_id)
        events = row.get("events")
        verification = row.get("verification")
        if not isinstance(events, dict) or not isinstance(verification, dict):
            raise PackageError(f"{row.get('case')}: live row has no events/verification")
        relative = events.get("bundle_path")
        if not isinstance(relative, str):
            raise PackageError(f"{row.get('case')}: no bundle path")
        _validate_relative(relative)
        if not relative.startswith("runs/") or not relative.endswith("/events.ndjson"):
            raise PackageError(f"{row.get('case')}: unexpected event path")
        path = bundle / relative
        if not path.is_file():
            raise PackageError(f"{row.get('case')}: raw event log is missing")
        digest = sha256_file(path)
        if events.get("sha256") != digest:
            raise PackageError(f"{row.get('case')}: raw event hash differs from matrix.json")
        if verification.get("events_sha256") != digest:
            raise PackageError(f"{row.get('case')}: verification hash differs")
        if manifest.get(relative) != digest:
            raise PackageError(f"{row.get('case')}: raw event hash differs from MANIFEST.sha256")
        if verification.get("verdict") not in {"PASS", "FAIL", "INVALID"}:
            raise PackageError(f"{row.get('case')}: verification verdict is invalid")


def _load_identity(root: Path) -> PrivateIdentity:
    profile = Path.home().name if os.name == "nt" else ""
    if len(profile) < 3 or profile.casefold() in HOME_NAME_EXCLUDE:
        profile = ""
    values: dict[str, str] = {}
    try:
        raw = (root / ".env.local").read_bytes()
    except OSError:
        raw = b""
    if 0 < len(raw) <= ENV_LOCAL_LIMIT:
        for line in raw.decode("utf-8", errors="replace").splitlines():
            key, separator, value = line.partition("=")
            if separator:
                values[key.strip()] = value.strip()
    guest_account = values.get("QNX_SSH_USER", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{3,32}", guest_account):
        guest_account = ""
    guest_host = values.get("QNX_SSH_HOST", "")
    if len(guest_host) < 3 or guest_host.casefold() in LOOPBACK_HOSTS:
        guest_host = ""
    local_paths = tuple(
        value
        for value in (
            values.get("QNX_SDP_PATH", ""),
            values.get("QNX_ENV_SCRIPT", ""),
            values.get("QNX_VM_DIR", ""),
        )
        if len(value) >= 3
    )
    return PrivateIdentity(
        profile=profile,
        hostname=socket.gethostname() if os.name == "nt" else "",
        guest_account=guest_account,
        guest_host=guest_host,
        local_paths=local_paths,
    )


def _patterns(
    identity: PrivateIdentity,
) -> tuple[list[tuple[str, re.Pattern[str]]], list[tuple[str, re.Pattern[str]]]]:
    private: list[tuple[str, re.Pattern[str]]] = [
        ("windows-user-path", re.compile("C:" + r"[\\/]+" + "Users" + r"[\\/]", re.I)),
        ("windows-absolute-path", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"']+")),
        ("non-loopback-ipv4", re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")),
        ("ssh-fingerprint", re.compile(r"\b(?:SHA256|MD5):[A-Za-z0-9+/=:]{16,}")),
        ("ssh-key-material", re.compile(r"\bssh-(?:rsa|ed25519|dss)\s+AAAA[A-Za-z0-9+/=]{20,}")),
        ("private-key-block", re.compile(r"-----BEGIN [A-Z ]*" + "PRIVATE KEY-----")),
        ("token", re.compile(
            r"(?i)\b(?:api[_-]?token|access[_-]?token|bearer\s+[A-Za-z0-9._-]{8,}"
            r"|authorization\s*:)"
        )),
        ("password-assignment", re.compile(
            r"(?i)\b(?:pass" + r"word|passwd)\b\s*[:=]\s*[\"'][^\"']{8,}[\"']"
        )),
        ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
        ("guest-home-path", re.compile(r"/data/home/[^/\s\"']+/")),
        ("target-alias-field", re.compile(r'"alias"\s*:\s*"(?!<)[^"]+"')),
    ]
    informational: list[tuple[str, re.Pattern[str]]] = [
        ("boot-id", re.compile(r'"target_boot_id"\s*:\s*"([0-9a-f-]{16,36})"')),
        ("loopback-ipv4", re.compile(r"\b127\.0\.0\.1\b")),
        (
            "guest-uname-hostname",
            re.compile(r"\bQNX\s+([A-Za-z0-9][A-Za-z0-9_-]{2,31})\s+\d"),
        ),
    ]
    if identity.profile:
        private.append((
            "windows-profile",
            re.compile(
                rf"(?<![A-Za-z0-9]){re.escape(identity.profile)}(?![A-Za-z0-9])",
                re.I,
            ),
        ))
    if identity.hostname:
        private.append(("hostname", re.compile(
            rf"(?<![A-Za-z0-9]){re.escape(identity.hostname)}(?![A-Za-z0-9])", re.I
        )))
    if identity.guest_account:
        private.append(("guest-account", re.compile(
            rf"\b{re.escape(identity.guest_account)}\b", re.I
        )))
    if identity.guest_host:
        private.append(("guest-host-alias", re.compile(
            rf"(?<![A-Za-z0-9]){re.escape(identity.guest_host)}(?![A-Za-z0-9])", re.I
        )))
    for index, value in enumerate(identity.local_paths):
        private.append((f"local-private-path-{index + 1}", re.compile(re.escape(value), re.I)))
    return private, informational


def scan_bytes(data: bytes, identity: PrivateIdentity) -> ScanResult:
    """Count private and informational matches; no value leaves this function."""
    text = data.decode("utf-8", errors="replace")
    private_patterns, informational_patterns = _patterns(identity)
    private: dict[str, int] = {}
    informational: dict[str, int] = {}
    distinct: dict[str, int] = {}
    for category, pattern in private_patterns:
        if category == "non-loopback-ipv4":
            count = sum(
                1 for match in pattern.finditer(text)
                if match.group(0) != "127.0.0.1"
            )
        else:
            count = len(pattern.findall(text))
        if count:
            private[category] = count
    for category, pattern in informational_patterns:
        matches = pattern.findall(text)
        if not matches:
            continue
        informational[category] = len(matches)
        if pattern.groups:
            values = {match if isinstance(match, str) else match[0] for match in matches}
            distinct[category] = len(values)
    return ScanResult(private=private, informational=informational, distinct=distinct)


def _set_field(document: dict[str, Any], path: tuple[str, ...], value: str) -> str | None:
    node: Any = document
    for key in path[:-1]:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    if not isinstance(node, dict) or not isinstance(node.get(path[-1]), str):
        return None
    original = node[path[-1]]
    if original == value:
        return None
    node[path[-1]] = value
    return original


def sanitize_document(
    name: str, data: bytes
) -> tuple[bytes, list[dict[str, str]]]:
    """Apply the documented field replacements for one receipt name."""
    if name not in SANITIZE_RULE_NAMES:
        return data, []
    document = _read_bytes_json(name, data)
    rules: list[dict[str, str]] = []
    if name == "p1-03-trace-guest-check.json":
        if _set_field(document, ("target", "alias"), "<target-alias>") is not None:
            rules.append({
                "pointer": "/target/alias",
                "replacement": "<target-alias>",
                "reason": "local SSH alias resolved from the ignored .env.local",
            })
    elif name == "qemu-c02.json":
        release = document.get("release")
        if isinstance(release, str) and release.startswith("/data/home/"):
            _set_field(document, ("release",), "<target-release>")
            rules.append({
                "pointer": "/release",
                "replacement": "<target-release>",
                "reason": "guest release path contains a guest home directory",
            })
    if not rules:
        return data, []
    return _json_bytes(document), rules


def _read_bytes_json(name: str, data: bytes) -> dict[str, Any]:
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise PackageError(f"{name} is not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise PackageError(f"{name} is not a JSON object")
    return value


def _evidence_plan(
    root: Path, bundle: MatrixBundle
) -> list[tuple[str, Path, str, bool]]:
    """Return (relative, source, role, sanitize) in deterministic order."""
    items: list[tuple[str, Path, str, bool]] = [
        ("SUMMARY.md", bundle.root / "SUMMARY.md", "matrix-summary", False),
        ("matrix.json", bundle.root / "matrix.json", "matrix-record", False),
        (MATRIX_MANIFEST, bundle.root / MATRIX_MANIFEST, "matrix-manifest", False),
        ("build/manifest.json", bundle.build_manifest, "build-manifest", False),
        (
            "provenance-chain.json",
            root / BASELINE / "provenance-chain.json",
            "provenance-chain",
            False,
        ),
    ]
    for name in RECEIPTS:
        source = root / BASELINE / name
        if source.is_file():
            items.append((f"receipts/{Path(name).name}", source, "receipt", True))
    if (root / QEMU_C02).is_file():
        items.append(("receipts/qemu-c02.json", root / QEMU_C02, "qemu-receipt", True))
    for row in _live_rows(bundle.data):
        events = row["events"]
        relative = str(events["bundle_path"])
        items.append((f"runs/{row['run_id']}/events.ndjson", bundle.root / relative, "raw-events", False))
    return items


def _verification_record(
    root: Path, bundle: MatrixBundle, row: dict[str, Any]
) -> dict[str, Any]:
    case = str(row["case"])
    run_id = str(row["run_id"])
    round_number = row.get("round")
    scenario, mode = ROW_DEFAULTS.get(case, (None, None))
    scenario = row.get("scenario") or scenario
    mode = row.get("mode") or mode
    if scenario not in SCENARIO_EXPERIMENTS or mode not in {"protected", "unprotected"}:
        raise PackageError(f"{case}: unknown scenario or mode")
    if round_number is None:
        record_path = bundle.root / "runs" / f"{case}.json"
        source_record = f"runs/{case}.json"
    else:
        record_path = bundle.root / "runs" / f"{case}-r{round_number}.json"
        source_record = f"runs/{case}-r{round_number}.json"
    source: dict[str, Any] = {}
    if record_path.is_file():
        source = {"path": source_record, "sha256": sha256_file(record_path)}
    verification = row["verification"]
    return {
        "schema": "resiliencelab.run-verification/1",
        "matrix_id": bundle.matrix_id,
        "case": case,
        "round": round_number,
        "run_id": run_id,
        "experiment": SCENARIO_EXPERIMENTS[scenario],
        "mode": mode,
        "verdict": verification.get("verdict"),
        "events_sha256_recorded": row["events"].get("sha256"),
        "events_sha256_shipped": sha256_file(bundle.root / str(row["events"]["bundle_path"])),
        "raw_log_modified": False,
        "source_record": source,
        "verification": verification,
    }


def _build_evidence(
    root: Path, bundle: MatrixBundle, destination: Path
) -> tuple[list[ShippedFile], list[dict[str, Any]]]:
    identity = _load_identity(root)
    shipped: list[ShippedFile] = []
    substitutions: list[dict[str, Any]] = []
    for relative, source, role, try_sanitize in _evidence_plan(root, bundle):
        try:
            source_bytes = source.read_bytes()
        except OSError as exc:
            raise PackageError(f"cannot read evidence source {source.name}: {exc}") from exc
        original_sha = sha256_bytes(source_bytes)
        before = scan_bytes(source_bytes, identity)
        shipped_bytes = source_bytes
        rules: list[dict[str, str]] = []
        if try_sanitize:
            shipped_bytes, rules = sanitize_document(source.name, source_bytes)
        after = scan_bytes(shipped_bytes, identity)
        if not after.clean:
            categories = ", ".join(sorted(after.private))
            raise PackageError(f"{relative}: private data remains ({categories})")
        target = destination / relative
        _write_bytes(target, shipped_bytes)
        shipped.append(ShippedFile(
            path=relative,
            role=role,
            source=source.relative_to(root).as_posix() if source.is_relative_to(root) else source.name,
            sha256=sha256_bytes(shipped_bytes),
            size=len(shipped_bytes),
            original_sha256=original_sha,
            derived=False,
            sanitized=bool(rules),
            scan_source=before,
            scan=after,
        ))
        for rule in rules:
            substitutions.append({
                "path": relative,
                "rule": "json-field",
                "field": rule["pointer"],
                "replacement": rule["replacement"],
                "reason": rule["reason"],
                "sha256_original": original_sha,
                "sha256_sanitized": sha256_bytes(shipped_bytes),
            })
    for row in _live_rows(bundle.data):
        run_id = str(row["run_id"])
        record = _verification_record(root, bundle, row)
        data = _json_bytes(record)
        checked = scan_bytes(data, identity)
        if not checked.clean:
            raise PackageError(
                f"runs/{run_id}/verification.json: private data remains "
                f"({', '.join(sorted(checked.private))})"
            )
        relative = f"runs/{run_id}/verification.json"
        _write_bytes(destination / relative, data)
        shipped.append(ShippedFile(
            path=relative,
            role="verification",
            source=f"matrix.json rows[{row['case']}]",
            sha256=sha256_bytes(data),
            size=len(data),
            original_sha256=sha256_bytes(data),
            derived=True,
            sanitized=False,
            scan_source=checked,
            scan=checked,
        ))
    shipped.sort(key=lambda item: item.path)
    return shipped, substitutions


def _scan_document(bundle: MatrixBundle, shipped: Iterable[ShippedFile], substitutions: list[dict[str, Any]]) -> dict[str, Any]:
    files = []
    aggregate: dict[str, int] = {}
    remaining: dict[str, int] = {}
    informational: dict[str, int] = {}
    for item in shipped:
        files.append({
            "path": item.path,
            "role": item.role,
            "action": "sanitized" if item.sanitized else ("derived" if item.derived else "unchanged"),
            "derived": item.derived,
            "sha256": item.sha256,
            "sha256_original": item.original_sha256,
            "bytes": item.size,
            "source": item.source,
            "findings": dict(sorted(item.scan_source.private.items())),
            "findings_remaining": dict(sorted(item.scan.private.items())),
            "informational": dict(sorted(item.scan_source.informational.items())),
            "distinct": dict(sorted(item.scan_source.distinct.items())),
        })
        for category, count in item.scan_source.private.items():
            aggregate[category] = aggregate.get(category, 0) + count
        for category, count in item.scan.private.items():
            remaining[category] = remaining.get(category, 0) + count
        for category, count in item.scan_source.informational.items():
            informational[category] = informational.get(category, 0) + count
    return {
        "schema": "resiliencelab.package-sanitization/1",
        "matrix_id": bundle.matrix_id,
        "policy": (
            "Allowlist evidence only. Raw event logs are hash-bound by "
            "MANIFEST.sha256 and are shipped unaltered only when no private "
            "data is found. Receipt fields that name local-only configuration "
            "are replaced by rule; both hashes are recorded."
        ),
        "raw_event_logs_modified": False,
        "private_findings_found": aggregate,
        "private_findings_remaining": remaining,
        "informational_findings": informational,
        "substitutions": substitutions,
        "files": files,
    }


def _manifest_text(files: Iterable[tuple[str, str]]) -> str:
    return "".join(f"{digest}  {relative}\n" for digest, relative in sorted(files, key=lambda item: item[1]))


def _check_manifest(
    base: Path, manifest: Path, problems: list[str], label: str
) -> int:
    """Re-hash every manifest entry; append safe problems, return the count."""
    try:
        entries = manifest_entries(manifest)
    except PackageError as exc:
        problems.append(f"{label}: {exc}")
        return 0
    base_resolved = base.resolve()
    checked = 0
    for relative, digest in sorted(entries.items()):
        target = (base / relative).resolve()
        if target != base_resolved and base_resolved not in target.parents:
            problems.append(f"{label}: path escapes the bundle: {relative}")
            continue
        if not target.is_file():
            problems.append(f"{label}: missing file: {relative}")
            continue
        actual = sha256_file(target)
        if actual != digest:
            problems.append(f"{label}: hash mismatch: {relative}")
            continue
        checked += 1
    return checked


def _manifest_lookup(path: Path) -> dict[str, str]:
    try:
        return manifest_entries(path)
    except PackageError:
        return {}


def _load_experiment(
    root: Path, release_root: Path | None, relative: str
) -> Experiment:
    local = root / relative
    if local.is_file():
        try:
            return load_experiment_yaml(local.read_bytes())
        except ContractError as exc:
            raise PackageError(f"cannot load {relative}: {exc}") from exc
    if release_root is not None:
        for archive in sorted((release_root / "source").glob("*.tar.gz")):
            try:
                with tarfile.open(archive, "r:gz") as source:
                    for member in source.getmembers():
                        if member.isfile() and member.name.endswith("/" + relative):
                            handle = source.extractfile(member)
                            if handle is not None:
                                return load_experiment_yaml(handle.read())
            except (OSError, tarfile.TarError, ContractError):
                continue
    raise PackageError(f"experiment is not available: {relative}")


def _manifest_coverage(
    base: Path, manifest: Path, problems: list[str], label: str, exclude: str
) -> None:
    try:
        entries = set(manifest_entries(manifest))
    except PackageError:
        return
    actual = {
        path.relative_to(base).as_posix()
        for path in base.rglob("*")
        if path.is_file() and path.name != exclude
    }
    missing = sorted(actual - entries)
    extra = sorted(entries - actual)
    if missing:
        problems.append(f"{label}: unlisted file(s): " + ", ".join(missing[:4]))
    if extra:
        problems.append(f"{label}: listed file(s) missing: " + ", ".join(extra[:4]))


def check_release(target: Path, root: Path = ROOT) -> tuple[list[str], dict[str, int]]:
    """Return (problems, counts).  Read-only; never touches the network."""
    problems: list[str] = []
    counts = {
        "sha256sums": 0,
        "evidence_manifest": 0,
        "matrix_manifest": 0,
        "runs": 0,
        "verdicts": 0,
        "sanitized": 0,
    }
    target = target.resolve()
    if (target / "SHA256SUMS").is_file():
        release_root: Path | None = target
        evidence = target / "evidence"
        counts["sha256sums"] = _check_manifest(
            target, target / "SHA256SUMS", problems, "SHA256SUMS"
        )
        _manifest_coverage(
            target, target / "SHA256SUMS", problems, "SHA256SUMS", "SHA256SUMS"
        )
    elif (target / EVIDENCE_MANIFEST).is_file():
        release_root = None
        evidence = target
    else:
        raise PackageBlocked("no SHA256SUMS or MANIFEST.release.sha256 found")
    if not evidence.is_dir():
        raise PackageBlocked("evidence bundle is missing")
    counts["evidence_manifest"] = _check_manifest(
        evidence, evidence / EVIDENCE_MANIFEST, problems, "evidence manifest"
    )
    _manifest_coverage(
        evidence, evidence / EVIDENCE_MANIFEST, problems, "evidence manifest",
        EVIDENCE_MANIFEST,
    )
    matrix_json = evidence / "matrix.json"
    if not matrix_json.is_file():
        problems.append("evidence matrix.json is missing")
        return problems, counts
    try:
        matrix = _read_json(matrix_json)
        rows = _live_rows(matrix)
    except PackageError as exc:
        problems.append(str(exc))
        return problems, counts
    environment = matrix.get("environment")
    if not isinstance(environment, dict):
        problems.append("evidence matrix.json has no environment")
        environment = {}
    matrix_manifest = evidence / MATRIX_MANIFEST
    provenance_path = evidence / "provenance-chain.json"
    if provenance_path.is_file():
        try:
            provenance = _read_json(provenance_path)
        except PackageError as exc:
            problems.append(str(exc))
        else:
            if sha256_file(matrix_manifest) != provenance.get("matrix_manifest_sha256"):
                problems.append(
                    "provenance manifest hash differs from the shipped manifest"
                )
            for key, expected in (
                ("matrix_id", matrix.get("matrix_id")),
                ("build_id", environment.get("build_id")),
                ("git_sha", environment.get("source_revision")),
            ):
                if provenance.get(key) != expected:
                    problems.append(f"provenance {key} differs from the matrix")
    build_path = evidence / "build/manifest.json"
    if build_path.is_file():
        try:
            build = _read_json(build_path)
        except PackageError as exc:
            problems.append(str(exc))
        else:
            if build.get("build_id") != environment.get("build_id"):
                problems.append("build manifest id differs from the matrix")
            if build.get("source_revision") != environment.get("source_revision"):
                problems.append("build manifest source revision differs from the matrix")
    scan_path = evidence / SCAN_FILE
    if scan_path.is_file():
        try:
            scan = _read_json(scan_path)
        except PackageError as exc:
            problems.append(str(exc))
        else:
            if scan.get("private_findings_remaining"):
                problems.append("sanitisation report records remaining private findings")
            if scan.get("private_findings_found") is None:
                problems.append("sanitisation report has no findings record")
    expected_runs = {str(row["run_id"]) for row in rows}
    actual_runs = {
        path.parent.name
        for path in (evidence / "runs").glob("*/events.ndjson")
        if path.is_file()
    }
    if expected_runs != actual_runs:
        missing = sorted(expected_runs - actual_runs)
        extra = sorted(actual_runs - expected_runs)
        if missing:
            problems.append("shipped runs are missing: " + ", ".join(missing[:4]))
        if extra:
            problems.append("shipped runs are not in matrix.json: " + ", ".join(extra[:4]))
    original_hashes = _manifest_lookup(matrix_manifest)
    for row in rows:
        run_id = str(row["run_id"])
        run_dir = evidence / "runs" / run_id
        events = run_dir / "events.ndjson"
        record_path = run_dir / "verification.json"
        if not events.is_file():
            problems.append(f"{run_id}: events.ndjson is missing")
            continue
        if not record_path.is_file():
            problems.append(f"{run_id}: verification.json is missing")
            continue
        try:
            record = _read_json(record_path)
        except PackageError as exc:
            problems.append(f"{run_id}: {exc}")
            continue
        counts["runs"] += 1
        recorded_hash = record.get("events_sha256_recorded")
        shipped_hash = sha256_file(events)
        sanitized = bool(record.get("raw_log_modified"))
        if record.get("run_id") != run_id:
            problems.append(f"{run_id}: verification record run id differs")
        if record.get("events_sha256_shipped") != shipped_hash:
            problems.append(f"{run_id}: verification record shipped hash differs")
        row_verification = row.get("verification")
        row_verification = row_verification if isinstance(row_verification, dict) else {}
        if record.get("verdict") != row_verification.get("verdict"):
            problems.append(f"{run_id}: verification record verdict differs from matrix.json")
        if recorded_hash != row.get("events", {}).get("sha256"):
            problems.append(f"{run_id}: verification record source hash differs from matrix.json")
        case = str(row.get("case", ""))
        scenario, default_mode = ROW_DEFAULTS.get(case, (None, None))
        scenario = row.get("scenario") or scenario
        expected_mode = row.get("mode") or default_mode
        if record.get("experiment") != SCENARIO_EXPERIMENTS.get(scenario):
            problems.append(f"{run_id}: verification record experiment differs from matrix.json")
        if record.get("mode") != expected_mode:
            problems.append(f"{run_id}: verification record mode differs from matrix.json")
        if sanitized:
            counts["sanitized"] += 1
        elif recorded_hash != shipped_hash:
            problems.append(f"{run_id}: shipped raw log hash differs from the record")
        relative = str(row.get("events", {}).get("bundle_path", ""))
        if not sanitized and relative in original_hashes:
            if original_hashes[relative] != shipped_hash:
                problems.append(f"{run_id}: shipped raw log hash differs from MANIFEST.sha256")
            else:
                counts["matrix_manifest"] += 1
        experiment_name = record.get("experiment")
        mode = record.get("mode")
        verdict = record.get("verdict")
        if not isinstance(experiment_name, str) or mode not in {"protected", "unprotected"}:
            problems.append(f"{run_id}: verification record has no experiment/mode")
            continue
        try:
            experiment = _load_experiment(root, release_root, experiment_name)
            result: RunEvidence = verify_run(events.read_bytes(), experiment, mode)
        except (PackageError, OSError, ContractError, ValueError) as exc:
            problems.append(f"{run_id}: verifier failed: {exc}")
            continue
        counts["verdicts"] += 1
        if result.verdict.value != verdict:
            problems.append(
                f"{run_id}: verifier verdict {result.verdict.value} differs from recorded {verdict}"
            )
            continue
        if result.run_id != run_id:
            problems.append(f"{run_id}: verifier run id differs")
        if not sanitized:
            verification = record.get("verification")
            if isinstance(verification, dict):
                expected_metrics = verification.get("metrics")
                if isinstance(expected_metrics, dict):
                    for key, value in expected_metrics.items():
                        if str(result.metrics.get(key)) != str(value):
                            problems.append(f"{run_id}: verifier metric {key} differs")
                            break
    return problems, counts


def verify(target: Path, root: Path = ROOT) -> int:
    """Verify a package directory and return the documented status."""
    print(f"package verify: {target}")
    try:
        problems, counts = check_release(target, root)
    except PackageBlocked as exc:
        print(f"package verify: BLOCKED — {exc}", file=sys.stderr)
        return BLOCKED
    for problem in problems:
        print(f"package verify: FAIL {problem}")
    print(
        "package verify: {} file(s) re-hashed from SHA256SUMS, {} from the "
        "evidence manifest, {} matrix manifest entr(ies), {} run(s) re-verified "
        "({} sanitized)".format(
            counts["sha256sums"], counts["evidence_manifest"],
            counts["matrix_manifest"], counts["runs"], counts["sanitized"],
        )
    )
    if problems:
        print(f"package verify: FAIL ({len(problems)} problem(s))")
        return FAIL
    print(f"package verify: PASS ({counts['verdicts']} verdict(s) matched)")
    return PASS


def _markdown_section(text: str, heading: str) -> str:
    pattern = re.compile(rf"^{re.escape(heading)}\s*$", re.M)
    match = pattern.search(text)
    if match is None:
        return ""
    tail = text[match.end():]
    end = re.search(r"^## ", tail, re.M)
    return (tail[: end.start()] if end else tail).strip()


def _release_notes(
    root: Path,
    plan: SourcePlan,
    bundle: MatrixBundle,
    label: str,
) -> str:
    try:
        changelog = (root / CHANGELOG).read_text(encoding="utf-8")
    except OSError as exc:
        raise PackageError(f"cannot read {CHANGELOG.as_posix()}: {exc}") from exc
    try:
        acceptance = (root / ACCEPTANCE).read_text(encoding="utf-8")
    except OSError as exc:
        raise PackageError(f"cannot read {ACCEPTANCE.as_posix()}: {exc}") from exc
    unreleased = _markdown_section(changelog, "## [Unreleased]")
    if not unreleased:
        raise PackageError("CHANGELOG.md has no [Unreleased] section")
    frozen = _markdown_section(acceptance, "## Frozen identity")
    gates = _markdown_section(acceptance, "## Gate summary")
    matrix_results = _markdown_section(
        acceptance, "## Final matrix results (VMware, 2 vCPU / 2 GiB, 3 rounds)"
    )
    risks = _markdown_section(acceptance, "## Residual risks")
    parts = [
        f"# Release notes: {label}",
        "",
        "Generated from `CHANGELOG.md` (`## [Unreleased]`) and "
        "`docs/FINAL_ACCEPTANCE_REPORT.md`. It adds no new claims.",
        "",
        "| Item | Value |",
        "| --- | --- |",
        f"| Ref | `{plan.ref}` |",
        f"| Commit | `{plan.commit}` |",
        f"| Matrix | `{bundle.matrix_id}` |",
        f"| Build | `{bundle.build_id}` |",
        f"| Matrix source revision | `{bundle.source_revision}` |",
        "",
        "## Changes from CHANGELOG.md",
        "",
        unreleased,
        "",
        "## Frozen identity (from the acceptance record)",
        "",
        frozen or "NOT_RECORDED",
        "",
        "## Gate summary (from the acceptance record)",
        "",
        gates or "NOT_RECORDED",
        "",
        "## Final matrix results (from the acceptance record)",
        "",
        matrix_results or "NOT_RECORDED",
        "",
        "## Residual risks (from the acceptance record)",
        "",
        risks or "NOT_RECORDED",
        "",
        "## Scope",
        "",
        "This package is built and verified locally. It does not publish or "
        "upload anything, does not create a git tag, and does not change the "
        "submission gate recorded in `CHANGELOG.md`.",
        "",
    ]
    return "\n".join(parts)


def _reproduce(plan: SourcePlan, bundle: MatrixBundle, label: str) -> str:
    return "\n".join([
        f"# Reproducing {label}",
        "",
        "The source archive is `source/"
        f"{SOURCE_PREFIX}{plan.commit[:12]}.tar.gz`, produced by `git archive` "
        f"of `{plan.ref}` (`{plan.commit}`), restricted to "
        "`docs/PUBLIC_FILE_LIST.md`.",
        "",
        "The build record lists any public-list file that is absent at the ref "
        "(for example, files added after the last commit) and any tracked file "
        "that is not listed. Neither group is shipped.",
        "",
        f"The evidence bundle is `evidence/` for matrix `{bundle.matrix_id}`, "
        f"build `{bundle.build_id}`, source revision "
        f"`{bundle.source_revision}`. The receipt set includes the QEMU C02 "
        "result when present; that receipt is not part of the VMware matrix.",
        "",
        "## Quick start",
        "",
        "Follow the quickstart in `README.md` and `docs/quickstart.md`. The "
        "release package does not replace the SDK, VM or guest setup; those "
        "remain local and are not redistributed.",
        "",
        "## Offline verification",
        "",
        "From the repository root, with the project interpreter:",
        "",
        "```powershell",
        ".venv\\Scripts\\python.exe scripts/rl.py package --verify "
        f"artifacts/release/{label}",
        "```",
        "",
        "The command re-hashes every file listed in `SHA256SUMS` and "
        "`evidence/MANIFEST.release.sha256`, checks the shipped matrix files "
        "against the original `evidence/MANIFEST.sha256`, and runs "
        "`host/resiliencelab/evidence.py` `verify_run` on every shipped raw "
        "event log. It compares each computed verdict with "
        "`evidence/runs/<run-id>/verification.json`. No guest, network or SDK "
        "is used. A pass exits `0`; a mismatch exits `2`.",
        "",
        "## Layout",
        "",
        "| Path | Meaning |",
        "| --- | --- |",
        "| `source/` | Deterministic public source archive. |",
        "| `evidence/` | Strict-allowlist matrix evidence with its own manifest. |",
        "| `evidence/SANITIZATION.json` | Per-file scan, field substitutions and both hashes. |",
        "| `BUILD_RECORD.json` | Git, matrix, tool and output hash record. |",
        "| `SHA256SUMS` | SHA-256 of every shipped file except itself. |",
        "| `RELEASE_NOTES.md` | Generated release notes. |",
        "",
        "Raw event logs are shipped unmodified only because the privacy scan "
        "found no private data in them. Receipt fields replaced by rule are "
        "listed in `evidence/SANITIZATION.json` with the original and shipped "
        "hashes. The originals under `artifacts/` were not modified.",
        "",
    ])


def _tool_versions(root: Path) -> dict[str, str]:
    versions = {
        "python": platform.python_version(),
        "platform": platform.platform(),
    }
    try:
        versions["git"] = _git(root, "--version").stdout.strip()
    except PackageError:
        versions["git"] = "unavailable"
    for name, key in (("pydantic", "pydantic"), ("PyYAML", "pyyaml")):
        try:
            versions[key] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[key] = "unavailable"
    return versions


def _output_files(release: Path) -> list[dict[str, Any]]:
    outputs = []
    for path in sorted(p for p in release.rglob("*") if p.is_file()):
        relative = path.relative_to(release).as_posix()
        if relative in {"BUILD_RECORD.json", "SHA256SUMS"}:
            continue
        outputs.append({
            "path": relative,
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        })
    return outputs


def package(
    ref: str = "HEAD",
    matrix_id: str = DEFAULT_MATRIX,
    label: str | None = None,
    *,
    root: Path = ROOT,
    release_root: Path | None = None,
) -> int:
    """Build a release package and return ``0`` or a documented failure code."""
    root = root.resolve()
    release_root = (release_root or (root / RELEASE_ROOT)).resolve()
    try:
        plan = plan_source(root, ref)
    except PackageBlocked as exc:
        print(f"package: BLOCKED — {exc}", file=sys.stderr)
        return BLOCKED
    except PackageError as exc:
        print(f"package: FAIL — {exc}", file=sys.stderr)
        return FAIL
    chosen = label or plan.commit[:12]
    if not LABEL_RE.fullmatch(chosen):
        print("package: FAIL — invalid --tag-name", file=sys.stderr)
        return FAIL
    destination = release_root / chosen
    if destination.exists():
        print(f"package: FAIL — output directory exists: {destination}", file=sys.stderr)
        return FAIL
    print(f"package: ref={plan.ref} commit={plan.commit} label={chosen}")
    if plan.listed_not_in_ref:
        print(
            "package: note: listed but absent at the ref (not shipped): "
            + ", ".join(plan.listed_not_in_ref[:6])
        )
    if plan.tracked_not_listed:
        print(
            "package: note: tracked but not in the public list (not shipped): "
            + ", ".join(plan.tracked_not_listed[:6])
        )
    try:
        destination.mkdir(parents=True)
        bundle = load_matrix(root, matrix_id)
        source_info = build_source_archive(root, plan, destination / "source" / f"{SOURCE_PREFIX}{plan.commit[:12]}.tar.gz")
        source_info["path"] = f"source/{source_info['path']}"
        evidence = destination / "evidence"
        evidence.mkdir()
        shipped, substitutions = _build_evidence(root, bundle, evidence)
        scan = _scan_document(bundle, shipped, substitutions)
        _write_bytes(evidence / SCAN_FILE, _json_bytes(scan))
        evidence_files = [(item.sha256, item.path) for item in shipped]
        evidence_files.append((sha256_file(evidence / SCAN_FILE), SCAN_FILE))
        _write_text(
            evidence / EVIDENCE_MANIFEST,
            _manifest_text(evidence_files),
        )
        _write_text(destination / "RELEASE_NOTES.md", _release_notes(root, plan, bundle, chosen))
        _write_text(destination / "REPRODUCE.md", _reproduce(plan, bundle, chosen))
        build_record = {
            "schema": "resiliencelab.release-package/1",
            "package_label": chosen,
            "tag": {
                "name": chosen if label else None,
                "created": False,
                "note": "--tag-name is a label only; no git tag is created",
            },
            "git": {"ref": plan.ref, "commit": plan.commit, "short": plan.commit[:12]},
            "matrix": {
                "id": bundle.matrix_id,
                "build_id": bundle.build_id,
                "source_revision": bundle.source_revision,
                "manifest_sha256": bundle.manifest_sha256,
                "live_runs": len(_live_rows(bundle.data)),
            },
            "source_archive": source_info,
            "evidence": {
                "path": "evidence",
                "files": len(shipped) + 1,
                "manifest": f"evidence/{EVIDENCE_MANIFEST}",
                "raw_logs_modified": False,
                "sanitized_files": [item.path for item in shipped if item.sanitized],
            },
            "public_file_list": {
                "listed": len(plan.listed),
                "shipped": len(plan.shippable),
                "listed_not_in_ref": list(plan.listed_not_in_ref),
                "tracked_not_listed": list(plan.tracked_not_listed),
            },
            "privacy_scan": {
                "files_scanned": len(shipped),
                "findings_found": scan["private_findings_found"],
                "findings_remaining": scan["private_findings_remaining"],
                "informational": scan["informational_findings"],
                "raw_event_logs_modified": False,
                "document": f"evidence/{SCAN_FILE}",
            },
            "tools": _tool_versions(root),
            "outputs_manifest": "SHA256SUMS",
            "outputs_note": (
                "SHA256SUMS covers every shipped file including BUILD_RECORD.json; "
                "the outputs list below excludes BUILD_RECORD.json and SHA256SUMS."
            ),
            "verify_command": f"python scripts/rl.py package --verify artifacts/release/{chosen}",
        }
        build_record["outputs"] = _output_files(destination)
        _write_bytes(destination / "BUILD_RECORD.json", _json_bytes(build_record))
        _write_text(
            destination / "SHA256SUMS",
            _manifest_text(
                (sha256_file(path), path.relative_to(destination).as_posix())
                for path in destination.rglob("*")
                if path.is_file() and path.name != "SHA256SUMS"
            ),
        )
        problems: list[str] = []
        _check_manifest(destination, destination / "SHA256SUMS", problems, "SHA256SUMS")
        _check_manifest(evidence, evidence / EVIDENCE_MANIFEST, problems, "evidence manifest")
        if problems:
            raise PackageError("self-check failed: " + "; ".join(problems[:3]))
    except PackageBlocked as exc:
        shutil.rmtree(destination, ignore_errors=True)
        print(f"package: BLOCKED — {exc}", file=sys.stderr)
        return BLOCKED
    except (PackageError, OSError) as exc:
        shutil.rmtree(destination, ignore_errors=True)
        print(f"package: FAIL — {exc}", file=sys.stderr)
        return FAIL
    print(
        "package: PASS — {} source file(s), {} evidence file(s), "
        "{} run(s), output {}".format(
            source_info["files"], len(shipped) + 1,
            len(_live_rows(bundle.data)), destination,
        )
    )
    return PASS


__all__ = [
    "BLOCKED",
    "FAIL",
    "PASS",
    "MatrixBundle",
    "PackageBlocked",
    "PackageError",
    "PrivateIdentity",
    "SourcePlan",
    "build_source_archive",
    "check_release",
    "load_matrix",
    "package",
    "parse_public_list",
    "plan_source",
    "sanitize_document",
    "scan_bytes",
    "sha256_file",
    "verify",
]
