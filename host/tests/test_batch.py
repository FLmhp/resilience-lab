"""HOST_ONLY tests for serial batch suites, thresholds and comparisons."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from resiliencelab import batch, cli, contracts as c, orchestrator

from t08_fixtures import FailingBackend, FakeBackend, make_repository


def _manager(tmp_path: Path, backend: Any | None = None) -> orchestrator.RunManager:
    return orchestrator.RunManager(
        tmp_path,
        backend or FakeBackend(),
        scenarios=make_repository(tmp_path),
    )


def _suite(
    entries: list[dict[str, Any]],
    *,
    name: str = "host-suite",
    baseline: str | None = None,
) -> batch.Suite:
    document: dict[str, Any] = {
        "schema_version": 1,
        "name": name,
        "entries": entries,
    }
    if baseline is not None:
        document["baseline"] = baseline
    return batch.load_suite(yaml.safe_dump(document, sort_keys=False))


def _entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": "crash-protected",
        "scenario_id": "fusion-crash",
        "rounds": 1,
        "expect": "required",
    }
    entry.update(overrides)
    return entry


def _last_result(capsys) -> dict[str, Any]:
    lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("RL_RESULT ")
    ]
    assert lines
    return json.loads(lines[-1][len("RL_RESULT ") :])


def _wait_for(predicate, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not met before the deadline")


def _assert_clean(manager: orchestrator.RunManager, result: dict[str, Any]) -> None:
    assert getattr(manager, "_active", None) is None
    for entry in result["entries"]:
        for item in entry["runs"]:
            if item["run_id"] is not None:
                view = manager.get_run(item["run_id"])
                assert view["state"] in {"COMPLETED", "ABORTED", "ERROR"}


class TrackingBackend(FakeBackend):
    """FakeBackend that records serial open/close overlap and open order."""

    def __init__(self) -> None:
        super().__init__()
        self.active = 0
        self.max_active = 0
        self.opened: list[str] = []
        self._track_lock = threading.Lock()

    def open(self, run_id: str):  # noqa: ANN201 - fixture type
        with self._track_lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.opened.append(run_id)
        connection = super().open(run_id)
        original_close = connection.close

        def close() -> None:
            with self._track_lock:
                self.active -= 1
            original_close()

        connection.close = close
        return connection


def test_suite_runs_strictly_serially_and_aggregates(tmp_path: Path) -> None:
    backend = TrackingBackend()
    manager = _manager(tmp_path, backend)
    suite = _suite(
        [
            _entry(id="crash-a", rounds=2),
            _entry(id="crash-b", rounds=1),
        ]
    )
    try:
        result = batch.run_suite(manager, suite, output_dir=tmp_path / "out")
        assert result["exit_code"] == 0
        assert result["data_mode"] == "replay"
        assert result["verification_scope"] == "HOST_ONLY"
        assert backend.max_active == 1
        assert len(backend.opened) == 3
        run_ids = [
            item["run_id"]
            for entry in result["entries"]
            for item in entry["runs"]
        ]
        assert run_ids == backend.opened
        first, second = result["entries"]
        assert first["verdict"] == "PASS"
        assert first["aggregate"]["rounds"] == 2
        assert first["aggregate"]["metrics"]["control.deadline_miss_rate"]["n"] == 2
        assert second["aggregate"]["rounds"] == 1
        assert result["summary"]["rounds"] == 3
        assert result["summary"]["verdicts"]["PASS"] == 2
        assert (tmp_path / "out" / "batch.json").is_file()
        _assert_clean(manager, result)
    finally:
        manager.close()


def test_threshold_failure_gates_required_exit(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    suite = _suite(
        [
            _entry(
                thresholds={
                    "control.valid_output_rate": {"min": 1.01},
                }
            )
        ]
    )
    try:
        result = batch.run_suite(manager, suite, output_dir=tmp_path / "out")
        entry = result["entries"][0]
        assert entry["verdict"] == "FAIL"
        assert entry["runs"][0]["run_verdict"] == "PASS"
        threshold = entry["runs"][0]["thresholds"][0]
        assert threshold["status"] == "FAIL"
        assert "below min" in threshold["reason"]
        assert result["exit_code"] == 2
        _assert_clean(manager, result)
    finally:
        manager.close()


def test_invalid_rounds_are_retained_in_aggregates(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    suite = _suite(
        [
            _entry(
                mode="unprotected",
                thresholds={"recovery.duration_ms": {"max": 500}},
            )
        ]
    )
    try:
        result = batch.run_suite(manager, suite, output_dir=tmp_path / "out")
        entry = result["entries"][0]
        assert entry["verdict"] == "INVALID"
        assert entry["runs"][0]["run_verdict"] == "PASS"
        assert entry["runs"][0]["thresholds"][0]["status"] == "INVALID"
        # The invalid round's computable metrics still enter the aggregate.
        assert entry["aggregate"]["metrics"]["control.deadline_miss_rate"]["n"] == 1
        assert entry["aggregate"]["metrics"]["recovery.duration_ms"]["n"] == 0
        assert result["summary"]["verdicts"]["INVALID"] == 1
        assert result["exit_code"] == 2
        _assert_clean(manager, result)
    finally:
        manager.close()


def test_blocked_entries_are_recorded_not_skipped(tmp_path: Path) -> None:
    manager = _manager(tmp_path, FailingBackend())
    suite = _suite([_entry(id="one"), _entry(id="two")])
    try:
        result = batch.run_suite(manager, suite, output_dir=tmp_path / "out")
        assert [item["verdict"] for item in result["entries"]] == [
            "BLOCKED",
            "BLOCKED",
        ]
        assert all(item["runs"][0]["run_id"] is None for item in result["entries"])
        assert all(
            item["runs"][0]["error_code"] == "TARGET_UNAVAILABLE"
            for item in result["entries"]
        )
        assert result["exit_code"] == 3
        assert (tmp_path / "out" / "batch.json").is_file()
        _assert_clean(manager, result)
    finally:
        manager.close()


def test_busy_target_blocks_entries_without_stopping_other_run(tmp_path: Path) -> None:
    backend = FakeBackend()
    backend.gate = threading.Event()
    manager = _manager(tmp_path, backend)
    try:
        other = manager.start_run(
            manager.scenarios.resolve("fusion-crash", None), async_run=True
        )
        _wait_for(lambda: backend.opens > 0)
        result = batch.run_suite(
            manager,
            _suite([_entry()]),
            output_dir=tmp_path / "out",
        )
        assert result["entries"][0]["verdict"] == "BLOCKED"
        assert result["entries"][0]["runs"][0]["error_code"] == "RUN_ACTIVE"
        assert result["exit_code"] == 3
        # The unrelated run still owns the slot until it is released.
        assert manager._active is other
        assert not other.terminal
        backend.gate.set()
        assert other.join(20.0)
        assert other.state is c.RunState.COMPLETED
    finally:
        backend.gate.set()
        manager.close()


def test_cancel_event_stops_active_run_and_records_remaining(tmp_path: Path) -> None:
    backend = FakeBackend()
    backend.gate = threading.Event()
    manager = _manager(tmp_path, backend)
    cancel = threading.Event()
    suite = _suite([_entry(id="active"), _entry(id="remaining")])
    results: list[dict[str, Any]] = []

    def worker() -> None:
        results.append(
            batch.run_suite(
                manager,
                suite,
                output_dir=tmp_path / "out",
                cancel_event=cancel,
            )
        )

    try:
        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        _wait_for(lambda: backend.opens > 0)
        cancel.set()
        backend.gate.set()
        thread.join(timeout=30.0)
        assert not thread.is_alive()
        result = results[0]
        assert result["cancelled"] is True
        assert result["exit_code"] == 130
        assert result["cancel_reason"] == "cancellation requested"
        by_id = {item["entry_id"]: item for item in result["entries"]}
        assert by_id["active"]["verdict"] == "CANCELLED"
        assert by_id["active"]["runs"][0]["cancelled_by_batch"] is True
        assert by_id["remaining"]["verdict"] == "CANCELLED"
        assert by_id["remaining"]["runs"][0]["run_id"] is None
        _assert_clean(manager, result)
        # Cleanup released the single target slot for a later run.
        later = manager.start_run(
            manager.scenarios.resolve("fusion-crash", None), async_run=False
        )
        assert later.state is c.RunState.COMPLETED
    finally:
        backend.gate.set()
        manager.close()


def test_advisory_and_expected_negative_never_gate_exit(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    suite = _suite(
        [
            _entry(
                id="advisory",
                expect="advisory",
                thresholds={"min_valid_output_rate": 1.01},
            ),
            _entry(
                id="negative",
                expect="expected_negative",
                mode="unprotected",
                thresholds={"recovery.duration_ms": {"max": 500}},
            ),
        ]
    )
    try:
        result = batch.run_suite(manager, suite, output_dir=tmp_path / "out")
        by_id = {item["entry_id"]: item for item in result["entries"]}
        assert by_id["advisory"]["verdict"] == "FAIL"
        assert by_id["advisory"]["gating"] is False
        assert by_id["negative"]["verdict"] == "INVALID"
        assert by_id["negative"]["expectation_met"] is True
        assert by_id["negative"]["gating"] is False
        assert result["exit_code"] == 0
        _assert_clean(manager, result)
    finally:
        manager.close()


def test_baseline_comparison_and_data_mode_separation(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    suite = _suite([_entry(thresholds={"control.deadline_miss_rate": {"max": 0.01}})])
    try:
        batch.run_suite(manager, suite, output_dir=tmp_path / "first")
        first_path = tmp_path / "first" / "batch.json"
        second = batch.run_suite(
            manager,
            suite,
            output_dir=tmp_path / "second",
            baseline=first_path,
        )
        baseline = second["baseline"]
        assert baseline["comparable"] is True
        assert baseline["reason"] is None
        assert baseline["summary"]["verdict_changes"] == []
        assert baseline["entries"][0]["metrics"]["control.deadline_miss_rate"][
            "delta"
        ]["mean"] == "0"

        comparison = batch.compare_batch_files(
            first_path, tmp_path / "second" / "batch.json"
        )
        assert comparison["comparable"] is True
        assert comparison["exit_code"] == 0

        tampered = json.loads(first_path.read_text(encoding="utf-8"))
        tampered["data_mode"] = "fake"
        tampered_path = tmp_path / "tampered.json"
        tampered_path.write_text(
            json.dumps(tampered, sort_keys=True), encoding="utf-8"
        )
        mismatch = batch.compare_batch_results(
            tampered, json.loads(first_path.read_text(encoding="utf-8"))
        )
        assert mismatch["comparable"] is False
        assert mismatch["reason"] == "DATA_MODE_MISMATCH"
        assert mismatch["exit_code"] == 2
        assert mismatch["entries"] == []
        _assert_clean(manager, second)
    finally:
        manager.close()


def test_fake_data_mode_is_recorded_without_conflation(tmp_path: Path) -> None:
    class FakeModeBackend(FakeBackend):
        data_mode = "fake"

    manager = _manager(tmp_path, FakeModeBackend())
    suite = _suite([_entry()])
    try:
        result = batch.run_suite(manager, suite, output_dir=tmp_path / "out")
        assert result["data_mode"] == "fake"
        assert result["host_only"] is True
        assert result["verification_scope"] == "HOST_ONLY"
        assert result["entries"][0]["runs"][0]["data_mode"] == "fake"
        replay = {
            "schema_version": 1,
            "kind": "batch-result",
            "data_mode": "replay",
            "entries": [],
        }
        comparison = batch.compare_batch_results(replay, result)
        assert comparison["comparable"] is False
        assert comparison["data_mode"] == {
            "baseline": "replay",
            "current": "fake",
        }
        _assert_clean(manager, result)
    finally:
        manager.close()


def test_cli_batch_suite_and_compare(tmp_path: Path, capsys) -> None:
    suite = _suite([_entry()])
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "name": suite.name,
                "entries": [_entry()],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    backend = FakeBackend()
    manager = _manager(tmp_path, backend)
    try:
        output = tmp_path / "cli-out"
        code = cli.main(
            [
                "batch",
                "--suite",
                str(suite_path),
                "--output",
                str(output),
                "--backend",
                "replay",
            ],
            root=tmp_path,
            backend=backend,
            scenarios=make_repository(tmp_path),
        )
        assert code == 0
        summary = _last_result(capsys)
        assert summary["action"] == "batch"
        assert summary["data_mode"] == "replay"
        assert summary["verification_scope"] == "HOST_ONLY"
        assert summary["path"] == "cli-out/batch.json"
        assert (output / "batch.json").is_file()

        second = tmp_path / "cli-out-2"
        code = cli.main(
            ["batch", "--suite", str(suite_path), "--output", str(second)],
            root=tmp_path,
            backend=backend,
            scenarios=make_repository(tmp_path),
        )
        assert code == 0

        code = cli.main(
            [
                "batch",
                "--compare",
                str(output / "batch.json"),
                str(second / "batch.json"),
                "--output",
                str(tmp_path / "comparison-out"),
                "--name",
                "comparison.json",
            ],
            root=tmp_path,
            backend=backend,
            scenarios=make_repository(tmp_path),
        )
        assert code == 0
        summary = _last_result(capsys)
        assert summary["mode"] == "compare"
        assert summary["comparable"] is True
        assert (
            tmp_path / "comparison-out" / "comparison.json"
        ).is_file()

        mismatch = cli.main(
            ["batch", "--suite", str(suite_path), "--output", str(output),
             "--backend", "fake"],
            root=tmp_path,
            backend=backend,
            scenarios=make_repository(tmp_path),
        )
        assert mismatch == 64
    finally:
        backend.gate.set() if backend.gate else None
        manager.close()


def test_module_entrypoint_batch_help() -> None:
    host_root = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [sys.executable, "-m", "resiliencelab", "batch", "--help"],
        cwd=host_root,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0
    assert "--suite" in completed.stdout
    assert "--compare" in completed.stdout


@pytest.mark.parametrize(
    "document",
    [
        {"schema_version": 2, "name": "bad", "entries": [{"scenario_id": "x"}]},
        {"schema_version": 1, "name": "bad", "entries": []},
        {
            "schema_version": 1,
            "name": "bad",
            "entries": [{"scenario_id": "x", "experiment": "experiments/x.yaml"}],
        },
        {
            "schema_version": 1,
            "name": "bad",
            "entries": [{"scenario_id": "x", "rounds": 0}],
        },
        {
            "schema_version": 1,
            "name": "bad",
            "entries": [{"scenario_id": "x", "unknown": True}],
        },
        {
            "schema_version": 1,
            "name": "bad",
            "entries": [
                {"scenario_id": "x", "thresholds": {"unknown.metric": {"max": 1}}}
            ],
        },
        {
            "schema_version": 1,
            "name": "bad",
            "entries": [
                {"scenario_id": "x", "thresholds": {"control.valid_output_rate": {}}}
            ],
        },
        {
            "schema_version": 1,
            "name": "bad",
            "entries": [{"scenario_id": "x", "expect": "sometimes"}],
        },
        {
            "schema_version": 1,
            "name": "bad",
            "entries": [
                {"scenario_id": "x", "overrides": {"run": {"mode": "unprotected"}}}
            ],
        },
    ],
)
def test_suite_validation_rejects_bad_documents(document: dict[str, Any]) -> None:
    with pytest.raises(batch.BatchError):
        batch.load_suite(yaml.safe_dump(document))


def test_threshold_shorthand_aliases_map_to_report_metrics() -> None:
    suite = _suite(
        [
            _entry(
                thresholds={
                    "max_recovery_ms": 500,
                    "min_valid_output_rate": 0.99,
                    "max_deadline_miss_rate": 0.01,
                }
            )
        ]
    )
    thresholds = {
        item.metric.value: item for item in suite.entries[0].thresholds
    }
    assert thresholds[c.Metric.RECOVERY_DURATION_MS.value].maximum == 500
    assert (
        thresholds[c.Metric.VALID_OUTPUT_RATE.value].minimum
        == Decimal("0.99")
    )
    with pytest.raises(batch.BatchError):
        _suite(
            [
                _entry(
                    thresholds={
                        "max_recovery_ms": 500,
                        "recovery.duration_ms": {"max": 600},
                    }
                )
            ]
        )


def test_suite_rejects_duplicate_keys() -> None:
    raw = "schema_version: 1\nname: a\nname: b\nentries:\n  - scenario_id: x\n"
    with pytest.raises(batch.BatchError):
        batch.load_suite(raw)


def test_overrides_apply_inside_experiment_schema(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    try:
        suite = _suite([_entry(overrides={"seed": 43})])
        planned = batch._plan_entry(manager.scenarios, suite.entries[0])
        baseline = manager.scenarios.get("fusion-crash")
        assert planned.experiment.seed == 43
        assert c.config_hash(planned.experiment) != baseline.config_hash

        bad = _suite([_entry(overrides={"run": {"duration_ms": 50}})])
        with pytest.raises(batch.BatchError):
            batch.run_suite(manager, bad, output_dir=tmp_path / "bad")
    finally:
        manager.close()


def test_sample_suite_references_only_allowlisted_experiments() -> None:
    root = Path(__file__).resolve().parents[2]
    suite = batch.load_suite_file(root / "experiments" / "suites" / "p0-regression.yaml")
    assert suite.name == "p0-regression"
    repository = orchestrator.ScenarioRepository(root)
    for entry in suite.entries:
        scenario = batch._scenario_for_source(
            repository, entry.scenario_id, entry.experiment_path
        )
        assert scenario.source_path in {
            "experiments/baseline.yaml",
            "experiments/fusion-crash.yaml",
            "experiments/fusion-delay.yaml",
        }
        assert entry.expect in {"required", "advisory", "expected_negative"}
