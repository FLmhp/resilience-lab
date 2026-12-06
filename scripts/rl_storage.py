"""Inventory one pinned QNX release and archive explicit run evidence.

The default action is read-only: it lists the bounded ``runs`` directory of the
pinned build.  With ``--run`` it inspects that canonical UUID and can either
archive its allowlisted files or print a dry-run cleanup view.  No guest file
is ever deleted, and no command accepts an arbitrary path or shell fragment.

The guest has no ``sha256sum``.  Byte verification therefore always uses two
independent pinned SCP reads of the same idle file plus an after-read size
guard.  Local SHA-256 equality is only the comparison primitive.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Sequence

from rl_evidence import Evidence, Run
from rl_target import (
    DEPLOYED_PATH,
    RECEIPTS_PATH,
    LiveTargetError,
    _Blocked,
    _Failed,
    _Target,
    _assert_regular,
    _audit,
    _read_data_space,
    _read_json_object,
    _run_remote,
    _scp_transfer,
    _sha256_file,
    _sh_quote,
    _target_record,
)

STAGE = "E05"
ARCHIVE_ROOT = Path("artifacts/archive")
INVENTORY_TIMEOUT_S = 90
TRANSFER_TIMEOUT_S = 30
BUSY_TIMEOUT_S = 30
MAX_RUNS = 200
MAX_FILES = 8
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_RUN_BYTES = 128 * 1024 * 1024

BUILD_ID_RE = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}")
RUN_ID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
RUN_FILE_NAMES = ("events.ndjson", "gateway-run", "gateway-exit")
LOG_KEY = "supervisor.log"
LOG_SUFFIX = ".supervisor.log"
MANIFEST_VERSION = 1


@dataclass(frozen=True)
class Pin:
    """One validated local deployment receipt for this target."""

    build_id: str
    release: str
    scp_mode: str


@dataclass
class RunView:
    """Bounded observation of one canonical run UUID."""

    run_id: str
    has_dir: bool = False
    dir_kib: int | None = None
    files: dict[str, int] = field(default_factory=dict)
    log_bytes: int | None = None
    log_kib: int | None = None
    problems: set[str] = field(default_factory=set)


@dataclass
class Inventory:
    """Bounded release inventory used only for listing and explicit lookup."""

    runs: dict[str, RunView] = field(default_factory=dict)
    unexpected: int = 0
    truncated: bool = False
    hidden: bool = False


@dataclass(frozen=True)
class Candidate:
    """One dry-run cleanup path and its allocation estimate."""

    path: str
    kib: int | None
    bytes: int


def _int(value: str, label: str) -> int:
    """Parse one bounded unsigned decimal token."""
    if not value.isdigit() or len(value) > 12:
        raise _Blocked(f"{label} is invalid")
    return int(value)


def _kib(value: str) -> int | None:
    """Parse a ``du -k`` value; ``-1`` means the estimate is unavailable."""
    if value == "-1":
        return None
    return _int(value, "allocation estimate")


def _file_set(view: RunView) -> dict[str, str]:
    """Return observed files keyed by manifest name and remote path."""
    result = {name: f"runs/{view.run_id}/{name}" for name in view.files}
    if view.log_bytes is not None:
        result[LOG_KEY] = f"runs/{view.run_id}{LOG_SUFFIX}"
    return result


def _expected_size(view: RunView, key: str) -> int:
    """Return the observed byte count for one manifest key."""
    if key == LOG_KEY:
        if view.log_bytes is None:
            raise _Blocked("run log was not observed")
        return view.log_bytes
    if key not in view.files:
        raise _Blocked("run file was not observed")
    return view.files[key]


def _pin_from_receipt(data: dict[str, Any], target: _Target) -> Pin | None:
    """Return a pin only when the receipt describes this exact target."""
    build_id = data.get("build_id")
    if not isinstance(build_id, str) or not BUILD_ID_RE.fullmatch(build_id):
        return None
    if data.get("target") != _target_record(target):
        return None
    release = data.get("release_dir")
    if release != target.release_dir(build_id):
        return None
    scp_mode = data.get("scp_mode")
    if scp_mode not in {"sftp", "legacy"}:
        return None
    return Pin(build_id=build_id, release=release, scp_mode=scp_mode)


def _pin(evidence: Evidence, target: _Target, requested: str | None) -> Pin:
    """Load the explicitly requested build or the current deployed build."""
    if requested is None:
        data = _read_json_object(evidence.root / DEPLOYED_PATH, "current deployment receipt")
    else:
        if not BUILD_ID_RE.fullmatch(requested):
            raise _Blocked("requested release ID is invalid")
        data = _read_json_object(
            evidence.root / RECEIPTS_PATH / f"{requested}.json", "deployment receipt"
        )
    pin = _pin_from_receipt(data, target)
    if pin is None or (requested is not None and pin.build_id != requested):
        raise _Blocked("release receipt is not pinned to this target")
    return pin


def _active_build(evidence: Evidence, target: _Target) -> str | None:
    """Return the currently deployed build ID, or ``None`` when unknown."""
    path = evidence.root / DEPLOYED_PATH
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _Blocked("current deployment receipt is unreadable") from exc
    pin = _pin_from_receipt(_read_json_object(path, "current deployment receipt"), target)
    return pin.build_id if pin is not None else None


def _inventory_script(release: str) -> str:
    """Return the fixed, bounded, read-only ``runs`` inventory script."""
    root = _sh_quote(release)
    return "".join((
        f"cd {root} || {{ echo RL_ERR release; exit 21; }}; ",
        f"test ! -L {root} || {{ echo RL_ERR release-link; exit 22; }}; ",
        "[ -d runs ] || { echo RL_NORUNS; exit 0; }; ",
        "test ! -L runs || { echo RL_ERR runs-link; exit 23; }; ",
        "cd runs || { echo RL_ERR runs; exit 24; }; ",
        "seen=0; ",
        "for entry in *; do ",
        '[ -e "$entry" ] || [ -L "$entry" ] || continue; ',
        "seen=$((seen + 1)); ",
        f'[ "$seen" -le {MAX_RUNS} ] || {{ echo RL_LIMIT; break; }}; ',
        'if [ -L "$entry" ]; then echo RL_ENTRY_LINK; continue; fi; ',
        'if [ -d "$entry" ]; then ',
        "kib=$(du -sk \"./$entry\" 2>/dev/null | awk '{print $1}'); ",
        '[ -n "$kib" ] || kib=-1; ',
        'printf "RL_RUN %s %s\\n" "$entry" "$kib"; ',
        "files=0; ",
        'for child in "$entry"/*; do ',
        '[ -e "$child" ] || [ -L "$child" ] || continue; ',
        "files=$((files + 1)); ",
        f'[ "$files" -le {MAX_FILES} ] || {{ echo RL_FILE_LIMIT; break; }}; ',
        "base=${child##*/}; ",
        'case "$base" in events.ndjson|gateway-run|gateway-exit) ;; ',
        '*) echo RL_FILE_UNKNOWN; continue ;; esac; ',
        'if [ -L "$child" ]; then echo "RL_FILE_LINK $base"; continue; fi; ',
        '[ -f "$child" ] || { echo "RL_FILE_OTHER $base"; continue; }; ',
        'bytes=$(wc -c < "$child") || { echo RL_ERR wc; exit 25; }; ',
        'echo "RL_FILE $base $bytes"; ',
        "done; ",
        'total=$(ls -a "./$entry" 2>/dev/null | wc -l); ',
        "total=$((total - 2)); ",
        '[ "$total" -eq "$files" ] || echo RL_DIR_HIDDEN; ',
        'elif [ -f "$entry" ]; then ',
        'case "$entry" in *.supervisor.log) ',
        'bytes=$(wc -c < "$entry") || { echo RL_ERR wc; exit 25; }; ',
        "kib=$(du -sk \"./$entry\" 2>/dev/null | awk '{print $1}'); ",
        '[ -n "$kib" ] || kib=-1; ',
        'printf "RL_LOG %s %s %s\\n" "$entry" "$bytes" "$kib" ;; ',
        '*) echo RL_ENTRY_UNKNOWN ;; esac; ',
        'else echo RL_ENTRY_OTHER; fi; ',
        "done; ",
        'total=$(ls -a . 2>/dev/null | wc -l); ',
        "total=$((total - 2)); ",
        '[ "$total" -eq "$seen" ] || echo RL_HIDDEN; ',
        "echo RL_DONE",
    ))


def _busy_script() -> str:
    """Return the fixed project-process guard used before archive/cleanup work."""
    return (
        "command -v pidin >/dev/null 2>&1 || { echo RL_NO_PIDIN; exit 76; }; "
        "if pidin 2>/dev/null | grep -E "
        "'rl-(sensor|fusion|control|supervisor|gateway)' >/dev/null 2>&1; "
        "then echo RL_BUSY; exit 75; fi; echo RL_IDLE"
    )


def _size_script(path: str) -> str:
    """Return one fixed after-read size guard for an allowlisted guest file."""
    quoted = _sh_quote(path)
    return "".join((
        f"test -f {quoted} || {{ echo RL_GUARD missing; exit 23; }}; ",
        f"test ! -L {quoted} || {{ echo RL_GUARD link; exit 24; }}; ",
        f"bytes=$(wc -c < {quoted}) || exit 25; ",
        'echo "RL_GUARD size=$bytes"',
    ))


def _run_fixed(
    evidence: Evidence,
    target: _Target,
    command: str,
    *,
    label: str,
    release: str,
    timeout: int,
) -> Run:
    """Run one fixed remote command and translate transport failure to BLOCKED."""
    run = _run_remote(
        evidence,
        target,
        command,
        stage=STAGE,
        label=label,
        release=release,
        timeout=timeout,
    )
    if run.timed_out:
        raise _Blocked(f"{label} timed out")
    if run.code == 255:
        raise _Blocked(f"{label} SSH transport failed")
    return run


def _parse_inventory(stdout: str) -> Inventory:
    """Parse the fixed inventory and reject malformed or contradictory output."""
    inventory = Inventory()
    current: RunView | None = None
    terminal = False
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line == "RL_DONE" or line == "RL_NORUNS":
            terminal = True
            continue
        if line == "RL_LIMIT":
            inventory.truncated = True
            continue
        if line == "RL_HIDDEN":
            inventory.hidden = True
            continue
        if line == "RL_ENTRY_LINK" or line == "RL_ENTRY_OTHER" or line == "RL_ENTRY_UNKNOWN":
            inventory.unexpected += 1
            continue
        if line.startswith("RL_RUN "):
            body = line[len("RL_RUN ") :]
            name, separator, kib_text = body.rpartition(" ")
            if not separator or not RUN_ID_RE.fullmatch(name):
                inventory.unexpected += 1
                current = None
                continue
            view = inventory.runs.get(name)
            if view is not None and view.has_dir:
                raise _Blocked("target inventory repeated a run directory")
            if view is None:
                view = RunView(run_id=name)
                inventory.runs[name] = view
            view.has_dir = True
            view.dir_kib = _kib(kib_text)
            current = view
            continue
        if line.startswith("RL_LOG "):
            parts = line[len("RL_LOG ") :].rsplit(" ", 2)
            if len(parts) != 3:
                inventory.unexpected += 1
                continue
            name, bytes_text, kib_text = parts
            if not name.endswith(LOG_SUFFIX) or not RUN_ID_RE.fullmatch(name[: -len(LOG_SUFFIX)]):
                inventory.unexpected += 1
                continue
            run_id = name[: -len(LOG_SUFFIX)]
            view = inventory.runs.setdefault(run_id, RunView(run_id=run_id))
            if view.log_bytes is not None:
                raise _Blocked("target inventory repeated a run log")
            view.log_bytes = _int(bytes_text, "run log size")
            view.log_kib = _kib(kib_text)
            if view.log_bytes > MAX_FILE_BYTES:
                view.problems.add("oversize")
            continue
        if line.startswith("RL_FILE "):
            parts = line.split()
            if len(parts) != 3 or parts[1] not in RUN_FILE_NAMES:
                raise _Blocked("target inventory file record is invalid")
            if current is None:
                inventory.unexpected += 1
                continue
            name = parts[1]
            if name in current.files:
                raise _Blocked("target inventory repeated a run file")
            current.files[name] = _int(parts[2], "run file size")
            if current.files[name] > MAX_FILE_BYTES:
                current.problems.add("oversize")
            continue
        if line.startswith("RL_FILE_LINK "):
            if line[len("RL_FILE_LINK ") :] not in RUN_FILE_NAMES:
                raise _Blocked("target inventory link record is invalid")
            if current is not None:
                current.problems.add("link-file")
            else:
                inventory.unexpected += 1
            continue
        if line.startswith("RL_FILE_OTHER "):
            if line[len("RL_FILE_OTHER ") :] not in RUN_FILE_NAMES:
                raise _Blocked("target inventory other record is invalid")
            if current is not None:
                current.problems.add("other-file")
            else:
                inventory.unexpected += 1
            continue
        if line == "RL_FILE_LIMIT":
            if current is not None:
                current.problems.add("limit")
            else:
                inventory.unexpected += 1
            continue
        if line == "RL_FILE_UNKNOWN":
            if current is not None:
                current.problems.add("unknown")
            else:
                inventory.unexpected += 1
            continue
        if line == "RL_DIR_HIDDEN":
            if current is not None:
                current.problems.add("hidden")
            else:
                inventory.unexpected += 1
            continue
        if line.startswith("RL_ERR "):
            if line == "RL_ERR release":
                raise _Blocked("target release is missing")
            raise _Blocked("target run inventory failed")
        raise _Blocked("target run inventory output was not understood")
    if not terminal:
        raise _Blocked("target run inventory did not finish")
    for view in inventory.runs.values():
        if sum(view.files.values()) + (view.log_bytes or 0) > MAX_RUN_BYTES:
            view.problems.add("run-oversize")
    return inventory


def _busy(evidence: Evidence, target: _Target, release: str) -> bool | None:
    """Return project-process activity, or ``None`` when it cannot be checked."""
    run = _run_fixed(
        evidence,
        target,
        _busy_script(),
        label="storage-busy",
        release=release,
        timeout=BUSY_TIMEOUT_S,
    )
    if run.code == 0 and run.stdout.strip() == "RL_IDLE":
        return False
    if run.code == 75 and run.stdout.strip() == "RL_BUSY":
        return True
    if run.code == 76:
        return None
    raise _Blocked("project process state could not be checked")


def _manifest_path(evidence: Evidence, pin: Pin, run_id: str) -> Path:
    """Return the fixed per-run local manifest path."""
    if not RUN_ID_RE.fullmatch(run_id):
        raise _Blocked("archive run ID is invalid")
    return evidence.root / ARCHIVE_ROOT / pin.build_id / "runs" / f"{run_id}.json"


def _archive_file(evidence: Evidence, pin: Pin, run_id: str, key: str) -> Path:
    """Return the fixed local archive path for one allowlisted run file."""
    if not RUN_ID_RE.fullmatch(run_id):
        raise _Blocked("archive run ID is invalid")
    if key == LOG_KEY:
        return evidence.root / ARCHIVE_ROOT / pin.build_id / "runs" / f"{run_id}{LOG_SUFFIX}"
    if key not in RUN_FILE_NAMES:
        raise _Blocked("archive file name is not allowlisted")
    return evidence.root / ARCHIVE_ROOT / pin.build_id / "runs" / run_id / key


def _read_manifest(evidence: Evidence, pin: Pin, view: RunView) -> dict[str, Any] | None:
    """Read and validate an existing per-run manifest against observed files."""
    path = _manifest_path(evidence, pin, view.run_id)
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _Blocked("archive manifest is unreadable") from exc
    data = _read_json_object(path, "archive manifest")
    if (
        data.get("version") != MANIFEST_VERSION
        or data.get("build_id") != pin.build_id
        or data.get("run_id") != view.run_id
    ):
        raise _Failed("archive manifest identity is invalid")
    files = data.get("files")
    expected = _file_set(view)
    if not isinstance(files, dict) or set(files) != set(expected):
        raise _Failed("archive manifest does not cover the observed run files")
    for key, item in files.items():
        if not isinstance(item, dict):
            raise _Failed("archive manifest file entry is invalid")
        size = item.get("bytes")
        digest = item.get("sha256")
        if (
            not isinstance(size, int)
            or isinstance(size, bool)
            or not 0 <= size <= MAX_FILE_BYTES
            or not isinstance(digest, str)
            or not SHA256_RE.fullmatch(digest)
            or item.get("remote") != expected[key]
        ):
            raise _Failed("archive manifest file entry is invalid")
        try:
            local_size, local_digest = _local_info(
                _archive_file(evidence, pin, view.run_id, key)
            )
        except _Blocked:
            raise _Failed("archive manifest does not match local archive files") from None
        if local_size != size or local_digest != digest.lower():
            raise _Failed("archive manifest does not match local archive files")
    return data


def _write_manifest(
    evidence: Evidence, pin: Pin, view: RunView, verified: dict[str, tuple[int, str]]
) -> None:
    """Write one exclusive manifest, preserving an identical existing file."""
    payload = {
        "version": MANIFEST_VERSION,
        "build_id": pin.build_id,
        "run_id": view.run_id,
        "files": {
            key: {"bytes": size, "sha256": digest, "remote": _file_set(view)[key]}
            for key, (size, digest) in verified.items()
        },
    }
    path = _manifest_path(evidence, pin, view.run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        with path.open("xb") as handle:
            handle.write(content)
        return
    except FileExistsError:
        pass
    except OSError as exc:
        raise _Blocked("archive manifest could not be written") from exc
    existing = _read_json_object(path, "archive manifest")
    core = {key: payload[key] for key in ("version", "build_id", "run_id", "files")}
    if {key: existing.get(key) for key in core} != core:
        raise _Failed("archive manifest already exists with different content")


def _local_info(path: Path) -> tuple[int, str]:
    """Return a plain local file's size and digest within the storage bound."""
    _assert_regular(path, "local archive file")
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise _Failed("local archive file exceeds the storage bound")
    return size, _sha256_file(path)


