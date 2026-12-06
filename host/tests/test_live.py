"""HOST_ONLY tests for live gateway reattachment policy.

The runner is faked here: nothing touches SSH, a QNX guest or a real gateway.
These tests pin how :class:`resiliencelab.live.LiveConnection` reacts to a lost
transport, not how the runner launches one.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from resiliencelab import contracts
from resiliencelab import live
from resiliencelab import orchestrator

_RUN_ID = "11111111-1111-4111-8111-111111111111"
_OTHER_RUN_ID = "22222222-2222-4222-8222-222222222222"


class FakeLiveTargetError(RuntimeError):
    """A runner error carrying the machine-readable code used by the host."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message)
        self.code = code


class FakeClient:
    """The small slice of ``GatewayClient`` used during reconnection."""

    def __init__(
        self,
        *,
        boot_id: str = "boot-1",
        response_run_id: str = _RUN_ID,
        status: contracts.RunState = contracts.RunState.RUNNING,
    ) -> None:
        self.hello = SimpleNamespace(
            boot_id=boot_id, session_id=f"session-{boot_id}"
        )
        self.response_run_id = response_run_id
        self.status = status
        self.status_error: Exception | None = None
        self.status_calls: list[tuple[str, bool]] = []
        self.closed = 0

    def get_status(
        self, run_id: str, *, retry: bool = True
    ) -> SimpleNamespace:
        self.status_calls.append((run_id, retry))
        if self.status_error is not None:
            raise self.status_error
        return SimpleNamespace(run_id=self.response_run_id, status=self.status)

    def close(self) -> None:
        self.closed += 1


class FakeSession:
    """A gateway session whose only relevant resource is its client."""

    def __init__(self, client: FakeClient) -> None:
        self.client = client
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1
        self.client.close()


class FakeRunner:
    """Queue-backed stand-in for ``scripts.rl_target``."""

    LiveTargetError = FakeLiveTargetError

    def __init__(
        self,
        sessions: list[FakeSession],
        *,
        reconnect_error: Exception | None = None,
        reconnect_client: FakeClient | None = None,
    ) -> None:
        self._sessions = list(sessions)
        self._reconnect_error = reconnect_error
        self._reconnect_client = reconnect_client
        self.open_calls = 0
        self.reconnect_calls = 0
        self.killed = 0
        self.space_calls = 0

    def check_live_space(self, evidence: Any, spec: Any) -> dict[str, bool]:
        self.space_calls += 1
        return {"ok": True}

    def open_live_gateway(
        self,
        evidence: Any,
        spec: Any,
        token: str,
        *,
        stage: str = "T08",
        launch_env: dict[str, str] | None = None,
    ) -> FakeSession:
        self.open_calls += 1
        if not self._sessions:
            raise FakeLiveTargetError(
                "TRANSPORT_UNAVAILABLE", "no gateway is available"
            )
        return self._sessions.pop(0)

    def reconnect_live_gateway(
        self,
        evidence: Any,
        spec: Any,
        session: FakeSession,
        token: str,
        *,
        stage: str = "T08",
    ) -> dict[str, Any]:
        self.reconnect_calls += 1
        if self._reconnect_error is not None:
            raise self._reconnect_error
        assert self._reconnect_client is not None
        session.client = self._reconnect_client
        return {"local_port": 1}

    def kill_live_gateway(self, session: FakeSession) -> None:
        self.killed += 1

    def drop_live_tunnel(self, session: FakeSession) -> None:
        return None

    def download_live_events(
        self, evidence: Any, spec: Any, run_id: str, destination: Any, *, stage: str
    ) -> None:
        return None

    def sanitize_live_text(self, text: str, token: str) -> str:
        return text.replace(token, "<redacted-token>")


def _open(runner: FakeRunner) -> tuple[live.LiveBackend, live.LiveConnection]:
    backend = live.LiveBackend(spec=None, evidence=None, runner=runner)
    return backend, backend.open(_RUN_ID)


@pytest.mark.parametrize(
    "status", [contracts.RunState.RUNNING, contracts.RunState.COMPLETED]
)
def test_reconnect_opens_a_fresh_gateway_for_the_original_run(
    status: contracts.RunState,
) -> None:
    initial_client = FakeClient()
    initial = FakeSession(initial_client)
    fresh_client = FakeClient(boot_id="boot-2", status=status)
    fresh = FakeSession(fresh_client)
    runner = FakeRunner(
        [initial, fresh],
        reconnect_error=FakeLiveTargetError(
            "RECONNECT_FAILED", "the local gateway forward could not be restored"
        ),
    )
    backend, connection = _open(runner)
    try:
        detail = connection.reconnect()
        assert connection.client is fresh_client
        assert initial.close_calls == 1
        assert fresh_client.status_calls == [(_RUN_ID, False)]
        assert fresh_client.closed == 0
        assert runner.open_calls == 2
        assert detail["run_id"] == _RUN_ID
        assert detail["boot_id"] == "boot-2"
        assert detail["recovered_from"] == "RECONNECT_FAILED"
        assert backend.health()["state"] == "CONNECTED"
    finally:
        connection.close()


