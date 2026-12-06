"""Optional HAM recovery backend: selection policy and single-owner guard.

The Supervisor is the only default recovery backend.  HAM is an optional,
explicitly requested comparison backend.  These host-side helpers encode the
same on-disk ownership protocol as the QNX ``rl-ham`` tool so that a run
directory can never be owned by two restarting backends at once:

* ``select_backend`` defaults to ``supervisor`` and refuses HAM unless the
  caller explicitly requests it and the guest reports HAM as available;
* ``RunOwnership`` takes an exclusive ``run-owner`` marker inside the run
  directory and refuses a directory that already carries supervisor run
  evidence (``events.ndjson``).

Nothing here starts, stops or attaches to a process.  The QNX side is built
separately as an optional artifact and never enters the release file set.
"""

from __future__ import annotations

import os
from pathlib import Path

__all__ = [
    "BACKENDS",
    "HamBackendError",
    "HamUnavailable",
    "OwnerConflict",
    "RunOwnership",
    "capability_reason",
    "default_backend",
    "select_backend",
]

BACKENDS = ("supervisor", "ham")
OWNER_FILE = "run-owner"
SUPERVISOR_EVIDENCE = "events.ndjson"

HAM_EVIDENCE = (
    "artifacts/baseline/p0-g3/20261206T181053Z-8238f0b9/p1-04-ham-live.json"
)

class HamBackendError(ValueError):
    """The requested recovery backend is not valid for this environment."""


class HamUnavailable(HamBackendError):
    """HAM was requested but is not available on the target."""


class OwnerConflict(HamBackendError):
    """Another recovery backend already owns the run."""


def select_backend(requested: str | None = None, *, ham_available: bool) -> str:
    """Return the recovery backend for one run; Supervisor is the default."""
    if requested in (None, "", "supervisor"):
        return "supervisor"
    if requested == "ham":
        if not ham_available:
            raise HamUnavailable(
                "HAM was requested but is not available on the target; "
                "the Supervisor remains the only recovery backend"
            )
        return "ham"
    raise HamBackendError(f"unknown recovery backend: {requested!r}")


def default_backend() -> str:
    """Return the default recovery backend without requiring HAM."""
    return select_backend(None, ham_available=False)


def capability_reason() -> str:
    """Describe the live HAM result honestly for the capability report."""
    return (
        "optional HAM comparison backend is live-verified in a bounded privileged "
        "session (HAM restarted its probe 604 us after death; the Supervisor "
        "comparison restarted in 103.7 ms including its frozen 100 ms backoff); "
        "HAM requires an operator-granted privileged (root) launch and is not "
        "part of the default matrix, and the Supervisor remains the default "
        f"recovery backend. Evidence: {HAM_EVIDENCE}"
    )


class RunOwnership:
    """Exclusive per-run ownership marker shared with the QNX ``rl-ham`` tool."""

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = Path(run_dir)
        self.path = self.run_dir / OWNER_FILE
        self._owned = False

    def owner(self) -> str | None:
        """Return the backend named in the marker, or ``None`` when absent."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        for line in text.splitlines():
            if line.startswith("backend="):
                value = line.split("=", 1)[1].strip()
                return value if value in BACKENDS else None
        return None

    def acquire(self, backend: str) -> None:
        """Claim the run for one backend; raise if anyone else owns it."""
        if backend not in BACKENDS:
            raise HamBackendError(f"unknown recovery backend: {backend!r}")
        if self._owned:
            raise OwnerConflict(f"this process already owns {self.run_dir}")
        if (self.run_dir / SUPERVISOR_EVIDENCE).exists():
            raise OwnerConflict(
                "the run directory already contains supervisor run evidence"
            )
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError as exc:
            raise OwnerConflict("another recovery backend owns the run") from exc
        try:
            os.write(fd, f"backend={backend}\npid={os.getpid()}\n".encode("ascii"))
        finally:
            os.close(fd)
        self._owned = True

    def release(self) -> None:
        """Remove this process's marker if it still owns the run."""
        if not self._owned:
            return
        self.path.unlink(missing_ok=True)
        self._owned = False

    def __enter__(self) -> "RunOwnership":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.release()