def _download(
    evidence: Evidence,
    target: _Target,
    pin: Pin,
    relative: str,
    destination: Path,
    legacy: bool,
) -> bool:
    """Copy one fixed release-relative file and return the effective SCP mode."""
    run, updated = _scp_transfer(
        evidence,
        target,
        f"{target.alias}:{pin.release}/{relative}",
        str(destination),
        label="storage-download",
        legacy=legacy,
        release=pin.release,
    )
    if run.timed_out:
        raise _Blocked("archive download timed out")
    if run.code == 255:
        raise _Blocked("SSH transport failed during archive download")
    if run.code != 0:
        raise _Blocked("archive download failed")
    return updated


def _guard_size(
    evidence: Evidence, target: _Target, pin: Pin, relative: str, expected: int
) -> None:
    """Require the guest size to remain as observed after two bounded reads."""
    run = _run_fixed(
        evidence,
        target,
        _size_script(f"{pin.release}/{relative}"),
        label="storage-size-guard",
        release=pin.release,
        timeout=TRANSFER_TIMEOUT_S,
    )
    if run.code in {23, 24}:
        raise _Failed("guest source file changed while it was read")
    if run.code != 0:
        raise _Failed("guest source size could not be checked")
    match = re.fullmatch(r"RL_GUARD size=([0-9]+)", run.stdout.strip())
    if match is None or _int(match.group(1), "size guard") != expected:
        raise _Failed("guest source size changed while it was read")


