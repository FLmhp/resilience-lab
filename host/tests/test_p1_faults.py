"""HOST_ONLY regression tests for the P1-01/P1-02 additive contracts.

These tests never claim live QNX behaviour.  They verify that the new
experiment/fault/event surfaces parse under the frozen v1 rules, that the
existing v1 experiments keep their frozen canonical hashes, and that the
metrics/assertion pipeline computes the P1 observables (latency, jitter,
deadline misses, valid output, measured CPU duty and recovery) from validated
event models only.
"""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from resiliencelab import contracts as c
from resiliencelab.evidence import verify_run
from resiliencelab.metrics import (
    assertion_class,
    compute_metrics,
    decimal_text,
    evaluate_assertions,
)
from resiliencelab.report import build_report

ROOT = Path(__file__).resolve().parents[2]
RUN_ID = "7a45db5b-9d7b-4f0c-8f4d-1a2b3c4d5e6f"
BOOT_ID = "9d0c6b9e-2f3a-4b5c-8d7e-6f5a4b3c2d1e"
START_US = 10_000_000

# Frozen canonical hashes of the pre-P1 experiments.  They must never change.
FROZEN_V1_HASHES = {
    "experiments/baseline.yaml": (
        "protected",
        "355121f63820a1b91006bc05b02daceb24498fb7208c3ac015d46cbb0620099b",
    ),
    "experiments/fusion-crash.yaml": (
        "protected",
        "7c3fe4cb4bbd52131e1a30e805001ac702773ec345ab400be383fa2b57ef275f",
    ),
    "experiments/fusion-delay.yaml": (
        "protected",
        "23fb1fc9771562ab6b7ae89f26922f6b397f9dfb072e13790b2b830225de525c",
    ),
    "experiments/fusion-restart-exhaust.yaml": (
        "protected",
        "087d27874257618f2860a151facbd7c40edf92058e821acc3091736c8eff1678",
    ),
}

# Frozen P1 hashes compiled into rl-supervisor and rl-gateway.
P1_HASHES = {
    "experiments/cpu-load.yaml": (
        "4017693101e6f3e5f2da239f674f29a8df4a9b02272c79d9200d3d4859a14a4c"
    ),
    "experiments/cpu-load-unprotected.yaml": (
        "fb488bbbd962f44c7a9c504fed1d0bb55734a9e3c4cf48d269b20223f16e7d80"
    ),
    "experiments/sensor-fault.yaml": (
        "1fed6fb7b9074d6f779e84f728fbf2b6bd570668c6bff31baccb1570d6ec0acd"
    ),
    "experiments/sensor-fault-unprotected.yaml": (
        "3b93a2fe3488f5c12be400b6c8b3693c2ba659e59a91b287506f8c76123924e5"
    ),
}


def load_yaml(relative: str) -> c.Experiment:
    return c.load_experiment_yaml((ROOT / relative).read_bytes())


def _run_spec(mode: c.Mode) -> dict[str, Any]:
    return {
        "duration_ms": 1000,
        "warmup_ms": 0,
        "period_us": 10000,
        "deadline_us": 10000,
        "mode": mode,
        "ipc_timeout_us": 3000 if mode is c.Mode.PROTECTED else 30_000,
        "max_sample_age_us": 60000,
    }


def _assertions(*items: tuple[str, str, str]) -> list[dict[str, Any]]:
    return [
        {"metric": metric, "op": op, "value": Decimal(value)}
        for metric, op, value in items
    ]


def _mode_assertions(
    mode: c.Mode,
    protected: tuple[tuple[str, str, str], ...],
    unprotected: tuple[tuple[str, str, str], ...],
) -> list[dict[str, Any]]:
    items = protected if mode is c.Mode.PROTECTED else unprotected
    return _assertions(*items)


