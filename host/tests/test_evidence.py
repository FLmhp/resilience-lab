"""Host-only tests for T04 process-crash evidence verification.

All event streams are synthetic and contract-valid; no QNX run is performed.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import t04_fixtures as f
from resiliencelab import contracts as c
from resiliencelab.evidence import RunEvidence, verify_run

UNPROTECTED = f.unprotected_events()


def _copy(events: list[dict[str, object]]) -> list[dict[str, object]]:
    return copy.deepcopy(events)


def _renumber(events: list[dict[str, object]]) -> None:
    """Recompute per-source sequences after a test moves an event."""
    sequences: dict[tuple[str, int], int] = {}
    summaries: dict[tuple[str, int], dict[str, object]] = {}
    for event in events:
        key = (event["source_id"], event["generation"])
        sequences[key] = sequences.get(key, 0) + 1
        event["seq"] = sequences[key]
        event["event_id"] = (
            f"{event['run_id']}/{event['source_id']}/"
            f"{event['generation']}/{event['seq']}"
        )
        if event["kind"] == "SOURCE_SUMMARY":
            event["data"]["last_seq"] = event["seq"]
            event["data"]["produced"] = event["seq"] - 1
            summaries[key] = event
    run_end = next(event for event in events if event["kind"] == "RUN_END")
    for entry in run_end["data"]["source_summaries"]:
        summary = summaries.get((entry["source_id"], entry["generation"]))
        if summary is None:
            continue
        entry["first_seq"] = summary["data"]["first_seq"]
        entry["last_seq"] = summary["data"]["last_seq"]
        entry["produced"] = summary["data"]["produced"]
        entry["dropped"] = summary["data"]["dropped"]
        entry["generation"] = summary["data"]["generation"]


def _run(
    events: list[dict[str, object]],
    mode: str = "protected",
    model: c.Experiment | None = None,
) -> RunEvidence:
    return verify_run(f.wire(events), model or f.experiment(mode), mode)


def _codes(evidence: RunEvidence) -> set[str]:
    return {reason.code for reason in evidence.reasons}


def _assertions(evidence: RunEvidence) -> dict[str, str]:
    return {result.metric: result.status for result in evidence.assertions}


def _insert_event(
    events: list[dict[str, object]],
    source: str,
    generation: int,
    kind: str,
    data: dict[str, object],
    mono_us: int,
) -> None:
    """Insert a contract-valid event before its source summary."""
    index = next(
        position
        for position, event in enumerate(events)
        if event["kind"] == "SOURCE_SUMMARY" and event["source_id"] == source
    )
    events.insert(
        index,
        {
            "schema_version": 1,
            "event_id": "pending",
            "run_id": f.RUN_ID,
            "target_boot_id": f.BOOT_ID,
            "source_id": source,
            "generation": generation,
            "seq": 1,
            "mono_us": mono_us,
            "kind": kind,
            "severity": "INFO",
            "data": data,
        },
    )
    _renumber(events)


def _move_to_source(
    events: list[dict[str, object]],
    target: dict[str, object],
    source: str,
) -> None:
    """Move an existing event to another source, renumbering both streams."""
    events.remove(target)
    target["source_id"] = source
    target["generation"] = 1
    index = next(
        position
        for position, event in enumerate(events)
        if event["kind"] == "SOURCE_SUMMARY" and event["source_id"] == source
    )
    events.insert(index, target)
    _renumber(events)


PROTECTED = f.protected_events()


def test_valid_protected_run_passes() -> None:
    evidence = _run(PROTECTED)
    assert evidence.verdict is c.Verdict.PASS
    assert evidence.reasons == ()
    assert evidence.run_id == f.RUN_ID
    assert evidence.event_count == len(PROTECTED)
    assert len(evidence.events_sha256) == 64
    assert evidence.metrics["recovery.duration_ms"] == "122.1"
    assert evidence.metrics["control.deadline_miss_rate"] == "0"
    assert _assertions(evidence) == {
        "control.deadline_miss_rate": "PASS",
        "control.valid_output_rate": "PASS",
        "recovery.duration_ms": "PASS",
        "telemetry.required_dropped": "PASS",
    }
    json.dumps(evidence.to_dict())


def test_protected_run_with_pre_fault_fallback_passes() -> None:
    """A warmup transient fallback must not break the fault chain order."""
    events = f.protected_events(pre_fault_fallback=True)
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.PASS
    assert evidence.reasons == ()


def test_baseline_startup_unavailable_prefix_passes() -> None:
    """Control's first cycles may precede Fusion's first valid sample."""
    events = f.baseline_events(startup_unavailable=3)
    evidence = _run(events, model=f.baseline_experiment())
    assert evidence.verdict is c.Verdict.PASS
    assert evidence.reasons == ()


def test_baseline_degraded_after_first_normal_fails() -> None:
    events = f.baseline_events(startup_unavailable=1)
    for event in events:
        if (
            event["kind"] == "CONTROL_CYCLE"
            and event["data"]["cycle_index"] == 10
        ):
            event["data"]["output_mode"] = "UNAVAILABLE"
            event["data"]["output_valid"] = False
            break
    evidence = _run(events, model=f.baseline_experiment())
    assert evidence.verdict is c.Verdict.FAIL
    assert {reason.code for reason in evidence.reasons} == {
        "UNEXPECTED_DEGRADED_OUTPUT"
    }


def test_valid_unprotected_run_passes_with_advisory_failures() -> None:
    evidence = verify_run(f.wire(UNPROTECTED), f.experiment(), "unprotected")
    assert evidence.verdict is c.Verdict.PASS
    assert all(result.advisory for result in evidence.assertions)
    statuses = _assertions(evidence)
    assert statuses["control.deadline_miss_rate"] == "FAIL"
    assert statuses["control.valid_output_rate"] == "FAIL"
    assert statuses["telemetry.required_dropped"] == "PASS"
    assert evidence.metrics["recovery.duration_ms"] is None


def test_experiment_path_is_loaded_and_transformed(tmp_path: Path) -> None:
    path = tmp_path / "experiment.yaml"
    path.write_text(f.yaml_text(), encoding="utf-8")
    protected = verify_run(f.wire(PROTECTED), path, "protected")
    assert protected.verdict is c.Verdict.PASS
    unprotected = verify_run(f.wire(UNPROTECTED), path, "unprotected")
    assert unprotected.verdict is c.Verdict.PASS


def test_non_crash_experiment_is_invalid(tmp_path: Path) -> None:
    path = tmp_path / "baseline.yaml"
    path.write_text(
        f.yaml_text().replace("fault:\n  id: crash-1\n  type: process_crash\n"
                              "  target: fusion\n  at_ms: 1000\n", "fault: null\n"),
        encoding="utf-8",
    )
    evidence = verify_run(f.wire(PROTECTED), path, "protected")
    assert evidence.verdict is c.Verdict.INVALID
    assert "INVALID_EXPERIMENT" in _codes(evidence)


def test_empty_evidence_is_invalid() -> None:
    evidence = verify_run(b"", f.experiment(), "protected")
    assert evidence.verdict is c.Verdict.INVALID
    assert "EMPTY_EVIDENCE" in _codes(evidence)


def test_missing_fusion_exit_is_invalid() -> None:
    events = _copy(PROTECTED)
    f.find(events, "PROCESS_EXITED", service="fusion", generation=1)["data"][
        "service"
    ] = "sensor"
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "MISSING_PROCESS_EXITED" in _codes(evidence)


def test_sequence_gap_is_invalid() -> None:
    events = _copy(PROTECTED)
    target = f.find(events, "CONTROL_CYCLE", cycle_index=50)
    events.remove(target)
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "SEQ_GAP" in _codes(evidence)


def test_duplicate_event_id_is_invalid() -> None:
    events = _copy(PROTECTED)
    events.append(copy.deepcopy(events[-1]))
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "DUPLICATE_EVENT_ID" in _codes(evidence)


def test_mixed_run_id_is_invalid() -> None:
    events = _copy(PROTECTED)
    target = f.find(events, "CONTROL_CYCLE", cycle_index=60)
    other = "00000000-0000-4000-8000-000000000001"
    target["run_id"] = other
    target["event_id"] = (
        f"{other}/{target['source_id']}/{target['generation']}/{target['seq']}"
    )
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "MIXED_RUN_ID" in _codes(evidence)


def test_dropped_telemetry_is_invalid() -> None:
    events = _copy(PROTECTED)
    f.find(events, "SOURCE_SUMMARY")  # summary events exist
    summary = next(
        event
        for event in events
        if event["kind"] == "SOURCE_SUMMARY" and event["source_id"] == "control"
    )
    summary["data"]["dropped"] = 1
    entry = next(
        item
        for item in f.find(events, "RUN_END")["data"]["source_summaries"]
        if item["source_id"] == "control"
    )
    entry["dropped"] = 1
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "TELEMETRY_DROPPED" in _codes(evidence)


def test_telemetry_dropped_notification_is_invalid() -> None:
    events = _copy(PROTECTED)
    target = f.find(events, "HEARTBEAT")
    target["kind"] = "TELEMETRY_DROPPED"
    target["data"] = {"source": "sensor", "count": 1, "reason": "ring_full"}
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "TELEMETRY_DROPPED" in _codes(evidence)


def test_tampered_config_hash_is_invalid() -> None:
    events = _copy(PROTECTED)
    f.find(events, "RUN_START")["data"]["config_hash"] = "0" * 64
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "CONFIG_HASH_MISMATCH" in _codes(evidence)


def test_missing_required_summary_is_invalid() -> None:
    events = _copy(PROTECTED)
    target = next(
        event
        for event in events
        if event["kind"] == "SOURCE_SUMMARY" and event["source_id"] == "control"
    )
    events.remove(target)
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "MISSING_SOURCE_SUMMARY" in _codes(evidence)


def test_summary_produced_mismatch_is_invalid() -> None:
    events = _copy(PROTECTED)
    summary = next(
        event
        for event in events
        if event["kind"] == "SOURCE_SUMMARY" and event["source_id"] == "control"
    )
    summary["data"]["produced"] += 5
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "SUMMARY_MISMATCH" in _codes(evidence)


def test_truncated_evidence_is_invalid() -> None:
    raw = f.wire(PROTECTED)
    evidence = verify_run(raw[:-1], f.experiment(), "protected")
    assert evidence.verdict is c.Verdict.INVALID
    assert "TRUNCATED_EVIDENCE" in _codes(evidence)


def test_malformed_line_is_invalid() -> None:
    raw = f.wire(PROTECTED) + b"{not-json}\n"
    evidence = verify_run(raw, f.experiment(), "protected")
    assert evidence.verdict is c.Verdict.INVALID
    assert "EVENT_PARSE" in _codes(evidence)


def test_run_end_must_be_last() -> None:
    events = _copy(PROTECTED)
    run_end = f.find(events, "RUN_END")
    events.remove(run_end)
    events.insert(-1, run_end)
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "RUN_END_NOT_LAST" in _codes(evidence)


def test_wrong_expected_cycles_is_invalid() -> None:
    events = _copy(PROTECTED)
    f.find(events, "RUN_END")["data"]["expected_cycles"] -= 1
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "CYCLE_ACCOUNTING" in _codes(evidence)


def test_duplicate_cycle_index_is_invalid() -> None:
    events = _copy(PROTECTED)
    f.find(events, "CONTROL_CYCLE", cycle_index=61)["data"]["cycle_index"] = 60
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "DUPLICATE_CYCLE" in _codes(evidence)


def test_mode_mismatch_is_invalid() -> None:
    evidence = verify_run(f.wire(PROTECTED), f.experiment(), "unprotected")
    assert evidence.verdict is c.Verdict.INVALID
    assert "MODE_MISMATCH" in _codes(evidence)


def test_cleanup_leftover_fails() -> None:
    events = _copy(PROTECTED)
    f.find(events, "CLEANUP_RESULT")["data"]["remaining_workloads"] = 2
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "CLEANUP_INCOMPLETE" in _codes(evidence)


def test_assertion_failure_fails() -> None:
    events = _copy(PROTECTED)
    for event in events:
        if event["kind"] != "CONTROL_CYCLE":
            continue
        if 50 <= event["data"]["cycle_index"] <= 60:
            event["data"]["finish_us"] = event["data"]["deadline_us"] + 1
            event["mono_us"] = event["data"]["finish_us"]
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "ASSERTION_FAILED" in _codes(evidence)
    assert evidence.metrics["control.deadline_miss_rate"] is not None
    assert evidence.metrics["control.deadline_miss_rate"].startswith("0.073")


def test_premature_recovery_stable_fails() -> None:
    events = _copy(PROTECTED)
    stable = f.find(events, "RECOVERY_STABLE")
    stable["mono_us"] = f.T0 + 1_110_000
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "PREMATURE_RECOVERY_STABLE" in _codes(evidence)


def test_stale_generation_output_fails() -> None:
    events = _copy(PROTECTED)
    for event in events:
        if event["kind"] != "CONTROL_CYCLE":
            continue
        if 101 <= event["data"]["cycle_index"] <= 109:
            event["data"]["output_mode"] = "NORMAL"
            event["data"]["output_valid"] = True
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "STALE_GENERATION_OUTPUT" in _codes(evidence)


def test_unprotected_output_not_unavailable_fails() -> None:
    events = _copy(UNPROTECTED)
    for event in events:
        if event["kind"] == "CONTROL_CYCLE" and event["data"]["cycle_index"] == 150:
            event["data"]["output_mode"] = "DEGRADED"
            event["data"]["output_valid"] = True
            event["data"]["speed_mm_s"] = 0
    evidence = _run(events, "unprotected")
    assert evidence.verdict is c.Verdict.FAIL
    assert "UNPROTECTED_OUTPUT_NOT_UNAVAILABLE" in _codes(evidence)


def test_unprotected_ipc_latency_fails() -> None:
    events = _copy(UNPROTECTED)
    target = next(event for event in events if event["kind"] == "IPC_RESULT")
    target["data"]["elapsed_us"] = 40_000
    evidence = _run(events, "unprotected")
    assert evidence.verdict is c.Verdict.FAIL
    assert "IPC_LATENCY_EXCEEDED" in _codes(evidence)


def test_unprotected_unexpected_restart_fails() -> None:
    events = _copy(UNPROTECTED)
    f.insert_supervisor(
        events,
        "PROCESS_STARTED",
        {"service": "fusion", "generation": 2, "pid": 999},
        f.T0 + 1_200_000,
    )
    f.insert_supervisor(
        events,
        "PROCESS_EXITED",
        {"service": "fusion", "generation": 2, "pid": 999, "exit_status": 9},
        f.T0 + 1_201_000,
    )
    evidence = _run(events, "unprotected")
    assert evidence.verdict is c.Verdict.FAIL
    assert "UNEXPECTED_RESTART" in _codes(evidence)


def test_unprotected_recovery_event_fails() -> None:
    events = _copy(UNPROTECTED)
    f.insert_supervisor(
        events,
        "RECOVERY_STABLE",
        {
            "service": "fusion",
            "generation": 1,
            "reason": "unexpected",
            "fault_id": "crash-1",
        },
        f.T0 + 1_300_000,
    )
    evidence = _run(events, "unprotected")
    assert evidence.verdict is c.Verdict.FAIL
    assert "UNEXPECTED_RECOVERY" in _codes(evidence)


def test_protected_without_restart_fails() -> None:
    events = _copy(PROTECTED)
    second = next(
        event
        for event in events
        if event["kind"] == "PROCESS_STARTED"
        and event["data"].get("service") == "fusion"
        and event["data"].get("generation") == 2
    )
    second["data"]["service"] = "sensor"
    summary = next(
        event
        for event in events
        if event["kind"] == "SOURCE_SUMMARY" and event["source_id"] == "fusion"
    )
    summary["generation"] = 1
    summary["data"]["generation"] = 1
    summary["event_id"] = f"{f.RUN_ID}/fusion/1/{summary['seq']}"
    entry = next(
        item
        for item in f.find(events, "RUN_END")["data"]["source_summaries"]
        if item["source_id"] == "fusion"
    )
    entry["generation"] = 1
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "UNVERIFIABLE_RESTART" in _codes(evidence)


def test_recovery_stable_requires_control_producer() -> None:
    events = _copy(PROTECTED)
    stable = f.find(events, "RECOVERY_STABLE")
    _move_to_source(events, stable, "supervisor")
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_SOURCE" in _codes(evidence)


def test_recovery_stable_requires_fusion_service() -> None:
    events = _copy(PROTECTED)
    f.find(events, "RECOVERY_STABLE")["data"]["service"] = "sensor"
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_SERVICE" in _codes(evidence)


def test_recovery_stable_rejects_a_foreign_fault_id() -> None:
    events = _copy(PROTECTED)
    f.find(events, "RECOVERY_STABLE")["data"]["fault_id"] = "crash-2"
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_FAULT" in _codes(evidence)


def test_recovery_stable_accepts_a_matching_fault_id() -> None:
    events = _copy(PROTECTED)
    f.find(events, "RECOVERY_STABLE")["data"]["fault_id"] = "crash-1"
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.PASS
    assert evidence.reasons == ()


def test_recovery_stable_must_name_the_recovered_generation() -> None:
    events = _copy(PROTECTED)
    f.find(events, "RECOVERY_STABLE")["data"]["generation"] = 1
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_GENERATION" in _codes(evidence)
    assert "RECOVERY_NOT_STABLE" not in _codes(evidence)


def test_earlier_stale_generation_is_not_the_recovery() -> None:
    events = _copy(PROTECTED)
    _insert_event(
        events,
        "control",
        1,
        "RECOVERY_STABLE",
        {
            "service": "fusion",
            "generation": 1,
            "reason": "stable_cycles_3",
        },
        f.T0 + 1_050_000,
    )
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.PASS
    assert evidence.metrics["recovery.duration_ms"] == "122.1"


def test_pre_fault_recovery_stable_is_not_attributed() -> None:
    events = _copy(PROTECTED)
    _insert_event(
        events,
        "control",
        1,
        "RECOVERY_STABLE",
        {
            "service": "fusion",
            "generation": 2,
            "reason": "stable_cycles_3",
        },
        f.T0 + 200_000,
    )
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.PASS
    assert evidence.metrics["recovery.duration_ms"] == "122.1"


def test_restart_generation_cannot_skip_two() -> None:
    events = _copy(PROTECTED)
    f.find(events, "PROCESS_STARTED", service="fusion", generation=2)["data"][
        "generation"
    ] = 3
    f.find(events, "RECOVERY_STARTED")["data"]["generation"] = 3
    f.find(events, "RECOVERY_STABLE")["data"]["generation"] = 3
    summary = next(
        event
        for event in events
        if event["kind"] == "SOURCE_SUMMARY" and event["source_id"] == "fusion"
    )
    summary["generation"] = 3
    summary["data"]["generation"] = 3
    entry = next(
        item
        for item in f.find(events, "RUN_END")["data"]["source_summaries"]
        if item["source_id"] == "fusion"
    )
    entry["generation"] = 3
    _renumber(events)
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_GENERATION" in _codes(evidence)


def test_pre_fault_recovery_started_is_not_attributed() -> None:
    events = _copy(PROTECTED)
    _insert_event(
        events,
        "supervisor",
        1,
        "RECOVERY_STARTED",
        {
            "service": "fusion",
            "generation": 2,
            "reason": "backoff",
            "fault_id": "crash-1",
        },
        f.T0 + 200_000,
    )
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.PASS
    assert evidence.metrics["recovery.duration_ms"] == "122.1"


def test_duplicate_recovery_stable_fails() -> None:
    events = _copy(PROTECTED)
    stable = f.find(events, "RECOVERY_STABLE")
    _insert_event(
        events,
        "control",
        1,
        "RECOVERY_STABLE",
        copy.deepcopy(stable["data"]),
        stable["mono_us"] + 1,
    )
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "DUPLICATE_RECOVERY_STABLE" in _codes(evidence)


def test_recovery_started_fault_id_must_match() -> None:
    events = _copy(PROTECTED)
    f.find(events, "RECOVERY_STARTED")["data"]["fault_id"] = "crash-2"
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_FAULT" in _codes(evidence)


def test_recovery_started_requires_supervisor() -> None:
    events = _copy(PROTECTED)
    started = f.find(events, "RECOVERY_STARTED")
    _move_to_source(events, started, "control")
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_SOURCE" in _codes(evidence)


def test_recovery_started_must_name_the_restarted_generation() -> None:
    events = _copy(PROTECTED)
    f.find(events, "RECOVERY_STARTED")["data"]["generation"] = 3
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_GENERATION" in _codes(evidence)


def test_recovery_event_from_another_run_is_invalid() -> None:
    events = _copy(PROTECTED)
    stable = f.find(events, "RECOVERY_STABLE")
    other = "00000000-0000-4000-8000-000000000001"
    stable["run_id"] = other
    stable["event_id"] = f"{other}/control/1/{stable['seq']}"
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "MIXED_RUN_ID" in _codes(evidence)


def test_protected_recovery_failed_is_unexpected() -> None:
    events = _copy(PROTECTED)
    _insert_event(
        events,
        "supervisor",
        1,
        "RECOVERY_FAILED",
        {
            "service": "fusion",
            "generation": 2,
            "reason": "budget_exhausted",
            "fault_id": "crash-1",
        },
        f.T0 + 1_150_000,
    )
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "UNEXPECTED_RECOVERY_FAILED" in _codes(evidence)


def test_missing_recovery_stable_is_reported_as_missing() -> None:
    events = _copy(PROTECTED)
    f.remove_event(events, "RECOVERY_STABLE")
    evidence = _run(events)
    assert evidence.verdict is c.Verdict.FAIL
    codes = _codes(evidence)
    assert "RECOVERY_NOT_STABLE" in codes
    assert not codes & {
        "RECOVERY_ATTRIBUTION",
        "RECOVERY_FAULT",
        "RECOVERY_GENERATION",
        "RECOVERY_SERVICE",
        "RECOVERY_SOURCE",
    }


@pytest.mark.parametrize("verdict", list(c.Verdict))
def test_verdict_round_trips(verdict: c.Verdict) -> None:
    assert json.loads(json.dumps({"verdict": verdict.value}))["verdict"] == verdict


DELAY_PROTECTED = f.delay_protected_events()
DELAY_UNPROTECTED = f.delay_unprotected_events()


def _delay_run(
    events: list[dict[str, object]], mode: str = "protected"
) -> RunEvidence:
    return _run(events, mode, f.delay_experiment(mode))


def test_valid_delay_protected_run_passes() -> None:
    evidence = _delay_run(DELAY_PROTECTED)
    assert evidence.verdict is c.Verdict.PASS
    assert evidence.reasons == ()
    assert evidence.metrics["control.deadline_miss_rate"] == "0"
    assert evidence.metrics["control.valid_output_rate"] == "1"
    assert evidence.metrics["derived.recovery_duration_ms"] == "322.1"
    assert "recovery.duration_ms" not in evidence.metrics
    assert _assertions(evidence) == {
        "control.deadline_miss_rate": "PASS",
        "control.valid_output_rate": "PASS",
        "telemetry.required_dropped": "PASS",
    }
    json.dumps(evidence.to_dict())


def test_valid_delay_unprotected_run_passes_with_advisory_failures() -> None:
    evidence = _delay_run(DELAY_UNPROTECTED, "unprotected")
    assert evidence.verdict is c.Verdict.PASS
    assert all(result.advisory for result in evidence.assertions)
    statuses = _assertions(evidence)
    assert statuses["control.deadline_miss_rate"] == "FAIL"
    assert statuses["control.valid_output_rate"] == "FAIL"
    assert statuses["telemetry.required_dropped"] == "PASS"
    assert "derived.recovery_duration_ms" not in evidence.metrics


def test_delay_experiment_path_is_loaded_and_transformed(tmp_path: Path) -> None:
    path = tmp_path / "delay.yaml"
    path.write_text(f.delay_yaml_text(), encoding="utf-8")
    protected = verify_run(f.wire(DELAY_PROTECTED), path, "protected")
    assert protected.verdict is c.Verdict.PASS
    unprotected = verify_run(f.wire(DELAY_UNPROTECTED), path, "unprotected")
    assert unprotected.verdict is c.Verdict.PASS


def test_delay_run_rejects_a_crash_experiment() -> None:
    evidence = verify_run(f.wire(DELAY_PROTECTED), f.experiment(), "protected")
    assert evidence.verdict is c.Verdict.INVALID


def test_delay_stale_reply_accepted_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    cycle = f.find(events, "CONTROL_CYCLE", cycle_index=110)
    cycle["data"]["output_mode"] = "NORMAL"
    cycle["data"]["output_valid"] = True
    cycle["data"]["speed_mm_s"] = 9000
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "STALE_REPLY_ACCEPTED" in _codes(evidence)


def test_delay_window_never_cleared_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    f.remove_event(events, "FAULT_CLEARED")
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "MISSING_FAULT_CLEARED" in _codes(evidence)


def test_delay_window_too_long_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    clear = f.find(events, "FAULT_CLEARED")
    clear["mono_us"] = f.T0 + 1_000_000 + 300_000 + 250_001
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "DELAY_WINDOW_TOO_LONG" in _codes(evidence)


def test_delay_window_shorter_than_delay_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    f.find(events, "FAULT_CLEARED")["mono_us"] = f.T0 + 1_000_000 + 10_000
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "DELAY_WINDOW_TOO_SHORT" in _codes(evidence)


def test_delay_fallback_absent_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    f.remove_event(events, "FALLBACK_ENTER")
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "MISSING_FALLBACK" in _codes(evidence)


def test_delay_premature_stable_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    f.find(events, "RECOVERY_STABLE")["mono_us"] = f.T0 + 1_301_000
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "PREMATURE_RECOVERY_STABLE" in _codes(evidence)


def test_delay_insufficient_stable_cycles_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    for event in events:
        if (
            event["kind"] == "CONTROL_CYCLE"
            and event["data"]["cycle_index"] >= 130
        ):
            event["data"]["output_mode"] = "DEGRADED"
            event["data"]["output_valid"] = True
            event["data"]["speed_mm_s"] = 0
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "INSUFFICIENT_STABLE_CYCLES" in _codes(evidence)


def test_delay_recovery_stable_requires_control_producer() -> None:
    events = _copy(DELAY_PROTECTED)
    stable = f.find(events, "RECOVERY_STABLE")
    _move_to_source(events, stable, "supervisor")
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_SOURCE" in _codes(evidence)


def test_delay_recovery_stable_rejects_a_foreign_fault_id() -> None:
    events = _copy(DELAY_PROTECTED)
    f.find(events, "RECOVERY_STABLE")["data"]["fault_id"] = "delay-2"
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_FAULT" in _codes(evidence)


def test_delay_recovery_stable_must_name_the_live_generation() -> None:
    events = _copy(DELAY_PROTECTED)
    f.find(events, "RECOVERY_STABLE")["data"]["generation"] = 2
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_GENERATION" in _codes(evidence)
    assert "MISSING_RECOVERY_STABLE" not in _codes(evidence)


def test_delay_duplicate_recovery_stable_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    stable = f.find(events, "RECOVERY_STABLE")
    _insert_event(
        events,
        "control",
        1,
        "RECOVERY_STABLE",
        copy.deepcopy(stable["data"]),
        stable["mono_us"] + 1,
    )
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "DUPLICATE_RECOVERY_STABLE" in _codes(evidence)


def test_delay_pre_fault_stable_is_not_attributed() -> None:
    events = _copy(DELAY_PROTECTED)
    _insert_event(
        events,
        "control",
        1,
        "RECOVERY_STABLE",
        {
            "service": "fusion",
            "generation": 1,
            "reason": "stable_cycles_3",
        },
        f.T0 + 100_000,
    )
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.PASS
    assert evidence.metrics["derived.recovery_duration_ms"] == "322.1"


def test_delay_process_exit_present_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    f.insert_supervisor(
        events,
        "PROCESS_EXITED",
        {"service": "fusion", "generation": 1, "pid": 103, "exit_status": 9},
        f.T0 + 1_400_000,
    )
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "UNEXPECTED_PROCESS_EXIT" in _codes(evidence)


def test_delay_clean_end_of_run_exits_pass() -> None:
    events = _copy(DELAY_PROTECTED)
    for service, pid in (("sensor", 101), ("control", 102), ("fusion", 103)):
        f.insert_supervisor(
            events,
            "PROCESS_EXITED",
            {
                "service": service,
                "generation": 1,
                "pid": pid,
                "exit_status": 0,
            },
            f.T0 + 1_999_000,
        )
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.PASS


def test_delay_fusion_exit_before_clear_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    f.insert_supervisor(
        events,
        "PROCESS_EXITED",
        {"service": "fusion", "generation": 1, "pid": 103, "exit_status": 0},
        f.T0 + 1_100_000,
    )
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "UNEXPECTED_PROCESS_EXIT" in _codes(evidence)


def test_delay_unexpected_recovery_started_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    f.insert_supervisor(
        events,
        "RECOVERY_STARTED",
        {
            "service": "fusion",
            "generation": 1,
            "reason": "unexpected",
            "fault_id": "delay-1",
        },
        f.T0 + 1_400_000,
    )
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "UNEXPECTED_RECOVERY" in _codes(evidence)


def test_delay_missing_failed_ipc_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    for event in events:
        if (
            event["kind"] == "IPC_RESULT"
            and event["source_id"] == "control"
            and event["data"]["result"] == "TIMEOUT"
        ):
            event["data"]["result"] = "OK"
            event["data"].pop("errno", None)
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "MISSING_FAILED_IPC" in _codes(evidence)


def test_delay_timeout_before_deadline_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    f.find(events, "IPC_RESULT", result="TIMEOUT")["data"]["elapsed_us"] = 1000
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "IPC_TIMEOUT_EARLY" in _codes(evidence)


def test_delay_missing_late_reply_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    late = sum(
        1
        for event in events
        if event["kind"] == "IPC_RESULT" and event["source_id"] == "fusion"
    )
    for _ in range(late):
        f.remove_event(events, "IPC_RESULT", source="fusion")
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "MISSING_LATE_REPLY" in _codes(evidence)


def test_delay_late_reply_past_bound_fails() -> None:
    events = _copy(DELAY_PROTECTED)
    target = next(
        event
        for event in events
        if event["kind"] == "IPC_RESULT"
        and event["source_id"] == "fusion"
        and event["data"]["result"] == "LATE_REPLY"
    )
    target["data"]["elapsed_us"] = 40_000
    evidence = _delay_run(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "DELAY_BOUND_EXCEEDED" in _codes(evidence)


def test_delay_unprotected_fallback_fails() -> None:
    events = _copy(DELAY_UNPROTECTED)
    f.insert_supervisor(
        events,
        "FALLBACK_ENTER",
        {"reason": "ipc_timeout", "service": "control", "cycle_index": 100},
        f.T0 + 1_200_000,
    )
    evidence = _delay_run(events, "unprotected")
    assert evidence.verdict is c.Verdict.FAIL
    assert "UNEXPECTED_FALLBACK" in _codes(evidence)


def test_delay_unprotected_recovery_event_fails() -> None:
    events = _copy(DELAY_UNPROTECTED)
    f.insert_supervisor(
        events,
        "RECOVERY_STABLE",
        {"service": "fusion", "generation": 1, "reason": "unexpected"},
        f.T0 + 1_400_000,
    )
    evidence = _delay_run(events, "unprotected")
    assert evidence.verdict is c.Verdict.FAIL
    assert "UNEXPECTED_RECOVERY" in _codes(evidence)


def test_delay_unprotected_late_completions_allowed() -> None:
    events = _copy(DELAY_UNPROTECTED)
    for cycle_index in (100, 105, 110):
        cycle = f.find(events, "CONTROL_CYCLE", cycle_index=cycle_index)
        cycle["data"]["output_mode"] = "NORMAL"
        cycle["data"]["output_valid"] = True
        cycle["data"]["speed_mm_s"] = 9000
    evidence = _delay_run(events, "unprotected")
    assert evidence.verdict is c.Verdict.PASS


def test_delay_unprotected_missing_unavailable_fails() -> None:
    events = _copy(DELAY_UNPROTECTED)
    for event in events:
        if (
            event["kind"] == "CONTROL_CYCLE"
            and event["data"]["output_mode"] == "UNAVAILABLE"
        ):
            event["data"]["output_mode"] = "NORMAL"
            event["data"]["output_valid"] = True
            event["data"]["speed_mm_s"] = 9000
    evidence = _delay_run(events, "unprotected")
    assert evidence.verdict is c.Verdict.FAIL
    assert "MISSING_UNAVAILABLE_OUTPUT" in _codes(evidence)


def test_delay_unprotected_ipc_latency_fails() -> None:
    events = _copy(DELAY_UNPROTECTED)
    f.find(events, "IPC_RESULT", result="TIMEOUT")["data"]["elapsed_us"] = 40_000
    evidence = _delay_run(events, "unprotected")
    assert evidence.verdict is c.Verdict.FAIL
    assert "IPC_LATENCY_EXCEEDED" in _codes(evidence)


def test_delay_unprotected_process_exit_fails() -> None:
    events = _copy(DELAY_UNPROTECTED)
    f.insert_supervisor(
        events,
        "PROCESS_EXITED",
        {"service": "fusion", "generation": 1, "pid": 103, "exit_status": 9},
        f.T0 + 1_400_000,
    )
    evidence = _delay_run(events, "unprotected")
    assert evidence.verdict is c.Verdict.FAIL
    assert "UNEXPECTED_PROCESS_EXIT" in _codes(evidence)


# ---------------------------------------------------------------------------
# T10: no-fault baseline and restart-budget exhaustion


def _run_baseline(
    events: list[dict[str, object]],
    mode: str = "protected",
) -> RunEvidence:
    return verify_run(f.wire(events), f.baseline_experiment(), mode)


def test_fault_free_baseline_passes() -> None:
    events = f.baseline_events()
    evidence = _run_baseline(events)
    assert evidence.verdict is c.Verdict.PASS
    assert evidence.reasons == ()
    assert evidence.metrics["control.deadline_miss_rate"] == "0"
    assert evidence.metrics["control.valid_output_rate"] == "1"
    assert evidence.metrics["recovery.duration_ms"] is None


def test_fault_free_unprotected_baseline_passes_with_advisory_assertions() -> None:
    evidence = verify_run(
        f.wire(f.baseline_events(c.unprotected_comparison(f.baseline_experiment()))),
        f.baseline_experiment(),
        "unprotected",
    )
    assert evidence.verdict is c.Verdict.PASS
    assert all(result.advisory for result in evidence.assertions)


def test_baseline_fallback_event_fails() -> None:
    events = _copy(f.baseline_events())
    f.insert_supervisor(
        events,
        "FALLBACK_ENTER",
        {"reason": "no_sample", "service": "control", "cycle_index": 10},
        f.T0 + 100_500,
    )
    evidence = _run_baseline(events)
    assert evidence.verdict is c.Verdict.FAIL
    assert "UNEXPECTED_FALLBACK" in _codes(evidence)


def test_baseline_second_generation_is_invalid() -> None:
    events = _copy(f.baseline_events())
    f.insert_supervisor(
        events,
        "PROCESS_STARTED",
        {"service": "fusion", "generation": 2, "pid": 104},
        f.T0 + 1_500_000,
    )
    evidence = _run_baseline(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert _codes(evidence) & {"FUSION_GENERATION_COUNT", "MISSING_SOURCE_SUMMARY"}


def test_fault_free_experiment_rejects_fault_events() -> None:
    events = _copy(f.baseline_events())
    f.insert_supervisor(
        events,
        "FAULT_APPLIED",
        {
            "fault_id": "crash-1",
            "type": "process_crash",
            "target": "fusion",
            "reason": "fault_applied",
            "actual_time_us": f.T0 + 1_000_000,
        },
        f.T0 + 1_000_000,
    )
    evidence = _run_baseline(events)
    assert evidence.verdict is c.Verdict.INVALID
    assert "FAULT_IN_BASELINE" in _codes(evidence)


def test_restart_exhaust_chain_passes() -> None:
    events = f.exhaust_events()
    evidence = verify_run(f.wire(events), f.exhaust_experiment(), "protected")
    assert evidence.verdict is c.Verdict.PASS
    assert evidence.reasons == ()
    assert evidence.metrics["control.valid_output_rate"] == "1"
    assert evidence.metrics["recovery.duration_ms"] is None


def test_restart_exhaust_missing_latch_fails() -> None:
    events = _copy(f.exhaust_events())
    for event in events:
        if (
            event["kind"] == "HEALTH_CHANGED"
            and event["data"].get("state") == "LATCHED_FAILED"
        ):
            event["data"]["state"] = "EXITED"
    evidence = verify_run(f.wire(events), f.exhaust_experiment(), "protected")
    assert evidence.verdict is c.Verdict.FAIL
    assert "MISSING_LATCHED_FAILED" in _codes(evidence)


def test_restart_exhaust_fifth_generation_invalid() -> None:
    events = _copy(f.exhaust_events())
    f.insert_supervisor(
        events,
        "PROCESS_STARTED",
        {"service": "fusion", "generation": 5, "pid": 205},
        f.T0 + 2_400_000,
    )
    evidence = verify_run(f.wire(events), f.exhaust_experiment(), "protected")
    assert evidence.verdict is c.Verdict.INVALID
    assert _codes(evidence) & {"RESTART_GENERATION_SEQUENCE", "MISSING_SOURCE_SUMMARY"}


def test_restart_exhaust_accepts_control_stable_without_fault_id() -> None:
    events = _copy(f.exhaust_events())
    _insert_event(
        events,
        "control",
        1,
        "RECOVERY_STABLE",
        {
            "service": "fusion",
            "generation": 2,
            "reason": "stable_cycles_3",
        },
        f.T0 + 1_200_000,
    )
    evidence = verify_run(f.wire(events), f.exhaust_experiment(), "protected")
    assert evidence.verdict is c.Verdict.PASS
    assert evidence.reasons == ()


def test_restart_exhaust_duplicate_stable_fails() -> None:
    events = _copy(f.exhaust_events())
    for offset in (200_000, 210_000):
        _insert_event(
            events,
            "control",
            1,
            "RECOVERY_STABLE",
            {
                "service": "fusion",
                "generation": 2,
                "reason": "stable_cycles_3",
            },
            f.T0 + 1_000_000 + offset,
        )
    evidence = verify_run(f.wire(events), f.exhaust_experiment(), "protected")
    assert evidence.verdict is c.Verdict.FAIL
    assert "DUPLICATE_RECOVERY_STABLE" in _codes(evidence)


def test_restart_exhaust_recovery_started_fault_id_must_match() -> None:
    events = _copy(f.exhaust_events())
    f.find(events, "RECOVERY_STARTED", generation=2)["data"]["fault_id"] = "crash-2"
    evidence = verify_run(f.wire(events), f.exhaust_experiment(), "protected")
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_FAULT" in _codes(evidence)


def test_restart_exhaust_recovery_failed_requires_supervisor() -> None:
    events = _copy(f.exhaust_events())
    failed = f.find(events, "RECOVERY_FAILED")
    _move_to_source(events, failed, "control")
    evidence = verify_run(f.wire(events), f.exhaust_experiment(), "protected")
    assert evidence.verdict is c.Verdict.INVALID
    assert "RECOVERY_SOURCE" in _codes(evidence)


def test_restart_exhaust_stale_normal_output_fails() -> None:
    events = _copy(f.exhaust_events())
    cycles = [
        event
        for event in events
        if event["kind"] == "CONTROL_CYCLE"
    ]
    cycles[-1]["data"]["output_mode"] = "NORMAL"
    cycles[-1]["data"]["speed_mm_s"] = 9000
    evidence = verify_run(f.wire(events), f.exhaust_experiment(), "protected")
    assert evidence.verdict is c.Verdict.FAIL
    assert "STALE_GENERATION_OUTPUT" in _codes(evidence)
