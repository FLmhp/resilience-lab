"""Live QNX backend that reuses the pinned SSH runner in ``scripts/``.

The host package deliberately does not reimplement SSH, SCP, host-key pinning
or the gateway handshake.  This bridge imports the existing audited runner
(``scripts/rl_target.py``), prepares one verified deployment and opens a
gateway session over the same local forward used by ``t06-gateway``.

Everything here is live: :attr:`LiveBackend.data_mode` is ``"live"`` and a
failure is reported as unavailable or blocked, never as synthetic success.
"""

from __future__ import annotations

import secrets
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import orchestrator
from .contracts import TERMINAL_STATES, RunState
from .orchestrator import TargetBlocked, TargetUnavailable

__all__ = ["LiveBackend", "UnavailableBackend", "default_backend"]

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS = _REPO_ROOT / "scripts"


def _session_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(4)


def _error_code(exc: BaseException) -> str:
    """Return a bounded error code without exposing exception text."""
    code = getattr(exc, "code", None)
    return code if isinstance(code, str) and code else type(exc).__name__


def _load_scripts() -> dict[str, Any]:
    if str(_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS))
    import rl_build
    import rl_config
    import rl_evidence
    import rl_target

    return {
        "build": rl_build,
        "config": rl_config,
        "evidence": rl_evidence,
        "target": rl_target,
    }


class LiveBackend:
    """One verified live deployment, opened per run over a pinned SSH tunnel."""

    data_mode = "live"
    transport = "ssh-tcp-forward"

    def __init__(
        self,
        spec: Any,
        evidence: Any,
        runner: Any,
        *,
        launch_env: dict[str, str] | None = None,
    ) -> None:
        self._spec = spec
        self._evidence = evidence
        self._runner = runner
        self._launch_env = dict(launch_env) if launch_env else None
        self.build_id = getattr(spec, "build_id", None)
        self.source_revision = getattr(spec, "source_revision", None)
        self._lock = threading.Lock()
        self._active = 0
        self._state = "UNKNOWN"
        self._last_error: str | None = None
        self._last_probe = 0.0

    def preflight(self) -> None:
        """Check guest free space before starting a workload."""
        try:
            info = self._runner.check_live_space(self._evidence, self._spec)
        except self._runner.LiveTargetError as exc:
            if exc.code == "LOW_DISK":
                raise TargetBlocked(str(exc)) from None
            raise TargetUnavailable(f"{exc.code}: {exc}") from None
        except Exception as exc:  # noqa: BLE001
            raise TargetUnavailable(
                f"SPACE_CHECK_FAILED: {type(exc).__name__}"
            ) from None
        if not info.get("ok", False):
            raise TargetBlocked(str(info.get("reason", "guest free space is low")))

    def open(self, run_id: str) -> "LiveConnection":
        """Open one gateway session for a new run."""
        self.preflight()
        return self._open_connection(run_id, stage="T08")

    def attach(self, run_id: str) -> "LiveConnection":
        """Open a gateway session for a run that is already active.

        Adoption must not run the new-run space preflight or replay
        ``START_RUN``; the gateway discovers the original run from its durable
        marker and the orchestrator proves the identity with ``GET_STATUS``.
        """
        return self._open_connection(run_id, stage="T08-attach")

    def _open_connection(self, run_id: str, *, stage: str) -> "LiveConnection":
        """Open one authenticated gateway session and count it as active."""
        token = secrets.token_hex(32)
        try:
            session = self._runner.open_live_gateway(
                self._evidence,
                self._spec,
                token,
                stage=stage,
                launch_env=self._launch_env,
            )
        except self._runner.LiveTargetError as exc:
            self._set_state("DISCONNECTED", exc.code)
            raise TargetUnavailable(f"{exc.code}: {exc}") from None
        with self._lock:
            self._active += 1
        self._set_state("CONNECTED", None)
        return LiveConnection(self, session, token, run_id)

    def _released(self) -> None:
        with self._lock:
            self._active = max(0, self._active - 1)

    def _set_state(self, state: str, error: str | None) -> None:
        with self._lock:
            self._state = state
            self._last_error = error

    def health(self) -> dict[str, Any]:
        """Return a cached connection state, probing only while idle."""
        with self._lock:
            active = self._active
            state = self._state
            last_error = self._last_error
            last_probe = self._last_probe
        if active == 0 and (state == "UNKNOWN" or time.monotonic() - last_probe > 15.0):
            token = secrets.token_hex(32)
            try:
                session = self._runner.open_live_gateway(
                    self._evidence, self._spec, token, stage="T08-health"
                )
                try:
                    session.client.ping()
                finally:
                    session.close()
                state, last_error = "CONNECTED", None
            except Exception as exc:  # noqa: BLE001 - health never raises
                state = "DISCONNECTED"
                last_error = (
                    exc.code if isinstance(exc, self._runner.LiveTargetError) else type(exc).__name__
                )
            with self._lock:
                self._state, self._last_error = state, last_error
                self._last_probe = time.monotonic()
        return {
            "configured": True,
            "state": state,
            "transport": self.transport,
            "last_error": last_error,
            "build_id": self.build_id,
        }

    def diagnostics(self) -> str:
        return ""


