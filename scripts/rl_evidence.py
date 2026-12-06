"""Redacted evidence capture for ResilienceLab environment checks.

Every executed command and every derived check is written to a unique,
zero-padded log file below ``artifacts/env/<session>/``.  Logs are UTF-8 with
LF endings and contain no environment dump.  Returned :class:`Run` objects keep
the unredacted streams in memory so callers can parse real output; only the
on-disk evidence is sanitized.
"""

from __future__ import annotations

import json
import locale
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SESSION_RE = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}")
_LOG_NAME_RE = re.compile(r"^(\d{4,})-[^/\\]*\.log$")
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
_SECRET_RE = re.compile(
    r"(?i)\b(pass(?:word|wd)?|secret|token|api[_-]?key|authorization|private[ _-]?key)\b"
    r"(\s*[:=]\s*)(\S.*)$"
)


@dataclass(frozen=True)
class Run:
    """Result of one evidence-captured command.

    Attributes:
        code: Native process exit code, or ``None`` when the command timed out
            or never produced a code.
        stdout: Unredacted standard output, kept in memory for parsing only.
        stderr: Unredacted standard error, kept in memory for parsing only.
        timed_out: Whether the host-side timeout terminated the command.
        path: Log path relative to the project root, using ``/`` separators.
    """

    code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    path: str


def _utc_stamp() -> str:
    """Return the current UTC time in ISO-8601 form with a trailing ``Z``."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _decode(data: bytes) -> str:
    """Decode captured bytes without losing non-ASCII tool output."""
    if not data:
        return ""
    encodings = ["utf-8-sig"]
    preferred = locale.getpreferredencoding(False)
    if preferred:
        encodings.append(preferred)
    encodings.append("cp1252")
    tried: set[str] = set()
    for encoding in encodings:
        key = encoding.lower()
        if key in tried:
            continue
        tried.add(key)
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _slug(value: str) -> str:
    """Convert an arbitrary stage or label into a short filename fragment."""
    slug = _SLUG_RE.sub("-", value.strip().lower()).strip("-_")
    return (slug[:60].rstrip("-_") or "log")


def _next_sequence(log_dir: Path) -> int:
    """Return the next free sequence number for a session log directory."""
    highest = 0
    try:
        with os.scandir(log_dir) as entries:
            for entry in entries:
                match = _LOG_NAME_RE.match(entry.name)
                if match and entry.is_file():
                    highest = max(highest, int(match.group(1)))
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError:
        pass
    return highest + 1


def _normalize_newlines(text: str) -> str:
    """Normalize Windows line endings so parsed and logged text is stable."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _argv_list(value: Sequence[str] | str) -> list[str]:
    """Normalize a command sequence, refusing to iterate a bare string."""
    if isinstance(value, str):
        return [value]
    return [str(item) for item in value]


def _section(text: str) -> str:
    """Ensure a log section ends with exactly one newline before the next marker."""
    if not text:
        return ""
    return text if text.endswith("\n") else text + "\n"