def cpu_load_experiment(mode: c.Mode = c.Mode.PROTECTED) -> c.Experiment:
    return c.Experiment(
        schema_version=1,
        name="cpu-load-unit",
        workload="virtual_sdv",
        seed=42,
        run=_run_spec(mode),
        fault={
            "id": "load-1",
            "type": "cpu_load",
            "target": "cpuload",
            "at_ms": 200,
            "intensity_percent": 50,
            "duration_ms": 200,
        },
        recovery={
            "restart": False,
            "max_restarts": 0,
            "backoff_ms": 100,
            "stable_cycles": 3,
        },
        assertions=_mode_assertions(
            mode,
            (
                ("control.deadline_miss_rate", "<=", "0"),
                ("control.latency_p95_us", "<=", "10000"),
                ("control.jitter_p99_us", "<=", "10000"),
                ("recovery.duration_ms", "<=", "100"),
            ),
            (
                ("control.deadline_miss_rate", "<=", "0"),
                ("control.latency_p95_us", "<=", "10000"),
                ("control.jitter_p99_us", "<=", "10000"),
            ),
        ),
    )


def sensor_fault_experiment(mode: c.Mode = c.Mode.PROTECTED) -> c.Experiment:
    return c.Experiment(
        schema_version=1,
        name="sensor-fault-unit",
        workload="virtual_sdv",
        seed=42,
        run=_run_spec(mode),
        fault={
            "id": "sensor-1",
            "type": "sensor_fault",
            "target": "sensor",
            "at_ms": 200,
            "duration_ms": 200,
            "modes": [
                "stale_timestamp",
                "invalid_status",
                "bounded_value_anomaly",
                "delayed_update",
            ],
        },
        recovery={
            "restart": False,
            "max_restarts": 0,
            "backoff_ms": 100,
            "stable_cycles": 3,
        },
        assertions=_mode_assertions(
            mode,
            (
                ("control.deadline_miss_rate", "<=", "0.01"),
                ("control.degraded_rate", ">=", "0.1"),
                ("recovery.duration_ms", "<=", "100"),
                ("telemetry.required_dropped", "==", "0"),
            ),
            (
                ("control.deadline_miss_rate", "<=", "0.01"),
                ("control.degraded_rate", ">=", "0.1"),
                ("telemetry.required_dropped", "==", "0"),
            ),
        ),
    )


class _Builder:
    """Build contract-valid v1 envelopes with dense per-source sequences."""

    def __init__(self) -> None:
        self._sequences: dict[str, int] = defaultdict(int)
        self.documents: list[dict[str, Any]] = []

    def add(
        self,
        source: str,
        generation: int,
        mono_us: int,
        kind: str,
        data: dict[str, Any],
        severity: str = "INFO",
    ) -> None:
        self._sequences[source] += 1
        sequence = self._sequences[source]
        self.documents.append(
            {
                "schema_version": (
                    2 if kind in {"CPU_LOAD", "SENSOR_FAULT"} else 1
                ),
                "event_id": f"{RUN_ID}/{source}/{generation}/{sequence}",
                "run_id": RUN_ID,
                "target_boot_id": BOOT_ID,
                "source_id": source,
                "generation": generation,
                "seq": sequence,
                "mono_us": mono_us,
                "kind": kind,
                "severity": severity,
                "data": data,
            }
        )

    def parsed(self) -> list[c.Event]:
        return [
            c.parse_event(json.dumps(document, separators=(",", ":")).encode())
            for document in self.documents
        ]

    def raw(self) -> bytes:
        return (
            "\n".join(
                json.dumps(document, separators=(",", ":"))
                for document in self.documents
            )
            + "\n"
        ).encode("utf-8")

    def summary(self, source: str, generation: int, mono_us: int) -> dict[str, Any]:
        sequence = self._sequences[source] + 1
        self.add(
            source,
            generation,
            mono_us,
            "SOURCE_SUMMARY",
            {
                "first_seq": 1,
                "last_seq": sequence,
                "produced": sequence - 1,
                "dropped": 0,
                "generation": generation,
            },
        )
        return {
            "source_id": source,
            "first_seq": 1,
            "last_seq": sequence,
            "produced": sequence - 1,
            "dropped": 0,
            "generation": generation,
        }


def _start(builder: _Builder, experiment: c.Experiment) -> None:
    run = experiment.run
    builder.add(
        "supervisor",
        1,
        START_US,
        "RUN_START",
        {
            "config_hash": c.config_hash(experiment),
            "mode": run.mode.value,
            "start_us": START_US,
            "duration_us": run.duration_ms * 1000,
            "expected_sources": [
                "sensor",
                "fusion",
                "control",
                "supervisor",
                "cpuload",
            ],
            "environment_id": "host-only",
        },
    )


