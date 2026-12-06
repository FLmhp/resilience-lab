"""Host-only tests for the T08 single-run state machine and comparisons."""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path

import pytest

from resiliencelab import contracts as c
from resiliencelab import gateway
from resiliencelab import orchestrator

from t08_fixtures import FailingBackend, FakeBackend, FakeConnection, make_repository


def _manager(tmp_path: Path, backend, **kwargs):
    return orchestrator.RunManager(
        tmp_path,
        backend,
        scenarios=make_repository(tmp_path),
        **kwargs,
    )


def _wait_terminal(manager, run_id: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        view = manager.get_run(run_id)
        if view["state"] in {state.value for state in c.TERMINAL_STATES}:
            return view
        time.sleep(0.02)
    raise AssertionError("run did not become terminal")


def test_run_completes_with_pass_report(tmp_path: Path) -> None:
    manager = _manager(tmp_path, FakeBackend())
    resolved = manager.scenarios.resolve("fusion-crash", None)
    session = manager.start_run(resolved, async_run=False)
    assert session.state is c.RunState.COMPLETED
    assert session.verdict is c.Verdict.PASS
    assert session.report is not None
    assert session.report.verdict is c.Verdict.PASS
    view = session.snapshot()
    assert view["data_mode"] == "replay"
    assert view["events"]["count"] > 0
    assert view["report"]["available"] is True
    assert session.paths.file("events.ndjson").is_file()
    assert session.paths.file("report.json").is_file()
    assert session.paths.file("report.html").is_file()
    payload = json.loads(session.paths.file("report.json").read_text(encoding="utf-8"))
    assert payload["verdict"] == "PASS"
    assert payload["run_id"] == session.run_id
    html = session.paths.file("report.html").read_text(encoding="utf-8")
    assert "REPLAY" in html or "replay" in html
    assert session.events_sha256 in html


@pytest.mark.parametrize(
    ("loss", "expected", "reason"),
    [
        ("none", c.Verdict.PASS, None),
        ("mismatch", c.Verdict.INVALID, "RAW_EVIDENCE_MISMATCH"),
        ("wrong-attribution", c.Verdict.INVALID, "RECOVERY_FAULT"),
        ("truncated", c.Verdict.INVALID, "RAW_EVIDENCE_TRUNCATED"),
        ("malformed", c.Verdict.INVALID, "RAW_EVIDENCE_INVALID"),
        ("missing", c.Verdict.INVALID, "RAW_EVIDENCE_MISSING"),
    ],
)
def test_live_report_requires_matching_authoritative_ndjson(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    loss: str,
    expected: c.Verdict,
    reason: str | None,
) -> None:
    """A structurally passing stream cannot cover absent or inconsistent raw evidence."""
    class SimulatedLiveBackend(FakeBackend):
        data_mode = "live"

    backend = SimulatedLiveBackend()
    if loss == "wrong-attribution":
        stable = next(event for event in backend._raw if event["kind"] == "RECOVERY_STABLE")
        stable["data"]["fault_id"] = "unrelated-fault"

    def fetch_raw(_connection: FakeConnection, run_id: str, destination: Path) -> Path | None:
        if loss == "missing":
            return None
        raw = b"".join(
            event.model_dump_json().encode("utf-8") + b"\n"
            for event in backend.events_for(run_id)
        )
        if loss == "mismatch":
            raw = raw[: raw.rindex(b"\n", 0, -1) + 1]
        elif loss == "truncated":
            raw = raw[:-1]
        elif loss == "malformed":
            raw += b"{}\n"
        destination.write_bytes(raw)
        return destination

    monkeypatch.setattr(FakeConnection, "fetch_raw", fetch_raw)
    manager = _manager(tmp_path, backend)
    try:
        session = manager.start_run(
            manager.scenarios.resolve("fusion-crash", None), async_run=False
        )
        assert session.state is c.RunState.COMPLETED
        assert session.verdict is expected
        assert session.report is not None
        assert session.report.verdict is expected
        if reason is not None:
            assert any(item.startswith(reason + ":") for item in session.report.verdict_reasons)
    finally:
        manager.close()


def test_cancel_is_aborted_and_never_pass(tmp_path: Path) -> None:
    backend = FakeBackend()
    backend.gate = __import__("threading").Event()
    manager = _manager(tmp_path, backend)
    resolved = manager.scenarios.resolve("fusion-crash", None)
    session = manager.start_run(resolved)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if session.state is c.RunState.RUNNING:
            break
        time.sleep(0.02)
    assert session.state is c.RunState.RUNNING
    first = session.stop()
    second = session.stop()
    assert first == second
    backend.gate.set()
    assert session.join(20)
    assert session.state is c.RunState.ABORTED
    assert session.verdict is not c.Verdict.PASS
    assert any("CANCEL" in reason for reason in session.reasons)
    # Repeated stop after the terminal state is still idempotent.
    assert session.stop()["state"] == c.RunState.ABORTED.value


def test_target_unavailable_rejected_before_run(tmp_path: Path) -> None:
    manager = _manager(tmp_path, FailingBackend())
    resolved = manager.scenarios.resolve("fusion-crash", None)
    with pytest.raises(orchestrator.TargetUnavailable):
        manager.start_run(resolved)
    assert manager.list_runs() == []


def test_run_id_and_path_validation(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    root.mkdir()
    for bad in ("../escape", "NOT-A-UUID", "00000000-0000-0000-0000-00000000000G", ""):
        with pytest.raises(orchestrator.InvalidRequest):
            orchestrator.RunPaths.create(root, bad)
    valid = "11111111-2222-4333-8444-555555555555"
    paths = orchestrator.RunPaths.create(root, valid)
    assert paths.directory == root / valid
    with pytest.raises(orchestrator.InvalidRequest):
        paths.file("../secret")
    with pytest.raises(orchestrator.RunNotFound):
        orchestrator.RunPaths.existing(root, "22222222-2222-4333-8444-555555555555")


def test_replay_reproduces_identical_report_hash(tmp_path: Path) -> None:
    manager = _manager(tmp_path, FakeBackend())
    resolved = manager.scenarios.resolve("fusion-crash", None)
    session = manager.start_run(resolved, async_run=False)
    original = session.report_sha256
    result = orchestrator.replay_run(manager, session.run_id)
    assert result["data_mode"] == "replay"
    assert result["identical"] is True
    assert result["report_sha256"] == original
    assert result["verdict"] == "PASS"
    assert session.paths.file("replay.json").is_file()
    assert session.paths.file("replay.html").read_text(encoding="utf-8").count("replay")


def test_comparison_reports_median_and_range_not_percentile_average(
    tmp_path: Path,
) -> None:
    manager = _manager(tmp_path, FakeBackend())
    resolved = manager.scenarios.resolve("fusion-crash", None)
    job = manager.start_comparison(resolved, rounds=1)
    assert job.done.wait(30)
    assert job.state == "COMPLETED"
    assert job.error is None
    assert job.overall_verdict == "PASS"
    result = job.result
    assert result is not None
    assert len(result["round_rows"]) == 1
    row = result["round_rows"][0]
    assert row["protected"]["verdict"] == "PASS"
    assert row["unprotected"]["verdict"] == "PASS"
    assert row["protected"]["run_id"] != row["unprotected"]["run_id"]
    protected = result["aggregates"]["protected"]["metrics"]
    assert set(protected) == {
        "control.deadline_miss_rate",
        "control.valid_output_rate",
        "recovery.duration_ms",
        "telemetry.required_dropped",
    }
    for entry in protected.values():
        assert set(entry) == {"metric", "median", "min", "max", "n", "missing"}
        assert entry["n"] == 1
    assert result["comparison_hash"]
    assert manager.get_comparison(job.comparison_id)["state"] == "COMPLETED"


def test_replayed_unknown_schema_and_missing_telemetry_are_invalid(
    tmp_path: Path,
) -> None:
    manager = _manager(tmp_path, FakeBackend())
    session = manager.start_run(
        manager.scenarios.resolve("fusion-crash", None), async_run=False
    )
    raw = session.paths.file("events.ndjson").read_bytes()
    documents = [json.loads(line) for line in raw.splitlines() if line]
    unknown = [dict(item) for item in documents]
    unknown[0]["schema_version"] = 2
    unknown_raw = b"\n".join(
        json.dumps(item, sort_keys=True, separators=(",", ":")).encode("utf-8")
        for item in unknown
    ) + b"\n"
    from resiliencelab.evidence import verify_run

    assert verify_run(unknown_raw, session.experiment, "protected").verdict is c.Verdict.INVALID
    missing = [
        item
        for item in documents
        if not (
            item.get("kind") == "SOURCE_SUMMARY"
            and item.get("source_id") == "control"
        )
    ]
    missing_raw = b"\n".join(
        json.dumps(item, sort_keys=True, separators=(",", ":")).encode("utf-8")
        for item in missing
    ) + b"\n"
    assert verify_run(missing_raw, session.experiment, "protected").verdict is c.Verdict.INVALID


def test_comparison_of_stored_runs_needs_no_target_run(tmp_path: Path) -> None:
    manager = _manager(tmp_path, FakeBackend())
    protected = manager.start_run(
        manager.scenarios.resolve("fusion-crash", c.Mode.PROTECTED),
        async_run=False,
    )
    unprotected = manager.start_run(
        manager.scenarios.resolve("fusion-crash", c.Mode.UNPROTECTED),
        async_run=False,
    )
    job = manager.start_comparison_existing([protected.run_id, unprotected.run_id])
    assert job.state == "COMPLETED"
    assert job.overall_verdict == "PASS"
    assert job.done.is_set()
    assert len(job.result["round_rows"]) == 1
    assert job.result["members"]["protected"] == [protected.run_id]


def test_two_submissions_conflict(tmp_path: Path) -> None:
    backend = FakeBackend()
    backend.gate = __import__("threading").Event()
    manager = _manager(tmp_path, backend)
    resolved = manager.scenarios.resolve("fusion-crash", None)
    first = manager.start_run(resolved)
    with pytest.raises(orchestrator.RunBusy):
        manager.start_run(resolved)
    first.stop()
    backend.gate.set()
    assert first.join(20)


class _HostCrash(RuntimeError):
    """Abrupt worker failure used to simulate a host process restart."""


def _event_bytes(event: c.Event) -> bytes:
    return (
        json.dumps(
            event.model_dump(mode="json", by_alias=True),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        + b"\n"
    )


class _AdoptClient:
    """Gateway client for a live run that either crashes or resumes."""

    def __init__(self, backend: "_AdoptBackend", run_id: str) -> None:
        self._backend = backend
        self.run_id = run_id
        self.delivered = 0
        self.closed = 0

    def start_run(self, run_id: str, experiment: c.Experiment, **_kwargs) -> c.AckResponse:
        self._backend.start_calls += 1
        if not self._backend.allow_start:
            raise AssertionError("START_RUN must not be replayed after a restart")
        return c.AckResponse(
            v=1,
            type="ACK",
            request_id=str(uuid.uuid4()),
            run_id=run_id,
            ok=True,
            status=c.RunState.RUNNING,
        )

    def get_events(
        self, run_id: str, *, cursor: int = 0, limit: int = 200, **_kwargs
    ) -> gateway.EventsBatch:
        self._backend.event_calls += 1
        if (
            self._backend.crash_after is not None
            and self._backend.event_calls > self._backend.crash_after
        ):
            raise _HostCrash("simulated host restart")
        self._backend.poll_started.set()
        if self._backend.gate is not None:
            self._backend.gate.wait(15)
        events = self._backend.events_for(run_id)
        start = min(cursor, len(events))
        stop = min(start + self._backend.batch, len(events))
        frames = tuple(
            c.EventFrame(
                v=1,
                type="EVENT",
                request_id=str(uuid.uuid4()),
                run_id=run_id,
                cursor=index + 1,
                event=events[index],
            )
            for index in range(start, stop)
        )
        self.delivered = stop
        return gateway.EventsBatch(
            events=frames,
            next_cursor=stop,
            has_more=stop < len(events),
        )

    def get_status(self, run_id: str, **_kwargs) -> c.AckResponse:
        self._backend.status_calls += 1
        if self._backend.response_status is not None:
            status = self._backend.response_status
        else:
            events = self._backend.events_for(run_id)
            status = (
                c.RunState.COMPLETED
                if self.delivered >= len(events)
                else c.RunState.RUNNING
            )
        return c.AckResponse(
            v=1,
            type="ACK",
            request_id=str(uuid.uuid4()),
            run_id=self._backend.response_run_id or run_id,
            ok=True,
            status=status,
        )

    def stop_run(self, run_id: str, **_kwargs) -> c.AckResponse:
        self._backend.stop_calls += 1
        return self.get_status(run_id)

    def close(self) -> None:
        self.closed += 1

    def stderr_tail(self) -> str:
        return "fixture adoption transport; no token"


class _AdoptConnection:
    """One fake transport for an adoptable live run."""

    def __init__(self, backend: "_AdoptBackend", run_id: str) -> None:
        self._backend = backend
        self.run_id = run_id
        self.client = _AdoptClient(backend, run_id)
        self.closed = 0

    def reconnect(self) -> None:
        self.client = _AdoptClient(self._backend, self.run_id)

    def fetch_raw(self, run_id: str, destination: Path) -> Path:
        events = self._backend.events_for(run_id)
        if self._backend.tamper_raw:
            events = events[:-1]
        elif self._backend.tamper_gap:
            events = events[:10] + events[11:]
        destination.write_bytes(b"".join(_event_bytes(event) for event in events))
        return destination

    def diagnostics(self) -> str:
        return ""

    def close(self) -> None:
        self.closed += 1


class _AdoptBackend:
    """Live-labelled fixture backend with explicit crash and resume behavior."""

    data_mode = "live"
    transport = "fixture-live"
    build_id = "test-build-adopt"
    source_revision = "UNBORN"

    def __init__(
        self,
        *,
        allow_start: bool,
        batch: int = 200,
        crash_after: int | None = None,
        gate: threading.Event | None = None,
        tamper_raw: bool = False,
        tamper_gap: bool = False,
    ) -> None:
        self._source = FakeBackend()
        self.allow_start = allow_start
        self.batch = batch
        self.crash_after = crash_after
        self.gate = gate
        self.tamper_raw = tamper_raw
        self.tamper_gap = tamper_gap
        self.poll_started = threading.Event()
        self.opens = 0
        self.attach_calls = 0
        self.start_calls = 0
        self.stop_calls = 0
        self.status_calls = 0
        self.event_calls = 0
        self.response_run_id: str | None = None
        self.response_status: c.RunState | None = None
        self.connections: list[_AdoptConnection] = []

    def preflight(self) -> None:
        return None

    def open(self, run_id: str) -> _AdoptConnection:
        self.opens += 1
        connection = _AdoptConnection(self, run_id)
        self.connections.append(connection)
        return connection

    def attach(self, run_id: str) -> _AdoptConnection:
        self.attach_calls += 1
        connection = _AdoptConnection(self, run_id)
        self.connections.append(connection)
        return connection

    def events_for(self, run_id: str) -> list[c.Event]:
        return self._source.events_for(run_id)

    def health(self) -> dict:
        return {
            "configured": True,
            "state": "CONNECTED",
            "transport": self.transport,
            "last_error": None,
        }


def _crash_active_live_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, dict, Path]:
    """Leave one RUNNING live run on disk as if the host had just died."""

    def retain_running(
        session: orchestrator.RunSession,
        state: c.RunState,
        code: str,
        message: str,
    ) -> None:
        # A real process death writes no terminal state.  Keep the persisted
        # metadata non-terminal while the simulated worker unwinds.
        session.error_code = None

    backend = _AdoptBackend(allow_start=True, batch=3, crash_after=1)
    with monkeypatch.context() as patch:
        patch.setattr(orchestrator.RunSession, "fail", retain_running)
        manager = _manager(tmp_path, backend)
        try:
            session = manager.start_run(manager.scenarios.resolve("fusion-crash", None))
            assert session.join(10)
        finally:
            manager.close()
    metadata_path = session.paths.file("run.json")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert session.state is c.RunState.RUNNING
    assert metadata["state"] == c.RunState.RUNNING.value
    assert metadata["data_mode"] == "live"
    assert metadata["gateway_cursor"] == 3
    assert session.paths.file("events.live.ndjson").read_bytes().count(b"\n") == 3
    return session.run_id, metadata, session.paths.directory


def test_restart_adopts_active_live_run_without_replaying_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, persisted, directory = _crash_active_live_run(tmp_path, monkeypatch)
    durable = [
        c.parse_event(line)
        for line in (directory / "events.live.ndjson").read_bytes().splitlines()
    ]
    gate = threading.Event()
    backend = _AdoptBackend(allow_start=False, batch=200, gate=gate)
    manager = _manager(tmp_path, backend)
    try:
        session = manager._sessions[run_id]
        assert manager._active is session
        assert session.run_id == run_id
        assert session.state is c.RunState.RUNNING
        assert session.data_mode == "live"
        assert session.created_at == persisted["created_at"]
        assert session.config_source == persisted["config_source"]
        assert c.config_hash(session.experiment) == persisted["config_hash"]
        assert session.gateway_cursor == 3
        assert [event.event_id for event in session.events] == [
            event.event_id for event in durable
        ]
        assert backend.start_calls == 0
        assert backend.attach_calls == 1
        assert backend.opens == 0
        assert backend.stop_calls == 0
        assert backend.poll_started.wait(5)
        restored, _, _ = manager.events_slice(run_id, cursor=0, limit=500)
        assert [item["event"]["event_id"] for item in restored] == [
            event.event_id for event in durable
        ]
        assert manager.get_run(run_id)["state"] == "RUNNING"
        with pytest.raises(orchestrator.RunBusy):
            manager.start_run(manager.scenarios.resolve("fusion-crash", None))
        gate.set()
        assert session.join(20)
        assert session.state is c.RunState.COMPLETED
        assert session.verdict is c.Verdict.PASS
        assert backend.start_calls == 0
        assert backend.stop_calls == 0
        final, next_cursor, has_more = manager.events_slice(
            run_id, cursor=0, limit=500
        )
        assert next_cursor == len(final)
        assert has_more is False
        ids = [item["event"]["event_id"] for item in final]
        assert ids[: len(durable)] == [event.event_id for event in durable]
        assert len(ids) == len(set(ids))
        raw_lines = session.paths.file("events.raw.ndjson").read_bytes().splitlines()
        assert len(final) == len(raw_lines)
        assert session.snapshot()["data_mode"] == "live"
        assert any(
            reason.startswith("HOST_RESTART_ADOPTED:")
            for reason in session.reasons
        )
    finally:
        gate.set()
        manager.close()


@pytest.mark.parametrize("recording", ["sent", "unknown"])
def test_restart_adoption_never_replays_a_persisted_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recording: str
) -> None:
    run_id, _, directory = _crash_active_live_run(tmp_path, monkeypatch)
    metadata_path = directory / "run.json"
    persisted = json.loads(metadata_path.read_text(encoding="utf-8"))
    persisted["stop_requested"] = True
    if recording == "sent":
        persisted["stop_sent"] = True
    else:
        persisted.pop("stop_sent", None)
    metadata_path.write_text(
        json.dumps(persisted, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    gate = threading.Event()
    backend = _AdoptBackend(allow_start=False, batch=200, gate=gate)
    manager = _manager(tmp_path, backend)
    try:
        session = manager._sessions[run_id]
        assert session.stop_requested is True
        assert session.stop_sent is True
        if recording == "unknown":
            assert any(
                reason.startswith("HOST_RESTART_STOP_UNKNOWN:")
                for reason in session.reasons
            )
        assert backend.poll_started.wait(5)
        assert backend.stop_calls == 0
        gate.set()
        assert session.join(20)
        assert backend.stop_calls == 0
        assert backend.start_calls == 0
        assert session.state is c.RunState.COMPLETED
        assert session.verdict is not c.Verdict.PASS
    finally:
        gate.set()
        manager.close()


def test_restart_without_metadata_identity_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, _, directory = _crash_active_live_run(tmp_path, monkeypatch)
    metadata_path = directory / "run.json"
    persisted = json.loads(metadata_path.read_text(encoding="utf-8"))
    del persisted["config_hash"]
    metadata_path.write_text(
        json.dumps(persisted, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    backend = _AdoptBackend(allow_start=False)
    manager = _manager(tmp_path, backend)
    try:
        assert backend.attach_calls == 0
        assert backend.opens == 0
        assert backend.start_calls == 0
        assert manager._active is None
        assert run_id not in manager._sessions
        interrupted = json.loads(metadata_path.read_text(encoding="utf-8"))
        assert interrupted["state"] == c.RunState.ABORTED.value
        assert interrupted["verdict"] == c.Verdict.NOT_EVALUATED.value
        assert interrupted["data_mode"] == "live"
        assert any(
            reason.startswith("HOST_RESTART:")
            for reason in interrupted["reasons"]
        )
        assert manager.get_run(run_id)["state"] == c.RunState.ABORTED.value
    finally:
        manager.close()


def test_restart_repairs_a_torn_live_log_without_losing_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, _, directory = _crash_active_live_run(tmp_path, monkeypatch)
    live_path = directory / "events.live.ndjson"
    confirmed = live_path.read_bytes()
    with live_path.open("ab") as handle:
        handle.write(b'{"run_id":"torn')
    torn_original = live_path.read_bytes()
    gate = threading.Event()
    backend = _AdoptBackend(allow_start=False, batch=200, gate=gate)
    manager = _manager(tmp_path, backend)
    try:
        session = manager._sessions[run_id]
        assert session.gateway_cursor == 0
        preserved = directory / "events.live.torn.1.ndjson"
        assert preserved.read_bytes() == torn_original
        assert live_path.read_bytes() == confirmed
        assert backend.poll_started.wait(5)
        gate.set()
        assert session.join(20)
        assert session.state is c.RunState.COMPLETED
        assert session.verdict is c.Verdict.PASS
        repaired = live_path.read_bytes()
        assert repaired.endswith(b"\n")
        lines = repaired.splitlines()
        live_events = [c.parse_event(line) for line in lines]
        assert len(live_events) == len(session.events)
        assert [event.event_id for event in live_events] == [
            event.event_id for event in session.events
        ]
        assert session.snapshot()["data_mode"] == "live"
    finally:
        gate.set()
        manager.close()


def test_restart_with_wrong_target_identity_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, _, directory = _crash_active_live_run(tmp_path, monkeypatch)
    backend = _AdoptBackend(allow_start=False)
    backend.response_run_id = "22222222-2222-4222-8222-222222222222"
    manager = _manager(tmp_path, backend)
    try:
        assert backend.attach_calls == 1
        assert backend.start_calls == 0
        assert backend.connections[0].closed == 1
        assert manager._active is None
        assert run_id not in manager._sessions
        interrupted = json.loads(
            (directory / "run.json").read_text(encoding="utf-8")
        )
        assert interrupted["state"] == c.RunState.ABORTED.value
        assert interrupted["verdict"] == c.Verdict.NOT_EVALUATED.value
        assert interrupted["data_mode"] == "live"
        assert any(
            reason.startswith("HOST_RESTART:")
            for reason in interrupted["reasons"]
        )
    finally:
        manager.close()


def test_restart_recovers_a_terminal_run_from_verified_raw_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, _, directory = _crash_active_live_run(tmp_path, monkeypatch)
    backend = _AdoptBackend(allow_start=False)
    backend.response_status = c.RunState.COMPLETED
    manager = _manager(tmp_path, backend)
    try:
        session = manager._sessions[run_id]
        assert manager._active is None
        assert session.state is c.RunState.COMPLETED
        assert session.verdict is c.Verdict.PASS
        assert session.data_mode == "live"
        assert backend.attach_calls == 1
        assert backend.start_calls == 0
        assert backend.stop_calls == 0
        persisted = json.loads((directory / "run.json").read_text(encoding="utf-8"))
        assert persisted["state"] == c.RunState.COMPLETED.value
        assert persisted["verdict"] == c.Verdict.PASS.value
        assert (directory / "events.raw.ndjson").is_file()
        assert (directory / "events.ndjson").is_file()
        assert (directory / "report.json").is_file()
        assert (directory / "events.live.ndjson").read_bytes().count(b"\n") == 3
        final, _, _ = manager.events_slice(run_id, cursor=0, limit=500)
        raw_lines = (directory / "events.raw.ndjson").read_bytes().splitlines()
        assert len(final) == len(raw_lines)
        assert any(
            reason.startswith("HOST_RESTART_RECOVERED:")
            for reason in session.reasons
        )
        replayed = orchestrator.replay_run(manager, run_id)
        assert replayed["data_mode"] == "replay"
        assert replayed["identical"] is True
        assert replayed["verdict"] == c.Verdict.PASS.value
    finally:
        manager.close()


@pytest.mark.parametrize("corruption", ["missing-terminal", "sequence-gap"])
def test_restart_terminal_recovery_rejects_corrupt_raw_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, corruption: str
) -> None:
    run_id, _, directory = _crash_active_live_run(tmp_path, monkeypatch)
    backend = _AdoptBackend(
        allow_start=False,
        tamper_raw=corruption == "missing-terminal",
        tamper_gap=corruption == "sequence-gap",
    )
    backend.response_status = c.RunState.COMPLETED
    manager = _manager(tmp_path, backend)
    try:
        assert manager._active is None
        assert run_id not in manager._sessions
        assert backend.start_calls == 0
        assert not (directory / "events.ndjson").exists()
        assert not (directory / "events.raw.ndjson").exists()
        assert not (directory / "events.raw.ndjson.adopting").exists()
        assert not (directory / "report.json").exists()
        interrupted = json.loads((directory / "run.json").read_text(encoding="utf-8"))
        assert interrupted["state"] == c.RunState.ABORTED.value
        assert interrupted["verdict"] == c.Verdict.NOT_EVALUATED.value
        assert any(
            reason.startswith("HOST_RESTART:")
            for reason in interrupted["reasons"]
        )
    finally:
        manager.close()