def test_reconnect_uses_the_same_boot_fast_path() -> None:
    initial_client = FakeClient()
    session = FakeSession(initial_client)
    new_client = FakeClient()
    runner = FakeRunner([session], reconnect_client=new_client)
    backend, connection = _open(runner)
    try:
        connection.reconnect()
        assert connection.client is new_client
        assert session.client is new_client
        assert new_client.status_calls == []
        assert runner.reconnect_calls == 1
        assert runner.open_calls == 1
        assert backend.health()["state"] == "CONNECTED"
    finally:
        connection.close()


def test_reconnect_refuses_an_unknown_run() -> None:
    initial_client = FakeClient()
    initial = FakeSession(initial_client)
    fresh_client = FakeClient(boot_id="boot-2")
    fresh = FakeSession(fresh_client)
    runner = FakeRunner(
        [initial, fresh],
        reconnect_error=FakeLiveTargetError("SESSION_CHANGED"),
    )
    backend, connection = _open(runner)
    token = connection._token
    fresh_client.status_error = FakeLiveTargetError(
        "RUN_UNKNOWN", f"run is unknown for token {token}"
    )
    try:
        with pytest.raises(RuntimeError) as info:
            connection.reconnect()
        assert "RUN_UNKNOWN" in str(info.value)
        assert token not in str(info.value)
        assert fresh_client.closed == 1
        assert connection.client is initial_client
        assert backend.health()["state"] == "DISCONNECTED"
        assert backend.health()["last_error"] == "RUN_UNKNOWN"
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("response_run_id", "status"),
    [
        (_OTHER_RUN_ID, contracts.RunState.RUNNING),
        (_RUN_ID, contracts.RunState.QUEUED),
    ],
)
def test_reconnect_refuses_a_wrong_or_inactive_run(
    response_run_id: str, status: contracts.RunState
) -> None:
    initial_client = FakeClient()
    initial = FakeSession(initial_client)
    fresh_client = FakeClient(
        boot_id="boot-2", response_run_id=response_run_id, status=status
    )
    fresh = FakeSession(fresh_client)
    runner = FakeRunner(
        [initial, fresh],
        reconnect_error=FakeLiveTargetError("RECONNECT_FAILED"),
    )
    backend, connection = _open(runner)
    try:
        with pytest.raises(RuntimeError) as info:
            connection.reconnect()
        assert "original run" in str(info.value)
        assert fresh_client.closed == 1
        assert connection.client is initial_client
        assert backend.health()["state"] == "DISCONNECTED"
        assert backend.health()["last_error"] == "RUN_NOT_ACTIVE"
    finally:
        connection.close()


def test_kill_gateway_keeps_the_deliberate_terminal_path() -> None:
    initial_client = FakeClient()
    initial = FakeSession(initial_client)
    runner = FakeRunner([initial])
    backend, connection = _open(runner)
    try:
        connection.kill_gateway()
        assert runner.killed == 1
        with pytest.raises(RuntimeError, match="killed"):
            connection.reconnect()
        assert runner.reconnect_calls == 0
        assert runner.open_calls == 1
        assert backend.health()["state"] == "CONNECTED"
    finally:
        connection.close()


def test_attach_opens_a_gateway_without_new_run_preflight() -> None:
    """Adoption attaches to the existing run without a new-run space check."""
    client = FakeClient()
    session = FakeSession(client)
    runner = FakeRunner([session])
    backend = live.LiveBackend(spec=None, evidence=None, runner=runner)
    connection = backend.attach(_RUN_ID)
    try:
        assert connection.client is client
        assert runner.open_calls == 1
        assert runner.space_calls == 0
        assert backend.health()["state"] == "CONNECTED"
    finally:
        connection.close()


def test_attach_reports_a_missing_gateway_as_unavailable() -> None:
    runner = FakeRunner([])
    backend = live.LiveBackend(spec=None, evidence=None, runner=runner)
    with pytest.raises(orchestrator.TargetUnavailable) as info:
        backend.attach(_RUN_ID)
    assert "TRANSPORT_UNAVAILABLE" in str(info.value)
    assert runner.space_calls == 0
    assert backend.health()["state"] == "DISCONNECTED"