class LiveConnection:
    """One authenticated gateway session plus its SSH tunnel/server children."""

    def __init__(
        self, backend: LiveBackend, session: Any, token: str, run_id: str
    ) -> None:
        self._backend = backend
        self._session = session
        self._token = token
        self._run_id = run_id
        self.client = session.client
        self._closed = False
        self._gateway_killed = False

    def reconnect(self) -> None:
        """Restore a dropped transport and resume the original gateway run.

        The cheap same-boot path restarts only the local forward.  When that
        fails because the gateway is gone or was replaced, one fresh pinned
        gateway is opened and admitted only if ``GET_STATUS`` confirms the
        original run as still active.  The gateway reads the run's durable
        marker; no ``START_RUN`` or ``STOP_RUN`` is replayed here.
        """
        if self._gateway_killed:
            raise RuntimeError("the gateway was killed; reconnect is not attempted")
        try:
            detail = self._backend._runner.reconnect_live_gateway(
                self._backend._evidence,
                self._backend._spec,
                self._session,
                self._token,
                stage="T08",
            )
        except Exception as exc:  # noqa: BLE001 - unavailable/changed gateway
            return self._reattach(exc)
        self.client = self._session.client
        self._backend._set_state("CONNECTED", None)
        return detail

    def _reattach(self, failure: Exception) -> dict[str, Any]:
        """Replace an unreachable gateway transport, reusing the original run."""
        runner = self._backend._runner
        try:
            self._session.close()
        except Exception:  # noqa: BLE001 - cleanup must not mask reattachment
            pass
        try:
            session = runner.open_live_gateway(
                self._backend._evidence,
                self._backend._spec,
                self._token,
                stage="T08",
                launch_env=self._backend._launch_env,
            )
        except Exception as exc:  # noqa: BLE001 - fresh gateway unavailable
            code = _error_code(exc)
            self._backend._set_state("DISCONNECTED", code)
            raise RuntimeError(f"gateway reattach failed: {code}") from None
        try:
            status = session.client.get_status(self._run_id, retry=False)
        except Exception as exc:  # noqa: BLE001 - original run not served
            code = _error_code(exc)
            session.close()
            self._backend._set_state("DISCONNECTED", code)
            raise RuntimeError(
                f"original run not available: {code}"
            ) from None
        admitted = (
            status.run_id == self._run_id
            and (
                status.status == RunState.RUNNING
                or status.status in TERMINAL_STATES
            )
        )
        if not admitted:
            session.close()
            self._backend._set_state("DISCONNECTED", "RUN_NOT_ACTIVE")
            raise RuntimeError("gateway did not confirm the original run as active")
        self._session = session
        self.client = session.client
        self._backend._set_state("CONNECTED", None)
        hello = session.client.hello
        return {
            "boot_id": getattr(hello, "boot_id", None),
            "session_id": getattr(hello, "session_id", None),
            "run_id": self._run_id,
            "recovered_from": _error_code(failure),
        }

    def drop_tunnel(self) -> None:
        """Close only the local SSH forward; the guest gateway keeps running."""
        self._backend._runner.drop_live_tunnel(self._session)

    def kill_gateway(self) -> None:
        """Stop the gateway process through its launcher channel.

        A deliberate gateway kill is not a droppable tunnel: the manager must
        terminate the run with ERROR/INVALID instead of silently reconnecting.
        The guest supervisor and Control still finish locally.
        """
        self._gateway_killed = True
        self._backend._runner.kill_live_gateway(self._session)

    def fetch_raw(self, run_id: str, destination: Path) -> Path | None:
        """Download the guest's authoritative NDJSON for this run."""
        return self._backend._runner.download_live_events(
            self._backend._evidence,
            self._backend._spec,
            run_id,
            destination,
            stage="T08",
        )

    def diagnostics(self) -> str:
        text = self.client.stderr_tail()
        return self._backend._runner.sanitize_live_text(text, self._token)

    def close(self) -> None:
        """Close the gateway session, tolerating repeated calls."""
        if self._closed:
            return
        self._closed = True
        try:
            self._session.close()
        finally:
            self._backend._released()


class UnavailableBackend:
    """A backend that reports the live environment as unavailable.

    ``serve`` and ``cli`` still start so the API can answer ``/health`` with
    ``DISCONNECTED`` and ``POST /runs`` with 503; no fixture is ever labelled
    as live.
    """

    data_mode = "live"
    transport = "unavailable"
    build_id = None
    source_revision = None

    def __init__(self, reason: str) -> None:
        self._reason = reason

    def preflight(self) -> None:
        raise TargetUnavailable(f"LIVE_TARGET_UNAVAILABLE: {self._reason}")

    def open(self, run_id: str) -> "orchestrator.TargetConnection":
        raise TargetUnavailable(f"LIVE_TARGET_UNAVAILABLE: {self._reason}")

    def attach(self, run_id: str) -> "orchestrator.TargetConnection":
        raise TargetUnavailable(f"LIVE_TARGET_UNAVAILABLE: {self._reason}")

    def health(self) -> dict[str, Any]:
        return {
            "configured": False,
            "state": "DISCONNECTED",
            "transport": self.transport,
            "last_error": self._reason,
        }


def default_backend(root: Path | None = None) -> Any:
    """Build the live backend from the pinned local configuration."""
    base = Path(root or _REPO_ROOT).resolve()
    try:
        modules = _load_scripts()
        values = modules["config"].load_config(base, {})
        private = tuple(
            values[key]
            for key in ("QNX_SDP_PATH", "QNX_ENV_SCRIPT", "QNX_VM_DIR", "QNX_SSH_USER")
            if values[key]
        )
        evidence = modules["evidence"].Evidence(base, _session_id(), private)
        manifest = modules["build"].load_build(evidence)
        spec = modules["target"].prepare_live_target(evidence, values, manifest)
        return LiveBackend(spec, evidence, modules["target"])
    except Exception as exc:  # noqa: BLE001 - serve must stay available
        return UnavailableBackend(type(exc).__name__)