def _read_twice(
    evidence: Evidence,
    target: _Target,
    pin: Pin,
    relative: str,
    expected: int,
    temporary: Path,
    slot: int,
    legacy: bool,
) -> tuple[str, Path, bool]:
    """Download one file twice, compare both reads, and return retained bytes."""
    if expected > MAX_FILE_BYTES:
        raise _Failed("guest file exceeds the storage bound")
    first = temporary / f"read-{slot}-a.bin"
    second = temporary / f"read-{slot}-b.bin"
    # An earlier installation may have linked one of these paths into the
    # archive. Detach the scratch names before SCP can truncate their inodes.
    try:
        first.unlink(missing_ok=True)
        second.unlink(missing_ok=True)
    except OSError as exc:
        raise _Blocked("archive scratch files could not be reset safely") from exc
    legacy = _download(evidence, target, pin, relative, first, legacy)
    legacy = _download(evidence, target, pin, relative, second, legacy)
    first_size, first_digest = _local_info(first)
    second_size, second_digest = _local_info(second)
    if first_size != expected or second_size != expected or first_digest != second_digest:
        raise _Failed("two guest reads did not produce identical bytes")
    _guard_size(evidence, target, pin, relative, expected)
    return first_digest, first, legacy


@contextlib.contextmanager
def _temporary(evidence: Evidence) -> Iterator[Path]:
    """Yield one bounded local temporary directory under ``artifacts``."""
    artifacts = evidence.root / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    try:
        name = tempfile.mkdtemp(prefix=".rl-storage-", dir=str(artifacts))
    except OSError as exc:
        raise _Blocked("local temporary directory is unavailable") from exc
    try:
        yield Path(name)
    finally:
        shutil.rmtree(name, ignore_errors=True)


