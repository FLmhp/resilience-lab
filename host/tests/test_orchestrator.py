"""Host-only tests for the T08 single-run state machine and comparisons."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from resiliencelab import contracts as c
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
