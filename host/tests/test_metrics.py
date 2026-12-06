"""Hand-computed golden tests for plan §5.1 metric computation.

The golden JSON files store only event inputs and expectations; the arithmetic
is documented in ``golden/README.md``.  Contract-valid envelopes are built
from each ``events`` block and passed through the frozen parser so the test
uses the same models as production code.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from resiliencelab import contracts as c
from resiliencelab.metrics import (
    Metrics,
    compute_metrics,
    decimal_text,
    evaluate_assertions,
    nearest_rank,
)
from resiliencelab.report import build_report

GOLDEN = Path(__file__).resolve().parent / "golden"
ROOT = Path(__file__).resolve().parents[2]
EXPERIMENT_PATH = ROOT / "experiments" / "fusion-crash.yaml"


def load_case(name: str) -> dict[str, Any]:
    return json.loads((GOLDEN / f"{name}.json").read_text(encoding="utf-8"))


def _decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise TypeError("boolean is not an assertion value")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, str):
        return Decimal(value)
    raise TypeError(f"unsupported assertion value {value!r}")


def experiment_for_case(case: dict[str, Any]) -> c.Experiment:
    if "derive_from" in case:
        parent = experiment_for_case(load_case(case["derive_from"]))
        return c.unprotected_comparison(parent)
    spec = case["experiment"]
    mode = spec.get("mode", "protected")
    fault = spec.get("fault")
    recovery = spec.get("recovery")
    if recovery is None:
        recovery = (
            {"restart": True, "max_restarts": 3, "backoff_ms": 100, "stable_cycles": 3}
            if fault is not None
            else {"restart": False, "max_restarts": 0, "backoff_ms": 100, "stable_cycles": 3}
        )
    assertions = [
        {
            "metric": assertion["metric"],
            "op": assertion["op"],
            "value": _decimal(assertion["value"]),
        }
        for assertion in spec["assertions"]
    ]
    return c.Experiment(
        schema_version=1,
        name=spec["name"],
        workload="virtual_sdv",
        seed=42,
        run={
            "duration_ms": spec["duration_ms"],
            "warmup_ms": spec["warmup_ms"],
            "period_us": 10000,
            "deadline_us": 10000,
            "mode": mode,
            "ipc_timeout_us": 3000 if mode == "protected" else 30000,
            "max_sample_age_us": 60000,
        },
        fault=fault,
        recovery=recovery,
        assertions=assertions,
    )


class _Builder:
    def __init__(self, run_id: str, boot_id: str) -> None:
        self.run_id = run_id
        self.boot_id = boot_id
        self.sequences: dict[tuple[str, int], int] = defaultdict(int)
        self.documents: list[tuple[int, str, int, int, dict[str, Any]]] = []

    def next_seq(self, source: str, generation: int) -> int:
        return self.sequences[(source, generation)] + 1

    def add(
        self,
        source: str,
        generation: int,
        mono_us: int,
        kind: str,
        data: dict[str, Any],
        severity: str = "INFO",
    ) -> None:
        self.sequences[(source, generation)] += 1
        sequence = self.sequences[(source, generation)]
        document = {
            "schema_version": 1,
            "event_id": f"{self.run_id}/{source}/{generation}/{sequence}",
            "run_id": self.run_id,
            "target_boot_id": self.boot_id,
            "source_id": source,
            "generation": generation,
            "seq": sequence,
            "mono_us": mono_us,
            "kind": kind,
            "severity": severity,
            "data": data,
        }
        self.documents.append((mono_us, source, generation, sequence, document))


def events_for_case(case: dict[str, Any]) -> list[c.Event]:
    experiment = experiment_for_case(case)
    start = case["start_us"]
    builder = _Builder(case["run_id"], case["boot_id"])
    run = experiment.run
    duration_us = run.duration_ms * 1000
    events = case["events"]

    builder.add(
        "supervisor",
        1,
        start,
        "RUN_START",
        {
            "config_hash": c.config_hash(experiment),
            "mode": run.mode.value,
            "start_us": start,
            "duration_us": duration_us,
            "expected_sources": ["supervisor", "control", "fusion"],
            "environment_id": "golden-host",
        },
    )

    fault = experiment.fault
    applied_offset = events.get("fault_applied_offset_us")
    if applied_offset is not None:
        assert fault is not None
        applied = start + applied_offset
        builder.add(
            "supervisor",
            1,
            applied,
            "FAULT_APPLIED",
            {
                "fault_id": fault.id,
                "type": fault.type,
                "target": fault.target,
                "reason": "applied",
                "actual_time_us": applied,
            },
        )

    if events.get("fallback_enter_offset_us") is not None:
        offset = events["fallback_enter_offset_us"]
        builder.add(
            "control",
            1,
            start + offset,
            "FALLBACK_ENTER",
            {
                "reason": "ipc_timeout",
                "service": "control",
                "cycle_index": offset // run.period_us,
            },
        )

    if events.get("process_exited_offset_us") is not None:
        offset = events["process_exited_offset_us"]
        builder.add(
            "supervisor",
            1,
            start + offset,
            "PROCESS_EXITED",
            {
                "service": events.get("process_exited_service", "fusion"),
                "generation": 1,
                "pid": 100,
                "exit_status": 9,
            },
        )

    if events.get("recovery_stable_offset_us") is not None:
        offset = events["recovery_stable_offset_us"]
        builder.add(
            "supervisor",
            1,
            start + offset,
            "RECOVERY_STABLE",
            {"service": "fusion", "generation": 2, "reason": "stable_cycles_3"},
        )

    for cycle in events["cycles"]:
        release = start + cycle["release_offset_us"]
        finish = release + cycle["finish_offset_us"]
        data: dict[str, Any] = {
            "cycle_index": cycle["index"],
            "release_us": release,
            "start_us": release + cycle.get("start_offset_us", 500),
            "finish_us": finish,
            "deadline_us": release + run.deadline_us,
            "output_mode": cycle["mode"],
            "output_valid": cycle["valid"],
        }
        if cycle["mode"] == "DEGRADED":
            data["speed_mm_s"] = 0
        elif cycle["mode"] == "NORMAL":
            data["speed_mm_s"] = 8000
        builder.add("control", 1, finish, "CONTROL_CYCLE", dict(data))
        if cycle.get("duplicate"):
            builder.add("control", 1, finish, "CONTROL_CYCLE", dict(data))
        if cycle.get("conflict_finish_offset_us") is not None:
            conflict_finish = release + cycle["conflict_finish_offset_us"]
            builder.add(
                "control",
                1,
                conflict_finish,
                "CONTROL_CYCLE",
                {**data, "finish_us": conflict_finish},
            )

    for skip in events["skips"]:
        builder.add(
            "control",
            1,
            start + skip.get("offset_us", skip["first"] * run.period_us),
            "CYCLE_SKIPPED",
            {
                "first_cycle_index": skip["first"],
                "count": skip["count"],
                "reason": "test_skip",
            },
        )

    control_last = builder.next_seq("control", 1)
    supervisor_last = builder.next_seq("supervisor", 1)
    summaries = [
        {
            "source_id": "control",
            "first_seq": 1,
            "last_seq": control_last,
            "produced": control_last - 1,
            "dropped": 0,
            "generation": 1,
        },
        {
            "source_id": "supervisor",
            "first_seq": 1,
            "last_seq": supervisor_last,
            "produced": supervisor_last - 1,
            "dropped": 0,
            "generation": 1,
        },
    ]
    end_offset = events.get("end_offset_us", duration_us + 50000)
    builder.add(
        "supervisor",
        1,
        start + end_offset,
        "RUN_END",
        {
            "status": "COMPLETED",
            "end_us": start + end_offset,
            "cleanup_ok": True,
            "expected_cycles": duration_us // run.period_us,
            "source_summaries": summaries,
        },
    )

    ordered = sorted(builder.documents, key=lambda item: item[:4])
    return [
        c.parse_event(
            json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        )
        for _, _, _, _, document in ordered
    ]


def wire_events(events: list[c.Event]) -> bytes:
    lines = [
        json.dumps(event.model_dump(mode="json", by_alias=True), separators=(",", ":"))
        for event in events
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _optional_decimal(value: Any) -> Decimal | None:
    return None if value is None else _decimal(value)


def _assert_matches(case: dict[str, Any], metrics: Metrics, report: c.Report) -> None:
    expected = case["expected"]
    assert metrics.expected_cycles == expected["expected_cycles"]
    assert metrics.completed_cycles == expected["completed_cycles"]
    assert metrics.skipped_cycles == expected["skipped_cycles"]
    assert metrics.missing_cycles == expected["missing_cycles"]
    assert metrics.deadline_miss_rate == _optional_decimal(expected["deadline_miss_rate"])
    assert metrics.valid_output_rate == _optional_decimal(expected["valid_output_rate"])
    assert metrics.fallback_rate == _optional_decimal(expected["fallback_rate"])
    assert metrics.recovery_duration_ms == _optional_decimal(
        expected["recovery_duration_ms"]
    )
    assert metrics.required_dropped == expected["required_dropped"]

    latency = expected["latency"]
    assert metrics.latency.p50_us == latency["p50_us"]
    assert metrics.latency.p95_us == latency["p95_us"]
    assert metrics.latency.p99_us == latency["p99_us"]
    assert metrics.latency.max_us == latency["max_us"]
    assert metrics.latency.sample_count == latency["sample_count"]
    assert metrics.latency.skipped_count == latency["skipped_count"]

    if "detection_time_us" in expected:
        assert metrics.detection_time_us == expected["detection_time_us"]
    if "fallback_time_us" in expected:
        assert metrics.fallback_time_us == expected["fallback_time_us"]

    statuses = {
        assertion.metric.value: assertion.status.value for assertion in report.assertions
    }
    assert statuses == expected["assertion_statuses"]
    assert report.verdict.value == expected["verdict"]
    for prefix in expected["invalid_reason_prefixes"]:
        assert any(
            reason.startswith(prefix) for reason in metrics.invalid_reasons
        ), metrics.invalid_reasons

    assert report.window.expected_cycles == expected["expected_cycles"]
    assert report.samples.completed_cycles == expected["completed_cycles"]
    assert report.samples.skipped_cycles == expected["skipped_cycles"]
    assert report.samples.latency_samples == latency["sample_count"]


CASES = sorted(path.stem for path in GOLDEN.glob("*.json"))


@pytest.mark.parametrize("name", CASES, ids=CASES)
def test_golden_case_matches_hand_computation(name: str) -> None:
    case = load_case(name)
    experiment = experiment_for_case(case)
    events = events_for_case(case)
    metrics = compute_metrics(events, experiment)
    report = build_report(events, experiment)
    _assert_matches(case, metrics, report)


def test_golden_cases_use_contract_valid_events() -> None:
    for name in CASES:
        case = load_case(name)
        events = events_for_case(case)
        assert events[0].kind == "RUN_START"
        parsed = [c.parse_event(line) for line in wire_events(events).splitlines()]
        assert [event.model_dump() for event in parsed] == [
            event.model_dump() for event in events
        ]


def test_deadline_equal_is_not_a_miss() -> None:
    case = load_case("deadline-boundary")
    metrics = compute_metrics(events_for_case(case), experiment_for_case(case))
    assert metrics.latency.sample_count == 8
    assert metrics.deadline_miss_rate == Decimal(1) / Decimal(8)
    assert metrics.latency.p99_us == 10001


def test_nearest_rank_boundaries() -> None:
    values = [10, 20, 30, 40]
    assert nearest_rank(values, 50) == 20
    assert nearest_rank(values, 95) == 40
    assert nearest_rank(values, 99) == 40
    assert nearest_rank(values, 100) == 40
    assert nearest_rank([], 99) is None
    assert nearest_rank([7], 1) == 7


def test_missing_run_end_is_invalid_but_measurable() -> None:
    case = load_case("deadline-boundary")
    experiment = experiment_for_case(case)
    events = [event for event in events_for_case(case) if event.kind != "RUN_END"]
    metrics = compute_metrics(events, experiment)
    assert metrics.expected_cycles == 8
    assert metrics.completed_cycles == 8
    assert metrics.required_dropped is None
    assert any(reason.startswith("RUN_END_COUNT") for reason in metrics.invalid_reasons)
    report = build_report(events, experiment)
    assert report.verdict is c.Verdict.INVALID


def test_assertions_compare_at_full_precision() -> None:
    case = load_case("deadline-boundary")
    experiment = experiment_for_case(case)
    metrics = compute_metrics(events_for_case(case), experiment)
    assert metrics.deadline_miss_rate == Decimal("0.125")
    stricter = experiment.model_copy(
        update={
            "assertions": [
                c.Assertion(
                    metric=c.Metric.DEADLINE_MISS_RATE,
                    op=c.Op.LE,
                    value=Decimal("0.12"),
                )
            ]
        }
    )
    outcome = evaluate_assertions(metrics, stricter)[0]
    assert outcome.status is c.AssertionStatus.FAIL
    assert "0.125" in (outcome.reason or "")


def test_compute_metrics_rejects_raw_bytes() -> None:
    case = load_case("deadline-boundary")
    with pytest.raises(TypeError):
        compute_metrics(wire_events(events_for_case(case)), experiment_for_case(case))


# ---------------------------------------------------------------------------
# Real G1 logs: host-only agreement with the frozen evidence verifier.


def _real_runs() -> list[tuple[str, bytes, list[c.Event], c.Experiment, c.Mode]]:
    runs = ROOT / "artifacts" / "runs"
    if not runs.is_dir():
        return []
    base = c.load_experiment_yaml(EXPERIMENT_PATH.read_bytes())
    comparison = c.unprotected_comparison(base)
    allowed = {
        c.config_hash(base): (base, c.Mode.PROTECTED),
        c.config_hash(comparison): (comparison, c.Mode.UNPROTECTED),
    }
    found: list[tuple[str, bytes, list[c.Event], c.Experiment, c.Mode]] = []
    for path in sorted(runs.glob("*/events.ndjson")):
        raw = path.read_bytes()
        if not raw.endswith(b"\n"):
            continue  # a live writer still owns the file
        lines = raw.split(b"\n")
        if not lines or not lines[0]:
            continue
        try:
            first = c.parse_event(lines[0])
        except c.ContractError:
            continue
        if first.kind != "RUN_START" or first.data.config_hash not in allowed:
            continue
        experiment, mode = allowed[first.data.config_hash]
        events = [c.parse_event(line) for line in lines if line]
        found.append((path.parent.name, raw, events, experiment, mode))
    return found


def test_real_g1_logs_agree_with_evidence_verifier() -> None:
    from resiliencelab.evidence import verify_run

    runs = _real_runs()
    if not runs:
        pytest.skip("no local G1 raw runs under artifacts/runs")
    checked = Counter()
    for run_id, raw, events, experiment, mode in runs:
        evidence = verify_run(raw, EXPERIMENT_PATH, mode.value)
        if evidence.verdict is c.Verdict.INVALID:
            # A deliberately broken/partial artifact is outside this metric
            # agreement check; missing data is the evidence verifier's domain.
            continue
        metrics = compute_metrics(events, experiment)
        report = build_report(events, experiment)
        assert decimal_text(metrics.deadline_miss_rate) == (
            evidence.metrics["control.deadline_miss_rate"]
        ), run_id
        assert decimal_text(metrics.valid_output_rate) == (
            evidence.metrics["control.valid_output_rate"]
        ), run_id
        assert decimal_text(metrics.recovery_duration_ms) == (
            evidence.metrics["recovery.duration_ms"]
        ), run_id
        assert decimal_text(metrics.required_dropped) == (
            evidence.metrics["telemetry.required_dropped"]
        ), run_id
        assert metrics.total_expected_cycles == evidence.expected_cycles, run_id
        assert metrics.total_completed_cycles == evidence.completed_cycles, run_id
        assert metrics.total_skipped_cycles == evidence.skipped_cycles, run_id
        assert report.metrics.deadline_miss_rate == metrics.deadline_miss_rate
        assert report.verdict is evidence.verdict, run_id
        checked[mode] += 1

    assert checked[c.Mode.PROTECTED] >= 2, checked
    assert checked[c.Mode.UNPROTECTED] >= 1, checked
