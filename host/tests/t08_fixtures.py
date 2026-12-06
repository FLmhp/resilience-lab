"""Host-only test doubles for T08 orchestration and API tests.

The backend below replays synthetic, contract-valid events and labels itself
``data_mode = "replay"``.  It is never used by production code and its output
must never be presented as live QNX evidence.
"""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any

from resiliencelab import contracts as c
from resiliencelab import gateway, orchestrator
from resiliencelab.orchestrator import Scenario

import t04_fixtures


def _clone(raw_events: list[dict[str, Any]], run_id: str) -> list[c.Event]:
    cloned: list[c.Event] = []
    for raw in raw_events:
        document = dict(raw)
        document["run_id"] = run_id
        document["event_id"] = (
            f"{run_id}/{document['source_id']}/{document['generation']}/"
            f"{document['seq']}"
        )
        cloned.append(c.parse_event(json.dumps(document).encode("utf-8")))
    return cloned


def _request_id() -> str:
    return str(uuid.uuid4())


class FakeClient:
    """Minimal gateway client that replays pre-built events in batches."""

    def __init__(
        self,
        backend: "FakeBackend",
        run_id: str,
        events: list[c.Event],
        *,
        failure_after: int | None = None,
        mode: str = "protected",
        gate: "threading.Event | None" = None,
    ) -> None:
        self._backend = backend
        self.gate = gate
        self.run_id = run_id
        self.events = events
        self.mode = mode
        self.failure_after = failure_after
        self.delivered = 0
        self.calls = 0
        self.stopped = False
        self.closed = False
        self.hello = c.HelloAck(
            v=1,
            type="HELLO_ACK",
            request_id=_request_id(),
            boot_id="11111111-2222-4333-8444-555555555555",
            session_id=_request_id(),
            qnx_version="QNX 8.0.0",
            capabilities=["events"],
        )

    def start_run(self, run_id: str, experiment: c.Experiment, **_kwargs: Any) -> c.AckResponse:
        assert run_id == self.run_id
        self.mode = experiment.run.mode.value
        self.events = self._backend.events_for(run_id, self.mode)
        self.delivered = 0
        self.calls = 0
        return c.AckResponse(
            v=1,
            type="ACK",
            request_id=_request_id(),
            run_id=run_id,
            ok=True,
            status=c.RunState.RUNNING,
        )

    def get_events(
        self, run_id: str, *, cursor: int = 0, limit: int = 200, **_kwargs: Any
    ) -> gateway.EventsBatch:
        self.calls += 1
        if self.gate is not None:
            self.gate.wait(10.0)
        if self.failure_after is not None and self.calls > self.failure_after:
            raise gateway.GatewayConnectionLost("simulated link drop")
        frames: list[c.EventFrame] = []
        index = cursor
        while index < len(self.events) and len(frames) < limit:
            frames.append(
                c.EventFrame(
                    v=1,
                    type="EVENT",
                    request_id=_request_id(),
                    run_id=run_id,
                    cursor=index + 1,
                    event=self.events[index],
                )
            )
            index += 1
        self.delivered = index
        has_more = index < len(self.events) and not self.stopped
        return gateway.EventsBatch(
            events=tuple(frames), next_cursor=index, has_more=has_more
        )

    def get_status(self, run_id: str, **_kwargs: Any) -> c.AckResponse:
        status = (
            c.RunState.ABORTED
            if self.stopped
            else c.RunState.COMPLETED
            if self.delivered >= len(self.events)
            else c.RunState.RUNNING
        )
        return c.AckResponse(
            v=1,
            type="ACK",
            request_id=_request_id(),
            run_id=run_id,
            ok=True,
            status=status,
        )

    def stop_run(self, run_id: str, **_kwargs: Any) -> c.AckResponse:
        self.stopped = True
        return self.get_status(run_id)

    def close(self) -> None:
        self.closed = True

    def stderr_tail(self) -> str:
        return "fixture transport; no token"