def _install(temporary: Path, destination: Path, size: int, digest: str) -> None:
    """Install verified bytes without replacing an existing destination file."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(temporary, destination)
    except FileExistsError as exc:
        raise _Failed("archive destination already exists") from exc
    except OSError:
        try:
            with temporary.open("rb") as source, destination.open("xb") as target:
                shutil.copyfileobj(source, target)
        except FileExistsError as exc:
            raise _Failed("archive destination already exists") from exc
        except OSError as exc:
            try:
                destination.unlink()
            except OSError:
                pass
            raise _Blocked("archive destination could not be created") from exc
    try:
        installed_size, installed_digest = _local_info(destination)
        if installed_size != size or installed_digest != digest:
            raise _Failed("installed archive file does not match verified bytes")
    except BaseException:
        try:
            destination.unlink()
        except OSError:
            pass
        raise


def _archive_run(
    evidence: Evidence, target: _Target, pin: Pin, view: RunView, temporary: Path
) -> tuple[str, dict[str, tuple[int, str]]]:
    """Archive or confirm one explicit run; return status and verified digests."""
    if view.problems:
        raise _Failed("run is not safe to archive: " + "|".join(sorted(view.problems)))
    files = _file_set(view)
    if not files:
        raise _Failed("run has no allowlisted files")
    if sum(_expected_size(view, key) for key in files) > MAX_RUN_BYTES:
        raise _Blocked("run exceeds the archive byte bound")

    manifest = _read_manifest(evidence, pin, view)
    legacy = pin.scp_mode == "legacy"
    verified: dict[str, tuple[int, str]] = {}
    if manifest is not None:
        for slot, (key, relative) in enumerate(files.items()):
            item = manifest["files"][key]
            digest, _path, legacy = _read_twice(
                evidence, target, pin, relative, item["bytes"], temporary, slot, legacy
            )
            if digest != item["sha256"].lower():
                raise _Failed("guest bytes differ from the archive manifest")
            verified[key] = (item["bytes"], digest)
        return "already", verified

    for slot, (key, relative) in enumerate(files.items()):
        size = _expected_size(view, key)
        destination = _archive_file(evidence, pin, view.run_id, key)
        existing: tuple[int, str] | None = None
        try:
            existing = _local_info(destination)
        except _Failed:
            raise _Failed("archive destination is not safe to extend") from None
        except _Blocked:
            existing = None
        digest, retained, legacy = _read_twice(
            evidence, target, pin, relative, size, temporary, slot, legacy
        )
        if existing is not None:
            if existing[0] != size or existing[1] != digest:
                raise _Failed("existing archive file differs; it was preserved")
        else:
            _install(retained, destination, size, digest)
        verified[key] = (size, digest)
    _write_manifest(evidence, pin, view, verified)
    return "archived", verified


def _cleanup(
    evidence: Evidence,
    target: _Target,
    pin: Pin,
    view: RunView,
    active: str | None,
    temporary: Path,
    verified: dict[str, tuple[int, str]] | None,
    busy: bool | None,
) -> None:
    """Print a dry-run candidate view for one explicit run; never delete."""
    if active is None:
        print("cleanup_status=refused reason=active-release-unknown")
        return
    if pin.build_id == active:
        print("cleanup_status=refused reason=active-release")
        return
    if busy is not False:
        reason = "process-state-unknown" if busy is None else "project-process-running"
        print(f"cleanup_status=refused reason={reason}")
        return
    if view.problems:
        print("cleanup_status=refused reason=" + "|".join(sorted(view.problems)))
        return
    try:
        manifest = _read_manifest(evidence, pin, view)
    except _Failed as exc:
        print(f"cleanup_status=refused reason={exc}")
        return
    if manifest is None:
        print("cleanup_status=refused reason=not-archived")
        return

    digests = dict(verified or {})
    for key, (size, digest) in digests.items():
        item = manifest["files"].get(key)
        if item is None or size != item["bytes"] or digest != item["sha256"].lower():
            print("cleanup_status=refused reason=source-changed")
            return
    legacy = pin.scp_mode == "legacy"
    for slot, (key, relative) in enumerate(_file_set(view).items()):
        if key in digests:
            continue
        item = manifest["files"][key]
        try:
            digest, _path, legacy = _read_twice(
                evidence, target, pin, relative, item["bytes"], temporary, slot, legacy
            )
        except _Failed:
            print("cleanup_status=refused reason=source-changed")
            return
        if digest != item["sha256"].lower():
            print("cleanup_status=refused reason=source-changed")
            return
        digests[key] = (item["bytes"], digest)

    candidates: list[Candidate] = []
    if view.has_dir:
        candidates.append(
            Candidate(
                path=f"runs/{view.run_id}/",
                kib=view.dir_kib,
                bytes=sum(view.files.values()),
            )
        )
    if view.log_bytes is not None:
        candidates.append(
            Candidate(
                path=f"runs/{view.run_id}{LOG_SUFFIX}",
                kib=view.log_kib,
                bytes=view.log_bytes,
            )
        )
    if not candidates:
        print("cleanup_status=refused reason=no-items")
        return

    print("cleanup_status=ready")
    for candidate in candidates:
        kib = "unknown" if candidate.kib is None else str(candidate.kib)
        print(f"cleanup_candidate {candidate.path} kib={kib} bytes={candidate.bytes}")
    reclaim = sum(item.kib for item in candidates if item.kib is not None)
    complete = all(item.kib is not None for item in candidates)
    try:
        space = _read_data_space(evidence, target, pin.release, stage=STAGE)
        before: int | None = space.available_kb
    except (LiveTargetError, _Blocked):
        before = None
    if before is None:
        print("before_available_kib=unknown")
        print("projected_available_kib=unknown")
    else:
        print(f"before_available_kib={before}")
        print(f"projected_available_kib={before + reclaim}")
    print(f"reclaim_kib={reclaim} reclaim_complete={str(complete).lower()}")
    print(
        "projection_note=du-allocated KiB estimate; actual free space may differ "
        "from filesystem block and directory overhead"
    )
    print("cleanup_action=none (dry-run only; this action never deletes guest files)")


def _print_inventory(pin: Pin, inventory: Inventory) -> None:
    """Print the bounded read-only release inventory."""
    print("target-storage: INVENTORY (READ-ONLY)")
    print(
        f"release={pin.build_id} bounds runs<={MAX_RUNS} files_per_run<={MAX_FILES} "
        f"file_bytes<={MAX_FILE_BYTES} run_bytes<={MAX_RUN_BYTES} "
        f"inventory_timeout_s={INVENTORY_TIMEOUT_S}"
    )
    for view in inventory.runs.values():
        kib = "unknown" if view.dir_kib is None else str(view.dir_kib)
        print(
            f"run={view.run_id} dir={str(view.has_dir).lower()} kib={kib} "
            f"files={len(view.files)} log={str(view.log_bytes is not None).lower()} "
            f"bytes={sum(view.files.values()) + (view.log_bytes or 0)} "
            f"problems={'|'.join(sorted(view.problems)) or 'none'}"
        )
    print(
        f"truncated={str(inventory.truncated).lower()} "
        f"hidden={str(inventory.hidden).lower()} unexpected={inventory.unexpected}"
    )


def storage(
    evidence: Evidence,
    config: dict[str, str],
    release: str | None = None,
    runs: Sequence[str] = (),
    archive: bool = False,
) -> int:
    """Inventory one pinned release and optionally archive explicit runs.

    Args:
        evidence: Redacted evidence sink for fixed SSH/SCP commands.
        config: Validated runner configuration.
        release: Optional explicit pinned build ID; defaults to the deployed build.
        runs: Explicit canonical run UUIDs for inspection, archive, or dry-run.
        archive: Explicit opt-in for copying verified bytes to the local archive.

    Returns:
        ``0`` on a completed inventory/archive, ``2`` when an archive or
        verification check failed, or ``3`` when target identity, transport,
        or a bounded safety check blocks the action.
    """
    try:
        target = _audit(evidence, config)
        pin = _pin(evidence, target, release)
        active = _active_build(evidence, target)
        if not runs and archive:
            raise _Blocked("archive requires an explicit run ID")
        inventory_run = _run_fixed(
            evidence,
            target,
            _inventory_script(pin.release),
            label="storage-inventory",
            release=pin.release,
            timeout=INVENTORY_TIMEOUT_S,
        )
        if inventory_run.code != 0:
            raise _Blocked("target run inventory failed")
        inventory = _parse_inventory(inventory_run.stdout)
        _print_inventory(pin, inventory)
        if not runs:
            return 0

        with _temporary(evidence) as temporary:
            for run_id in dict.fromkeys(runs):
                view = inventory.runs.get(run_id)
                if view is None:
                    raise _Blocked("requested run is not present under the pinned release")
                busy = _busy(evidence, target, pin.release)
                verified: dict[str, tuple[int, str]] | None = None
                if archive:
                    if busy is not False:
                        raise _Blocked("project processes are running; archive refused")
                    status, verified = _archive_run(evidence, target, pin, view, temporary)
                    print(f"archive run={run_id} release={pin.build_id} status={status}")
                _cleanup(
                    evidence, target, pin, view, active, temporary, verified, busy
                )
        return 0
    except _Blocked as exc:
        print(f"target-storage: BLOCKED - {exc}", file=sys.stderr)
        return 3
    except _Failed as exc:
        print(f"target-storage: FAIL - {exc}", file=sys.stderr)
        return 2
    except OSError:
        print(
            "target-storage: BLOCKED - local evidence or filesystem I/O failure",
            file=sys.stderr,
        )
        return 3


__all__ = [
    "BUILD_ID_RE",
    "RUN_ID_RE",
    "Candidate",
    "Inventory",
    "Pin",
    "RunView",
    "storage",
]