class Evidence:
    """Write redacted, per-session command evidence and derived check records.

    Args:
        root: Absolute project root; log paths are relative to it.
        session: Session identifier matching ``YYYYMMDDTHHMMSSZ-<8 hex>``.
        private: Additional path or value fragments that must never reach a log.

    Example:
        >>> evidence = Evidence(root, "20260101T000000Z-0123abcd", [sdk_path])
        >>> run = evidence.run("E01", "qcc-version", ["qcc", "-V"], timeout=30)
        >>> run.code
    """

    def __init__(self, root: Path, session: str, private: Iterable[str] = ()) -> None:
        """Initialize the evidence directory and redaction rules."""
        self.root = Path(root).resolve()
        if not _SESSION_RE.fullmatch(session):
            raise ValueError("session must match YYYYMMDDTHHMMSSZ-<8 lowercase hex>")
        self.session = session
        self.log_dir = self.root / "artifacts" / "env" / session
        private_values = tuple(str(value) for value in private)
        self._private_values = private_values
        self._path_re, self._path_replacements = self._build_path_redactions(private_values)
        self._next_seq = _next_sequence(self.log_dir)

    def add_private(self, value: str) -> None:
        """Register one additional runtime secret or private path fragment.

        Later logs redact the value case-insensitively, which lets a runner
        register a freshly generated session token before it is ever used.
        """
        text = str(value).strip()
        if not text or text in self._private_values:
            return
        self._private_values = (*self._private_values, text)
        self._path_re, self._path_replacements = self._build_path_redactions(
            self._private_values
        )

    def _build_path_redactions(
        self, private: tuple[str, ...]
    ) -> tuple[re.Pattern[str] | None, dict[str, str]]:
        """Build one case-insensitive path replacement expression."""
        entries: list[tuple[str, str]] = []
        seen: set[str] = set()

        def add(value: str | Path, label: str) -> None:
            raw = str(value).strip().strip('"').strip("'")
            if not raw:
                return
            for variant in (raw, raw.replace("\\", "/"), raw.replace("/", "\\")):
                if len(variant) < 3:
                    continue
                key = variant.casefold()
                if key in seen:
                    continue
                seen.add(key)
                entries.append((variant, label))

        add(self.root, "<project>")
        try:
            home = Path.home()
        except (OSError, RuntimeError):
            home = None
        if home is not None:
            add(home, "<home>")
        for value in private:
            add(value, "<private>")

        if not entries:
            return None, {}
        entries.sort(key=lambda item: len(item[0]), reverse=True)
        pattern = re.compile("|".join(re.escape(item[0]) for item in entries), re.IGNORECASE)
        replacements = {item[0].casefold(): item[1] for item in entries}
        return pattern, replacements

    @staticmethod
    def _mask_ip(match: re.Match[str]) -> str:
        """Redact only text whose four octets are all plausible IPv4 values."""
        octets = match.group(1).split(".")
        try:
            if all(0 <= int(octet) <= 255 for octet in octets):
                return "<redacted-ip>"
        except ValueError:
            pass
        return match.group(1)

    @staticmethod
    def _mask_secrets(text: str) -> str:
        """Mask assignment-like secret lines and private-key material."""
        lines: list[str] = []
        in_private_key = False
        for line in text.splitlines():
            if in_private_key:
                if "-----END" in line:
                    in_private_key = False
                lines.append("<redacted: private key material>")
                continue
            if "PRIVATE KEY-----" in line:
                lines.append("<redacted: private key material>")
                in_private_key = "-----END" not in line
                continue
            lines.append(_SECRET_RE.sub(lambda match: f"{match.group(1)}{match.group(2)}<redacted-secret>", line))
        redacted = "\n".join(lines)
        if text.endswith(("\n", "\r")):
            redacted += "\n"
        return redacted

    def _redact(self, text: str) -> str:
        """Apply path, IPv4, and secret-line redaction to one text block."""
        if not text:
            return text
        if self._path_re is not None:
            text = self._path_re.sub(
                lambda match: self._path_replacements.get(match.group(0).casefold(), "<redacted-path>"),
                text,
            )
        text = _IPV4_RE.sub(self._mask_ip, text)
        return self._mask_secrets(text)

    def run(
        self,
        stage: str,
        label: str,
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        timeout: int = 30,
        command: Sequence[str] | None = None,
        sanitize: Callable[[str, str], tuple[str, str]] | None = None,
    ) -> Run:
        """Execute one command, write redacted evidence, and return its raw result.

        Args:
            stage: Environment stage, for example ``E00`` or ``E01``.
            label: Human-readable check label used in the log filename.
            argv: Executable and arguments passed to the subprocess.
            cwd: Optional working directory; defaults to the caller's cwd.
            env: Optional environment overrides merged over the current process.
            timeout: Host-side timeout in seconds.
            command: Optional argv recorded instead of the executed argv.
            sanitize: Optional ``(stdout, stderr) -> (stdout, stderr)`` transform
                applied before built-in redaction.  Raw streams remain available
                on the returned :class:`Run`.

        Returns:
            The command result with unredacted in-memory streams.
        """
        executed = [str(item) for item in argv]
        recorded = _argv_list(command) if command is not None else list(executed)
        workdir = Path(cwd) if cwd is not None else None
        run_env: dict[str, str] | None = None
        if env is not None:
            run_env = os.environ.copy()
            run_env.update({str(key): str(value) for key, value in env.items()})

        started = time.perf_counter()
        timed_out = False
        code: int | None
        stdout_bytes = b""
        stderr_bytes = b""
        try:
            completed = subprocess.run(
                executed,
                cwd=str(workdir) if workdir is not None else None,
                env=run_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
                shell=False,
            )
            stdout_bytes = completed.stdout or b""
            stderr_bytes = completed.stderr or b""
            code = completed.returncode
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            code = None
            stdout_bytes = exc.stdout or b""
            stderr_bytes = exc.stderr or b""
        except FileNotFoundError:
            code = None
            stderr_bytes = f"executable not found: {executed[0]}".encode("utf-8", errors="replace")
        except OSError as exc:
            code = None
            stderr_bytes = (
                f"failed to start: {type(exc).__name__}: {exc}".encode("utf-8", errors="replace")
            )
        duration = time.perf_counter() - started

        stdout = _normalize_newlines(_decode(stdout_bytes))
        stderr = _normalize_newlines(_decode(stderr_bytes))
        logged_stdout, logged_stderr = sanitize(stdout, stderr) if sanitize is not None else (stdout, stderr)
        path = self._write_log(
            stage=stage,
            label=label,
            command=recorded,
            cwd=workdir,
            code=code,
            stdout=logged_stdout,
            stderr=logged_stderr,
            timed_out=timed_out,
            timeout=timeout,
            duration=duration,
        )
        return Run(code=code, stdout=stdout, stderr=stderr, timed_out=timed_out, path=path)

    def record(
        self,
        stage: str,
        label: str,
        command: str | Sequence[str],
        code: int | None,
        stdout: str = "",
        stderr: str = "",
        *,
        timed_out: bool = False,
    ) -> str:
        """Write one derived or internal record without executing anything.

        Args:
            stage: Environment stage, for example ``E00``.
            label: Human-readable check label used in the log filename.
            command: Command description or argv recorded in the header.
            code: Observed or reported exit code, or ``None`` if not applicable.
            stdout: Standard-output text for the record.
            stderr: Standard-error text for the record.
            timed_out: Whether the described operation timed out.

        Returns:
            Log path relative to the project root.
        """
        return self._write_log(
            stage=stage,
            label=label,
            command=command,
            cwd=None,
            code=code,
            stdout=_normalize_newlines(stdout),
            stderr=_normalize_newlines(stderr),
            timed_out=timed_out,
            timeout=None,
            duration=None,
        )

    def _write_log(
        self,
        *,
        stage: str,
        label: str,
        command: str | Sequence[str],
        cwd: Path | None,
        code: int | None,
        stdout: str,
        stderr: str,
        timed_out: bool,
        timeout: int | None,
        duration: float | None,
    ) -> str:
        """Write one exclusive, zero-padded, redacted log file."""
        command_items = [self._redact(item) for item in _argv_list(command)]
        header = [
            "# ResilienceLab evidence log",
            f"utc: {_utc_stamp()}",
            f"stage: {stage}",
            f"label: {label}",
            f"session: {self.session}",
            f"cwd: {self._redact(str(cwd)) if cwd is not None else '(inherit)'}",
            f"argv_json: {json.dumps(command_items, ensure_ascii=False)}",
            f"timeout_s: {timeout if timeout is not None else 'n/a'}",
            f"duration_s: {duration:.3f}" if duration is not None else "duration_s: n/a",
            f"exit_code: {code if code is not None else 'null'}",
            f"timed_out: {'true' if timed_out else 'false'}",
        ]
        body = (
            "\n".join(header)
            + "\n--- stdout ---\n"
            + _section(self._redact(stdout))
            + "--- stderr ---\n"
            + _section(self._redact(stderr))
        )

        self.log_dir.mkdir(parents=True, exist_ok=True)
        while True:
            sequence = self._next_seq
            self._next_seq += 1
            path = self.log_dir / f"{sequence:04d}-{_slug(stage)}-{_slug(label)}.log"
            try:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            except FileExistsError:
                continue
            break
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(body)
        return os.path.relpath(path, self.root).replace(os.sep, "/")


def write_json(path: Path | str, obj: Any) -> None:
    """Atomically write UTF-8 JSON without a BOM.

    Args:
        path: Destination path; parent directories are created as needed.
        obj: JSON-serializable object to write.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(obj, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, target)
    except BaseException:
        try:
            temporary_path.unlink()
        except OSError:
            pass
        raise


__all__ = ["Evidence", "Run", "write_json"]