class FakeConnection:
    """One fake target link with optional forced loss on the first client."""

    def __init__(self, backend: FakeBackend, run_id: str, *, loss: bool = False) -> None:
        self._backend = backend
        self.run_id = run_id
        self.client = FakeClient(
            backend,
            run_id,
            backend.events_for(run_id),
            failure_after=2 if loss else None,
            gate=self._backend.gate,
        )
        self.dropped = False
        self.closed = False

    def reconnect(self) -> None:
        self.dropped = True
        self.client = FakeClient(
            self._backend,
            self.run_id,
            self._backend.events_for(self.run_id, self.client.mode),
            mode=self.client.mode,
            gate=self._backend.gate,
        )

    def fetch_raw(self, run_id: str, destination: Path) -> Path | None:
        return None

    def diagnostics(self) -> str:
        return ""

    def close(self) -> None:
        self.closed = True
        self.client.close()


class FakeBackend:
    """Deterministic replay backend used only by host tests."""

    data_mode = "replay"
    transport = "fixture"
    build_id = "test-build-00000000"
    source_revision = "UNBORN"

    def __init__(self, *, mode: str = "protected", lose_once: bool = False) -> None:
        self.mode = mode
        self.lose_once = lose_once
        self.gate: threading.Event | None = None
        self.opens = 0
        self._opened = False
        self._events: dict[tuple[str, str], list[c.Event]] = {}
        self._lock = __import__("threading").Lock()
        if mode == "unprotected":
            self._raw = t04_fixtures.unprotected_events(t04_fixtures.experiment("unprotected"))
        else:
            self._raw = t04_fixtures.protected_events(t04_fixtures.experiment("protected"))

    def preflight(self) -> None:
        return None

    def events_for(self, run_id: str, mode: str | None = None) -> list[c.Event]:
        key = (run_id, mode or self.mode)
        with self._lock:
            if key not in self._events:
                raw = (
                    t04_fixtures.unprotected_events(
                        t04_fixtures.experiment("unprotected")
                    )
                    if mode == "unprotected"
                    else self._raw
                )
                self._events[key] = _clone(raw, run_id)
            return self._events[key]

    def open(self, run_id: str) -> FakeConnection:
        with self._lock:
            self.opens += 1
            first = not self._opened
            self._opened = True
        return FakeConnection(self, run_id, loss=self.lose_once and first)

    def health(self) -> dict[str, Any]:
        return {
            "configured": True,
            "state": "CONNECTED",
            "transport": self.transport,
            "last_error": None,
        }


class FailingBackend:
    """Backend whose target is unreachable for 503 tests."""

    data_mode = "live"
    transport = "unavailable"
    build_id = None
    source_revision = None

    def preflight(self) -> None:
        raise orchestrator.TargetUnavailable("simulated target is down")

    def open(self, run_id: str) -> FakeConnection:
        raise orchestrator.TargetUnavailable("simulated target is down")

    def health(self) -> dict[str, Any]:
        return {
            "configured": True,
            "state": "DISCONNECTED",
            "transport": self.transport,
            "last_error": "simulated",
        }


def make_repository(root: Path) -> orchestrator.ScenarioRepository:
    """Return one allowlisted fixture scenario with deterministic bytes."""
    protected = t04_fixtures.experiment("protected")
    unprotected = t04_fixtures.experiment("unprotected")
    return orchestrator.ScenarioRepository(
        root,
        scenarios={
            "fusion-crash": Scenario(
                scenario_id="fusion-crash",
                experiment=protected,
                source_path="experiments/fusion-crash.yaml",
                raw_config=json.dumps(
                    protected.model_dump(mode="json"), sort_keys=True
                ).encode("utf-8"),
            ),
            "fusion-delay": Scenario(
                scenario_id="fusion-delay",
                experiment=protected,
                source_path="experiments/fusion-delay.yaml",
                raw_config=json.dumps(
                    protected.model_dump(mode="json"), sort_keys=True
                ).encode("utf-8"),
            ),
            "baseline": Scenario(
                scenario_id="baseline",
                experiment=unprotected,
                source_path="experiments/baseline.yaml",
                raw_config=json.dumps(
                    unprotected.model_dump(mode="json"), sort_keys=True
                ).encode("utf-8"),
            ),
        },
    )
