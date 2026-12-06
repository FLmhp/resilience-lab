"""Report assembly, comparison, aggregation and SQLite cache tests (host-only).

Golden event streams come from ``test_metrics.py`` so the report layer is
exercised on the same hand-computed inputs.  The SQLite store is fed the same
NDJSON bytes twice to prove idempotent import and byte-identical recomputation.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

import jsonschema
import pytest
from pydantic import ValidationError

import test_metrics as g
from resiliencelab import contracts as c
from resiliencelab.metrics import MetricsError, compute_metrics
from resiliencelab.report import (
    ReportError,
    aggregate_reports,
    build_report,
    compare_reports,
    hash_evidence,
    report_document,
    report_json,
)
from resiliencelab.store import MAX_RAW_BYTES, RunStore


def _pair() -> tuple[c.Report, c.Report]:
    protected_case = g.load_case("crash-pair-protected")
    unprotected_case = g.load_case("crash-pair-unprotected")
    protected = build_report(
        g.events_for_case(protected_case), g.experiment_for_case(protected_case)
    )
    unprotected = build_report(
        g.events_for_case(unprotected_case), g.experiment_for_case(unprotected_case)
    )
    return protected, unprotected


def test_report_matches_frozen_schema_and_json_round_trip() -> None:
    case = g.load_case("deadline-boundary")
    report = build_report(
        g.events_for_case(case),
        g.experiment_for_case(case),
        evidence=[("events.ndjson", "a" * 64)],
    )
    jsonschema.Draft202012Validator(c.schema_for("report")).validate(
        report_document(report)
    )
    document = json.loads(report_json(report))
    assert document["metrics"]["control.deadline_miss_rate"] == 0.125
    assert document["metrics"]["recovery.duration_ms"] is None
    assert document["evidence"] == [{"path": "events.ndjson", "sha256": "a" * 64}]
    assert report.verdict is c.Verdict.PASS


def test_verdict_is_independent_of_run_state() -> None:
    case = g.load_case("deadline-boundary")
    report = build_report(
        g.events_for_case(case),
        g.experiment_for_case(case),
        state=c.RunState.ABORTED,
    )
    assert report.state is c.RunState.ABORTED
    assert report.verdict is c.Verdict.PASS


def test_build_report_requires_run_start() -> None:
    case = g.load_case("deadline-boundary")
    events = [
        event for event in g.events_for_case(case) if event.kind != "RUN_START"
    ]
    with pytest.raises(ReportError):
        build_report(events, g.experiment_for_case(case))


def test_evidence_paths_are_hashed_relative(tmp_path: Path) -> None:
    root = tmp_path / "run"
    (root / "logs").mkdir(parents=True)
    payload = b"raw evidence\n"
    (root / "logs" / "events.ndjson").write_bytes(payload)
    entries = hash_evidence(root, ["logs/events.ndjson"])
    assert entries[0].path == "logs/events.ndjson"
    assert entries[0].sha256 == hashlib.sha256(payload).hexdigest()

    with pytest.raises(ReportError):
        hash_evidence(root, [tmp_path / "outside.txt"])

    with pytest.raises(ValidationError):
        c.EvidenceFile(path="../escape.ndjson", sha256="a" * 64)


def test_protected_vs_unprotected_comparison() -> None:
    protected, unprotected = _pair()
    comparison = compare_reports(protected, unprotected)
    again = compare_reports(protected, unprotected)
    assert comparison.comparison_id == again.comparison_id
    assert comparison.comparison_hash == again.comparison_hash
    assert len(comparison.comparison_id) == 36
    assert comparison.metrics["control.deadline_miss_rate"].better == "equal"
    valid = comparison.metrics["control.valid_output_rate"]
    assert valid.protected == Decimal(1)
    assert valid.unprotected == Decimal("0.5")
    assert valid.delta == Decimal("-0.5")
    assert valid.better == "protected"
    recovery = comparison.metrics["recovery.duration_ms"]
    assert recovery.protected == Decimal(60)
    assert recovery.unprotected is None
    assert recovery.delta is None
    assert recovery.better == "protected"
    dropped = comparison.metrics["telemetry.required_dropped"]
    assert dropped.better == "equal"

    document = comparison.to_dict()
    assert document["members"]["protected"] == protected.run_id
    assert document["metrics"]["control.valid_output_rate"]["delta"] == "-0.5"
    assert document["verdicts"]["protected"] == "PASS"
    assert document["verdicts"]["unprotected"] == "PASS"

    with pytest.raises(ReportError):
        compare_reports(unprotected, protected)
    with pytest.raises(ReportError):
        compare_reports(protected, protected)


def test_unprotected_assertion_failures_are_advisory() -> None:
    _, unprotected = _pair()
    statuses = {
        assertion.metric.value: assertion.status.value
        for assertion in unprotected.assertions
    }
    assert statuses["control.valid_output_rate"] == "FAIL"
    assert unprotected.verdict is c.Verdict.PASS


def _synthetic_report(
    experiment: c.Experiment,
    run_id: str,
    boot_id: str,
    *,
    miss: str | None,
    valid: str | None,
    recovery: str | None,
    dropped: int | None,
) -> c.Report:
    expected_cycles = experiment.run.duration_ms * 1000 // experiment.run.period_us
    return c.Report(
        schema_version=1,
        run_id=run_id,
        config=experiment,
        config_hash=c.config_hash(experiment),
        mode=experiment.run.mode,
        state=c.RunState.COMPLETED,
        verdict=c.Verdict.PASS,
        environment_id="golden-host",
        boot_id=boot_id,
        window=c.ReportWindow(
            start_us=1_000_000,
            duration_ms=experiment.run.duration_ms,
            warmup_ms=experiment.run.warmup_ms,
            expected_cycles=expected_cycles,
        ),
        metrics=c.ReportMetrics(
            **{
                "control.deadline_miss_rate": None if miss is None else Decimal(miss),
                "control.valid_output_rate": None if valid is None else Decimal(valid),
                "recovery.duration_ms": None if recovery is None else Decimal(recovery),
                "telemetry.required_dropped": dropped,
            }
        ),
        samples=c.ReportSamples(
            completed_cycles=expected_cycles,
            skipped_cycles=0,
            latency_samples=expected_cycles,
        ),
        assertions=[],
        evidence=[],
        verdict_reasons=[],
    )


def test_multi_run_aggregate_uses_median_and_range() -> None:
    case = g.load_case("crash-pair-protected")
    experiment = g.experiment_for_case(case)
    reports = [
        _synthetic_report(
            experiment,
            "10000000-0000-4000-8000-000000000001",
            "20000000-0000-4000-8000-000000000001",
            miss="0.125",
            valid="1",
            recovery="100",
            dropped=0,
        ),
        _synthetic_report(
            experiment,
            "10000000-0000-4000-8000-000000000002",
            "20000000-0000-4000-8000-000000000002",
            miss="0.25",
            valid="0.99",
            recovery=None,
            dropped=2,
        ),
        _synthetic_report(
            experiment,
            "10000000-0000-4000-8000-000000000003",
            "20000000-0000-4000-8000-000000000003",
            miss="0.5",
            valid=None,
            recovery="300",
            dropped=1,
        ),
    ]
    aggregate = aggregate_reports(reports)
    assert aggregate.runs == 3
    assert aggregate.mode is c.Mode.PROTECTED

    miss = aggregate.metrics["control.deadline_miss_rate"]
    assert miss.median == Decimal("0.25")
    assert miss.minimum == Decimal("0.125")
    assert miss.maximum == Decimal("0.5")
    assert miss.n == 3 and miss.missing == 0

    valid = aggregate.metrics["control.valid_output_rate"]
    assert valid.median == Decimal("0.995")  # (1 + 0.99) / 2, never an average of percentiles
    assert valid.minimum == Decimal("0.99")
    assert valid.maximum == Decimal(1)
    assert valid.n == 2 and valid.missing == 1

    recovery = aggregate.metrics["recovery.duration_ms"]
    assert recovery.median == Decimal(200)
    assert recovery.n == 2 and recovery.missing == 1

    dropped = aggregate.metrics["telemetry.required_dropped"]
    assert dropped.median == Decimal(1)
    assert dropped.minimum == Decimal(0)
    assert dropped.maximum == Decimal(2)

    with pytest.raises(ReportError):
        aggregate_reports([reports[0], reports[0]])
    other = _synthetic_report(
        g.experiment_for_case(g.load_case("crash-pair-unprotected")),
        "10000000-0000-4000-8000-000000000004",
        "20000000-0000-4000-8000-000000000004",
        miss="0",
        valid="0.5",
        recovery=None,
        dropped=0,
    )
    with pytest.raises(ReportError):
        aggregate_reports([reports[0], other])


def test_store_import_is_idempotent_and_recomputes_identically(
    tmp_path: Path,
) -> None:
    case = g.load_case("deadline-boundary")
    experiment = g.experiment_for_case(case)
    events = g.events_for_case(case)
    raw = g.wire_events(events)
    run_id = case["run_id"]
    direct = compute_metrics(events, experiment)

    with RunStore(tmp_path / "cache.sqlite") as store:
        first = store.import_run(run_id, raw, experiment)
        assert first.inserted == len(events)
        assert first.duplicates == 0
        assert first.total == len(events)

        second = store.import_run(run_id, raw, experiment)
        assert second.inserted == 0
        assert second.duplicates == len(events)
        assert second.total == len(events)
        assert store.count_events(run_id) == len(events)

        assert store.load_events(run_id) == events
        assert store.recompute_metrics(run_id) == direct

        report = store.build_and_save_report(run_id)
        assert report.metrics.deadline_miss_rate == direct.deadline_miss_rate
        row = store.load_report_row(run_id)
        assert row is not None
        metrics_document = json.loads(row["metrics_json"])
        assert metrics_document["control.deadline_miss_rate"] == "0.125"
        assert metrics_document["recovery.duration_ms"] is None
        run = store.load_run(run_id)
        assert run is not None
        assert run["state"] == "COMPLETED"
        assert run["verdict"] == "PASS"
        assert run["config_hash"] == c.config_hash(experiment)


def test_store_rejects_truncated_and_mismatched_logs(tmp_path: Path) -> None:
    case = g.load_case("deadline-boundary")
    experiment = g.experiment_for_case(case)
    raw = g.wire_events(g.events_for_case(case))
    with RunStore(tmp_path / "cache.sqlite") as store:
        with pytest.raises(MetricsError):
            store.import_run(case["run_id"], raw.rstrip(b"\n"), experiment)
        with pytest.raises(MetricsError):
            store.import_run(
                "99999999-0000-4000-8000-000000000099", raw, experiment
            )
    assert MAX_RAW_BYTES == 50 * 1024 * 1024


def test_store_ignores_duplicate_event_id_and_bounds_frames(tmp_path: Path) -> None:
    case = g.load_case("deadline-boundary")
    experiment = g.experiment_for_case(case)
    raw = g.wire_events(g.events_for_case(case))
    run_id = case["run_id"]
    duplicate_line = raw.splitlines()[3]

    with RunStore(tmp_path / "dup.sqlite") as store:
        result = store.import_run(run_id, raw + duplicate_line + b"\n", experiment)
        assert result.inserted == len(raw.splitlines())
        assert result.duplicates == 1
        assert result.total == len(raw.splitlines())

    oversized = b'{"padding":"' + b"a" * 70_000 + b'"}\n'
    with RunStore(tmp_path / "oversized.sqlite") as store:
        with pytest.raises(MetricsError):
            store.import_run(run_id, oversized, experiment)


def test_store_persists_comparison(tmp_path: Path) -> None:
    protected, unprotected = _pair()
    protected_case = g.load_case("crash-pair-protected")
    unprotected_case = g.load_case("crash-pair-unprotected")
    comparison = compare_reports(protected, unprotected)
    with RunStore(tmp_path / "cache.sqlite") as store:
        store.import_run(
            protected.run_id,
            g.wire_events(g.events_for_case(protected_case)),
            g.experiment_for_case(protected_case),
        )
        store.import_run(
            unprotected.run_id,
            g.wire_events(g.events_for_case(unprotected_case)),
            g.experiment_for_case(unprotected_case),
        )
        store.save_comparison(comparison)
        loaded = store.load_comparison(comparison.comparison_id)
        assert loaded is not None
        assert loaded["comparison_hash"] == comparison.comparison_hash
        assert loaded["metrics"]["control.valid_output_rate"]["delta"] == "-0.5"
        assert store.load_comparison("00000000-0000-0000-0000-000000000000") is None