def _cycles(
    builder: _Builder,
    experiment: c.Experiment,
    *,
    degraded_range: tuple[int, int] | None = None,
) -> None:
    run = experiment.run
    unprotected = run.mode is c.Mode.UNPROTECTED
    for index in range(run.duration_ms * 1000 // run.period_us):
        release = START_US + index * run.period_us
        degraded = degraded_range is not None and degraded_range[0] <= index < degraded_range[1]
        if degraded and unprotected:
            mode, valid, speed, age = "UNAVAILABLE", False, 0, None
        elif degraded:
            mode, valid, speed, age = "DEGRADED", True, 0, 400
        else:
            mode, valid, speed, age = "NORMAL", True, 8000, 400
        data: dict[str, Any] = {
            "cycle_index": index,
            "release_us": release,
            "start_us": release + 500,
            "finish_us": release + 1000,
            "deadline_us": release + run.deadline_us,
            "output_mode": mode,
            "output_valid": valid,
            "speed_mm_s": speed,
        }
        if age is not None:
            data["sample_age_us"] = age
        builder.add("control", 1, release + 1000, "CONTROL_CYCLE", data)


def _end(
    builder: _Builder,
    experiment: c.Experiment,
    summaries: list[dict[str, Any]] | None = None,
) -> None:
    duration_us = experiment.run.duration_ms * 1000
    builder.add(
        "supervisor",
        1,
        START_US + duration_us + 50_000,
        "RUN_END",
        {
            "status": "COMPLETED",
            "end_us": START_US + duration_us + 50_000,
            "cleanup_ok": True,
            "expected_cycles": duration_us // experiment.run.period_us,
            "source_summaries": summaries
            if summaries is not None
            else [
                {
                    "source_id": "control",
                    "first_seq": 1,
                    "last_seq": 100,
                    "produced": 99,
                    "dropped": 0,
                    "generation": 1,
                },
                {
                    "source_id": "supervisor",
                    "first_seq": 1,
                    "last_seq": 2,
                    "produced": 1,
                    "dropped": 0,
                    "generation": 1,
                },
            ],
        },
    )


def _evidence_end(
    builder: _Builder, experiment: c.Experiment, services: tuple[str, ...]
) -> None:
    """Close an evidence-grade stream with lifecycle, cleanup and summaries."""
    end_us = START_US + experiment.run.duration_ms * 1000 + 50_000
    for index, service in enumerate(services):
        builder.add(
            "supervisor",
            1,
            end_us - 3_000 + index,
            "PROCESS_EXITED",
            {"service": service, "generation": 1, "pid": 1_000 + index, "exit_status": 0},
        )
    builder.add(
        "supervisor",
        1,
        end_us - 2_000,
        "CLEANUP_RESULT",
        {"remaining_workloads": 0, "active_faults": 0, "status": "OK"},
    )
    sources = [source for source in builder._sequences if source != "supervisor"]
    summaries = [
        builder.summary(source, 1, end_us - 1_000) for source in sources
    ]
    summaries.append(builder.summary("supervisor", 1, end_us - 500))
    _end(builder, experiment, summaries)


def _process_started(builder: _Builder, services: tuple[str, ...]) -> None:
    for index, service in enumerate(services):
        builder.add(
            "supervisor",
            1,
            START_US + 100 + index,
            "PROCESS_STARTED",
            {"service": service, "generation": 1, "pid": 1_000 + index},
        )


def _fault_requested(builder: _Builder, experiment: c.Experiment) -> None:
    fault = experiment.fault
    assert isinstance(fault, (c.CpuLoadFault, c.SensorFault))
    builder.add(
        "supervisor",
        1,
        START_US + 300,
        "FAULT_REQUESTED",
        {
            "fault_id": fault.id,
            "type": fault.type,
            "target": fault.target,
            "reason": "fault_scheduled",
        },
        severity="INFO",
    )


def cpu_load_builder(
    experiment: c.Experiment, *, evidence: bool = False
) -> _Builder:
    builder = _Builder()
    _start(builder, experiment)
    if evidence:
        _process_started(builder, ("sensor", "fusion", "control", "cpuload"))
        _fault_requested(builder, experiment)
    builder.add(
        "cpuload",
        1,
        START_US + 200_000,
        "FAULT_APPLIED",
        {
            "fault_id": "load-1",
            "type": "cpu_load",
            "target": "cpuload",
            "reason": "cpu_load_started",
            "actual_time_us": START_US + 200_000,
        },
        severity="WARN",
    )
    builder.add(
        "cpuload",
        1,
        START_US + 400_000,
        "CPU_LOAD",
        {
            "intensity_percent": 50,
            "window_ms": 200,
            "busy_us": 100_000,
            "wall_us": 200_000,
            "measured_percent": 50.0,
        },
        severity="INFO",
    )
    builder.add(
        "cpuload",
        1,
        START_US + 400_000,
        "FAULT_CLEARED",
        {
            "fault_id": "load-1",
            "type": "cpu_load",
            "target": "cpuload",
            "reason": "cpu_load_stopped",
        },
        severity="WARN",
    )
    _cycles(builder, experiment)
    if evidence:
        _evidence_end(
            builder, experiment, ("sensor", "fusion", "control", "cpuload")
        )
    else:
        _end(builder, experiment)
    return builder


def cpu_load_events(experiment: c.Experiment) -> list[c.Event]:
    return cpu_load_builder(experiment).parsed()


def sensor_fault_builder(
    experiment: c.Experiment, *, evidence: bool = False
) -> _Builder:
    builder = _Builder()
    _start(builder, experiment)
    if evidence:
        _process_started(builder, ("sensor", "fusion", "control"))
        _fault_requested(builder, experiment)
    builder.add(
        "sensor",
        1,
        START_US + 200_000,
        "FAULT_APPLIED",
        {
            "fault_id": "sensor-1",
            "type": "sensor_fault",
            "target": "sensor",
            "reason": "fault_applied",
            "actual_time_us": START_US + 200_000,
        },
        severity="WARN",
    )
    for offset, (mode, reason) in enumerate(
        (
            ("stale_timestamp", "stale_timestamp"),
            ("invalid_status", "invalid_status"),
            ("bounded_value_anomaly", "value_anomaly"),
            ("delayed_update", "delayed_update"),
        )
    ):
        builder.add(
            "sensor",
            1,
            START_US + 200_000 + offset * 50_000,
            "SENSOR_FAULT",
            {
                "mode": mode,
                "active": True,
                "cycle_index": 20 + offset * 5,
                "reason": reason,
            },
            severity="WARN",
        )
    builder.add(
        "sensor",
        1,
        START_US + 400_000,
        "SENSOR_FAULT",
        {
            "mode": "delayed_update",
            "active": False,
            "cycle_index": 40,
            "reason": "recovered_valid",
        },
        severity="WARN",
    )
    builder.add(
        "sensor",
        1,
        START_US + 400_000,
        "FAULT_CLEARED",
        {
            "fault_id": "sensor-1",
            "type": "sensor_fault",
            "target": "sensor",
            "reason": "recovered_valid",
        },
        severity="WARN",
    )
    if evidence and experiment.run.mode is c.Mode.PROTECTED:
        builder.add(
            "control",
            1,
            START_US + 200_500,
            "FALLBACK_ENTER",
            {"reason": "stale_timestamp", "service": "control", "cycle_index": 20},
            severity="WARN",
        )
        builder.add(
            "control",
            1,
            START_US + 400_500,
            "FALLBACK_EXIT",
            {"reason": "recovered", "service": "control", "cycle_index": 40},
            severity="INFO",
        )
    _cycles(builder, experiment, degraded_range=(20, 40))
    if evidence:
        _evidence_end(builder, experiment, ("sensor", "fusion", "control"))
    else:
        _end(builder, experiment)
    return builder


def sensor_fault_events(experiment: c.Experiment) -> list[c.Event]:
    return sensor_fault_builder(experiment).parsed()


# ---------------------------------------------------------------------------
# Contracts and frozen compatibility


def test_p1_experiments_parse_and_match_frozen_hashes() -> None:
    for relative, expected in P1_HASHES.items():
        experiment = load_yaml(relative)
        assert c.config_hash(experiment) == expected, relative
    cpu = load_yaml("experiments/cpu-load.yaml")
    assert isinstance(cpu.fault, c.CpuLoadFault)
    assert cpu.fault.intensity_percent == 50
    assert cpu.fault.duration_ms == 4000
    sensor = load_yaml("experiments/sensor-fault.yaml")
    assert isinstance(sensor.fault, c.SensorFault)
    assert sensor.fault.modes == [
        c.SensorFaultMode.STALE_TIMESTAMP,
        c.SensorFaultMode.INVALID_STATUS,
        c.SensorFaultMode.BOUNDED_VALUE_ANOMALY,
        c.SensorFaultMode.DELAYED_UPDATE,
    ]


def test_p1_unprotected_files_are_exact_frozen_transforms() -> None:
    for protected, unprotected in (
        ("experiments/cpu-load.yaml", "experiments/cpu-load-unprotected.yaml"),
        ("experiments/sensor-fault.yaml", "experiments/sensor-fault-unprotected.yaml"),
    ):
        source = load_yaml(protected)
        written = load_yaml(unprotected)
        transformed = c.unprotected_comparison(source)
        assert c.canonical_config(written) == c.canonical_config(transformed)
        assert c.config_hash(written) == c.config_hash(transformed)


def test_existing_v1_experiments_keep_frozen_hashes() -> None:
    for relative, (mode, expected) in FROZEN_V1_HASHES.items():
        experiment = load_yaml(relative)
        assert experiment.run.mode.value == mode
        assert c.config_hash(experiment) == expected, relative


def test_host_scenario_repository_exposes_p1_cases() -> None:
    from resiliencelab import orchestrator

    repository = orchestrator.ScenarioRepository(ROOT)
    scenarios = {scenario.scenario_id: scenario for scenario in repository.list()}
    assert {"cpu-load", "sensor-fault"} <= set(scenarios)
    assert scenarios["cpu-load"].source_path == "experiments/cpu-load.yaml"
    assert scenarios["sensor-fault"].source_path == "experiments/sensor-fault.yaml"
    for scenario_id in ("cpu-load", "sensor-fault"):
        selected = repository.resolve(scenario_id, c.Mode.UNPROTECTED)
        assert selected.experiment.run.mode is c.Mode.UNPROTECTED
        assert c.config_hash(selected.experiment) == c.config_hash(
            c.unprotected_comparison(repository.get(scenario_id).experiment)
        )


def test_p1_evidence_cpu_protected_passes_as_required() -> None:
    experiment = cpu_load_experiment()
    evidence = verify_run(
        cpu_load_builder(experiment, evidence=True).raw(),
        experiment,
        "protected",
    )
    assert evidence.verdict is c.Verdict.PASS, evidence.reasons
    assert evidence.metrics["load.measured_percent"] == "50"
    assert evidence.assertions
    assert {item.classification for item in evidence.assertions} == {"required"}
    assert all(not item.advisory for item in evidence.assertions)


def test_p1_evidence_cpu_unprotected_is_expected_negative() -> None:
    experiment = c.unprotected_comparison(cpu_load_experiment())
    evidence = verify_run(
        cpu_load_builder(experiment, evidence=True).raw(),
        experiment,
        "unprotected",
    )
    assert evidence.verdict is c.Verdict.PASS, evidence.reasons
    assert {item.classification for item in evidence.assertions} == {
        "expected_negative"
    }
    assert all(item.advisory for item in evidence.assertions)


def test_p1_stored_events_keep_measured_percent_numeric() -> None:
    from resiliencelab import orchestrator

    experiment = cpu_load_experiment()
    raw = cpu_load_builder(experiment, evidence=True).raw()
    events = [c.parse_event(line) for line in raw.splitlines()]
    stored = orchestrator._events_bytes(events)
    documents = [json.loads(line) for line in stored.splitlines()]
    load = next(item for item in documents if item["kind"] == "CPU_LOAD")
    assert isinstance(load["data"]["measured_percent"], (int, float))
    assert not isinstance(load["data"]["measured_percent"], bool)
    evidence = verify_run(stored, experiment, "protected")
    assert evidence.verdict is c.Verdict.PASS, evidence.reasons


def test_p1_evidence_sensor_protected_passes_as_required() -> None:
    experiment = sensor_fault_experiment()
    evidence = verify_run(
        sensor_fault_builder(experiment, evidence=True).raw(),
        experiment,
        "protected",
    )
    assert evidence.verdict is c.Verdict.PASS, evidence.reasons
    assert evidence.metrics["control.degraded_rate"] == "0.2"
    assert {item.classification for item in evidence.assertions} == {"required"}
    statuses = {item.metric: item.status for item in evidence.assertions}
    assert statuses["control.degraded_rate"] == "PASS"


def test_p1_evidence_sensor_unprotected_failure_is_expected_negative() -> None:
    experiment = c.unprotected_comparison(sensor_fault_experiment())
    evidence = verify_run(
        sensor_fault_builder(experiment, evidence=True).raw(),
        experiment,
        "unprotected",
    )
    assert evidence.verdict is c.Verdict.PASS, evidence.reasons
    assert {item.classification for item in evidence.assertions} == {
        "expected_negative"
    }
    # The degraded-rate target is a protected-only observation.
    degraded = next(
        item
        for item in evidence.assertions
        if item.metric == "control.degraded_rate"
    )
    assert degraded.status == "FAIL"
    assert degraded.advisory


def test_p1_report_and_evidence_verdicts_agree() -> None:
    for builder, experiment in (
        (cpu_load_builder, cpu_load_experiment()),
        (sensor_fault_builder, sensor_fault_experiment()),
    ):
        protected_builder = builder(experiment, evidence=True)
        protected_report = build_report(
            protected_builder.parsed(), experiment
        )
        protected_evidence = verify_run(
            protected_builder.raw(), experiment, "protected"
        )
        assert protected_report.verdict is protected_evidence.verdict

        comparison = c.unprotected_comparison(experiment)
        negative_builder = builder(comparison, evidence=True)
        negative_report = build_report(negative_builder.parsed(), comparison)
        negative_evidence = verify_run(
            negative_builder.raw(), comparison, "unprotected"
        )
        assert negative_report.verdict is c.Verdict.PASS
        assert negative_evidence.verdict is c.Verdict.PASS
        assert all(
            item.advisory for item in negative_evidence.assertions
        )
        assert all(
            item.status is not c.AssertionStatus.FAIL
            for item in negative_report.assertions
            if item.metric is not c.Metric.CONTROL_DEGRADED_RATE
        )


def test_p1_evidence_required_deadline_breach_fails() -> None:
    experiment = cpu_load_experiment()
    builder = cpu_load_builder(experiment, evidence=True)
    cycle = next(doc for doc in builder.documents if doc["kind"] == "CONTROL_CYCLE")
    cycle["data"]["finish_us"] = cycle["data"]["deadline_us"] + 1
    cycle["mono_us"] = cycle["data"]["finish_us"]
    evidence = verify_run(builder.raw(), experiment, "protected")
    assert evidence.verdict is c.Verdict.FAIL
    assert any(reason.code == "ASSERTION_FAILED" for reason in evidence.reasons)


def test_p1_evidence_missing_load_and_nonzero_exit_are_not_pass() -> None:
    experiment = cpu_load_experiment()
    builder = cpu_load_builder(experiment, evidence=True)
    builder.documents = [
        doc for doc in builder.documents if doc["kind"] != "CPU_LOAD"
    ]
    missing = verify_run(builder.raw(), experiment, "protected")
    assert missing.verdict is c.Verdict.INVALID

    builder = cpu_load_builder(experiment, evidence=True)
    exited = next(
        doc
        for doc in builder.documents
        if doc["kind"] == "PROCESS_EXITED"
        and doc["data"]["service"] == "cpuload"
    )
    exited["data"]["exit_status"] = 7
    dirty = verify_run(builder.raw(), experiment, "protected")
    assert dirty.verdict is c.Verdict.FAIL
    assert any(
        reason.code == "UNEXPECTED_PROCESS_EXIT" for reason in dirty.reasons
    )


def test_p1_evidence_sensor_generic_fallback_reason_is_invalid() -> None:
    """The first live protected sensor run reported 'no_sample'.

    Fusion lost the injected stale_timestamp kind in its cache hop, so Control
    entered fallback as 'no_sample'.  The protected verifier must keep naming
    that input INVALID instead of accepting any fallback reason.
    """
    experiment = sensor_fault_experiment()
    builder = sensor_fault_builder(experiment, evidence=True)
    enter = next(
        doc for doc in builder.documents if doc["kind"] == "FALLBACK_ENTER"
    )
    assert enter["data"]["reason"] == "stale_timestamp"
    enter["data"]["reason"] = "no_sample"
    evidence = verify_run(builder.raw(), experiment, "protected")
    assert evidence.verdict is c.Verdict.INVALID
    assert [reason.code for reason in evidence.reasons] == ["FALLBACK_REASON"]
    assert "no_sample" in evidence.reasons[0].detail
    assert "stale_timestamp" in evidence.reasons[0].detail


def test_p1_evidence_sensor_mode_gap_is_invalid() -> None:
    experiment = sensor_fault_experiment()
    builder = sensor_fault_builder(experiment, evidence=True)
    builder.documents = [
        doc
        for doc in builder.documents
        if not (
            doc["kind"] == "SENSOR_FAULT"
            and doc["data"]["mode"] == "invalid_status"
            and doc["data"]["active"]
        )
    ]
    evidence = verify_run(builder.raw(), experiment, "protected")
    assert evidence.verdict is c.Verdict.INVALID


def test_p1_fault_bounds_are_rejected() -> None:
    def payload(relative: str) -> dict[str, Any]:
        return load_yaml(relative).model_dump(mode="json")

    def rejected(document: dict[str, Any]) -> None:
        with pytest.raises(c.ContractError):
            c.load_experiment_json(json.dumps(document).encode("utf-8"))

    document = payload("experiments/cpu-load.yaml")
    document["fault"]["duration_ms"] = 30001
    rejected(document)
    document = payload("experiments/cpu-load.yaml")
    document["fault"]["intensity_percent"] = 0
    rejected(document)
    document = payload("experiments/sensor-fault.yaml")
    document["fault"]["modes"] = ["stale_timestamp", "stale_timestamp"]
    rejected(document)


def test_new_events_round_trip_through_strict_parser() -> None:
    events = cpu_load_events(cpu_load_experiment()) + sensor_fault_events(
        sensor_fault_experiment()
    )
    kinds = {event.kind for event in events}
    assert {"CPU_LOAD", "SENSOR_FAULT", "FAULT_APPLIED", "FAULT_CLEARED"} <= kinds
    for event in events:
        again = c.parse_event(
            json.dumps(
                event.model_dump(mode="python", by_alias=True), default=float
            ).encode()
        )
        assert again.model_dump() == event.model_dump()
    # The event union remains discriminated and new kinds are additive only.
    assert c.EventKind.CPU_LOAD.value == "CPU_LOAD"
    assert c.EventKind.SENSOR_FAULT.value == "SENSOR_FAULT"


def test_historical_artifacts_still_parse() -> None:
    runs = ROOT / "artifacts" / "runs"
    if not runs.is_dir():
        pytest.skip("no historical artifacts available")
    checked = 0
    for path in sorted(runs.glob("*/events.ndjson"))[:3]:
        raw = path.read_bytes()
        if not raw.endswith(b"\n"):
            continue
        for line in raw.splitlines():
            if line:
                c.parse_event(line)
                checked += 1
        if checked:
            break
    if not checked:
        pytest.skip("no complete historical event log available")


# ---------------------------------------------------------------------------
# Metrics / verifier arithmetic


def test_cpu_load_metrics_and_required_assertions() -> None:
    experiment = cpu_load_experiment()
    events = cpu_load_events(experiment)
    metrics = compute_metrics(events, experiment)

    assert metrics.expected_cycles == 100
    assert metrics.completed_cycles == 100
    assert metrics.deadline_miss_rate == Decimal(0)
    assert metrics.valid_output_rate == Decimal(1)
    assert metrics.latency.p95_us == 1000
    assert decimal_text(metrics.load_measured_percent) == "50"
    assert metrics.recovery_duration_ms == Decimal(21)
    assert not metrics.invalid_reasons, metrics.invalid_reasons

    report = build_report(events, experiment)
    assert report.verdict is c.Verdict.PASS
    statuses = {item.metric.value: item.status.value for item in report.assertions}
    assert statuses == {
        "control.deadline_miss_rate": "PASS",
        "control.latency_p95_us": "PASS",
        "control.jitter_p99_us": "PASS",
        "recovery.duration_ms": "PASS",
    }
    outcomes = evaluate_assertions(metrics, experiment)
    assert {outcome.classification for outcome in outcomes} == {
        c.AssertionClass.REQUIRED
    }


def test_cpu_load_unprotected_is_expected_negative_not_product_failure() -> None:
    protected = cpu_load_experiment(c.Mode.UNPROTECTED)
    # A deliberately impossible threshold must not fail the negative control.
    experiment = protected.model_copy(
        update={
            "assertions": [
                c.Assertion(
                    metric=c.Metric.DEADLINE_MISS_RATE,
                    op=c.Op.LT,
                    value=Decimal("-1"),
                ),
                c.Assertion(
                    metric=c.Metric.CONTROL_LATENCY_P95_US,
                    op=c.Op.LE,
                    value=Decimal("10000"),
                ),
            ]
        }
    )
    events = cpu_load_events(experiment)
    metrics = compute_metrics(events, experiment)
    outcomes = evaluate_assertions(metrics, experiment)
    assert assertion_class(experiment) is c.AssertionClass.EXPECTED_NEGATIVE
    assert any(outcome.status is c.AssertionStatus.FAIL for outcome in outcomes)
    assert {outcome.classification for outcome in outcomes} == {
        c.AssertionClass.EXPECTED_NEGATIVE
    }
    # v1 report semantics keep unprotected assertion failures advisory.
    assert build_report(events, experiment).verdict is c.Verdict.PASS


def test_existing_unprotected_crash_stays_advisory() -> None:
    crash = load_yaml("experiments/fusion-crash.yaml")
    comparison = c.unprotected_comparison(crash)
    assert assertion_class(comparison) is c.AssertionClass.ADVISORY
    assert assertion_class(crash) is c.AssertionClass.REQUIRED


def test_sensor_fault_detection_degradation_and_recovery() -> None:
    experiment = sensor_fault_experiment()
    events = sensor_fault_events(experiment)
    metrics = compute_metrics(events, experiment)

    assert metrics.deadline_miss_rate == Decimal(0)
    assert metrics.valid_output_rate == Decimal(1)
    assert metrics.fallback_rate == Decimal("0.2")
    assert metrics.recovery_duration_ms == Decimal(21)
    assert metrics.invalid_reasons == ()
    assertions = {item.metric.value: item for item in build_report(
        events, experiment
    ).assertions}
    assert assertions["control.degraded_rate"].status is c.AssertionStatus.PASS
    assert assertions["recovery.duration_ms"].status is c.AssertionStatus.PASS
    assert build_report(events, experiment).verdict is c.Verdict.PASS


def test_sensor_fault_missing_clear_is_invalid() -> None:
    experiment = sensor_fault_experiment()
    events = [
        event for event in sensor_fault_events(experiment)
        if event.kind != "FAULT_CLEARED"
    ]
    metrics = compute_metrics(events, experiment)
    assert any(
        reason.startswith("FAULT_NOT_CLEARED") for reason in metrics.invalid_reasons
    )
    assert build_report(events, experiment).verdict is c.Verdict.INVALID


def test_cpu_load_missing_measurement_is_invalid_assertion() -> None:
    experiment = cpu_load_experiment().model_copy(
        update={
            "assertions": [
                c.Assertion(
                    metric=c.Metric.LOAD_MEASURED_PERCENT,
                    op=c.Op.GE,
                    value=Decimal("40"),
                )
            ]
        }
    )
    events = [event for event in cpu_load_events(experiment) if event.kind != "CPU_LOAD"]
    metrics = compute_metrics(events, experiment)
    outcome = evaluate_assertions(metrics, experiment)[0]
    assert outcome.status is c.AssertionStatus.INVALID
    assert build_report(events, experiment).verdict is c.Verdict.INVALID
