"""Causal graph tests.

The historical cases read real raw logs bundled under ``artifacts/`` in
read-only mode.  They are HOST_ONLY analyses of the recorded QNX event
streams, never live QNX executions.  If the bundle is absent the historical
tests skip with an explicit reason instead of fabricating evidence.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

from resiliencelab import contracts as c
from resiliencelab.causality import (
    CausalGraphError,
    build_graph,
)

ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / "artifacts" / "matrix" / "20261205T170231Z-b4ac436f"
PROTECTED_RUN = "a937d167-7e31-4b15-ba37-014db749d5ac"  # C02 r1 fusion-crash
UNPROTECTED_RUN = "18454922-bfd9-48da-8aff-15559757048d"  # C01 r1 fusion-crash
DELAY_RUN = "059318a9-c28b-4961-967d-ef86316dfe16"  # D02 r1 fusion-delay

RUN_ID = "11111111-2222-4333-8444-555555555555"
BOOT_ID = "22222222-3333-4444-8555-666666666666"
OTHER_RUN_ID = "33333333-4444-4555-8666-777777777777"
REQUEST_ID = "abcdef01-2345-4678-9abc-def012345678"
CONFIG_HASH = "0" * 64


# ---------------------------------------------------------------------------
# Historical helpers


def _load_run(run_id: str) -> list[c.Event]:
    path = MATRIX / "runs" / run_id / "events.ndjson"
    if not path.exists():
        pytest.skip(f"historical raw log is absent: {path}")
    events = [
        c.parse_event(line)
        for line in path.read_bytes().splitlines()
        if line.strip()
    ]
    if not events:
        pytest.skip(f"historical raw log is empty: {path}")
    return events


@pytest.fixture(scope="module")
def protected_events() -> list[c.Event]:
    return _load_run(PROTECTED_RUN)


@pytest.fixture(scope="module")
def unprotected_events() -> list[c.Event]:
    return _load_run(UNPROTECTED_RUN)


def _nodes(graph: dict[str, Any], kind: str | None = None) -> list[dict[str, Any]]:
    return [
        node
        for node in graph["nodes"]
        if kind is None or node["kind"] == kind
    ]


def _edge(
    graph: dict[str, Any],
    source: str,
    target: str,
    relation: str | None = None,
    basis: str | None = None,
) -> dict[str, Any] | None:
    for edge in graph["edges"]:
        if edge["source"] != source or edge["target"] != target:
            continue
        if relation is not None and edge["relation"] != relation:
            continue
        if basis is not None and edge["basis"] != basis:
            continue
        return edge
    return None


# ---------------------------------------------------------------------------
# Historical real logs


def test_protected_crash_real_log_chain(protected_events: list[c.Event]) -> None:
    graph = build_graph(protected_events, run_id=PROTECTED_RUN).to_dict()
    assert graph["integrity"] == "complete"
    ids = {event.event_id for event in protected_events}

    fault = next(
        node
        for node in _nodes(graph, "fault_event")
        if node["label"] == "crash-1"
    )
    fallback = next(
        node
        for node in _nodes(graph, "fallback_event")
        if node["attributes"]["phase"] == "enter"
    )
    restart = next(node for node in _nodes(graph, "restart_event"))
    recovery_stable = next(
        node
        for node in _nodes(graph, "recovery_event")
        if node["attributes"]["phase"] == "stable"
    )
    recovery_started = next(
        node
        for node in _nodes(graph, "recovery_event")
        if node["attributes"]["phase"] == "started"
    )

    assert restart["service"] == "fusion"
    assert restart["generation"] == 2
    assert recovery_stable["service"] == "fusion"
    assert recovery_stable["generation"] == 2

    first = _edge(graph, fault["node_id"], fallback["node_id"], "mitigation")
    second = _edge(
        graph, fallback["node_id"], restart["node_id"], "mitigation"
    )
    third = _edge(
        graph,
        restart["node_id"],
        recovery_stable["node_id"],
        "explicit_dependency",
        "confirmed",
    )
    explicit_fault = _edge(
        graph,
        fault["node_id"],
        recovery_started["node_id"],
        "explicit_dependency",
        "confirmed",
    )
    for edge in (first, second, third, explicit_fault):
        assert edge is not None
        assert edge["evidence"]
        assert all(item["event_id"] in ids for item in edge["evidence"])
        assert all(item["seq"] > 0 for item in edge["evidence"])

    # The whole protected chain is connected fault -> fallback -> restart ->
    # recovery, with the recovery citing the restart generation.
    assert first["basis"] == "rule_inferred"
    assert second["basis"] == "rule_inferred"
    assert third["evidence"]
    assert explicit_fault["evidence"]


def test_unprotected_crash_real_log_has_no_mitigation(
    unprotected_events: list[c.Event],
) -> None:
    graph = build_graph(unprotected_events, run_id=UNPROTECTED_RUN).to_dict()
    assert graph["integrity"] == "complete"
    kinds = {node["kind"] for node in graph["nodes"]}
    assert "fallback_event" not in kinds
    assert "restart_event" not in kinds
    assert "recovery_event" not in kinds
    relations = {edge["relation"] for edge in graph["edges"]}
    assert "mitigation" not in relations
    assert "observed_propagation" not in relations
    assert not any(
        edge["basis"] == "temporal_only" for edge in graph["edges"]
    )


def test_real_graph_is_deterministic_and_json_serializable(
    protected_events: list[c.Event],
) -> None:
    first = build_graph(protected_events, run_id=PROTECTED_RUN).to_dict()
    second = build_graph(
        list(reversed(protected_events)), run_id=PROTECTED_RUN
    ).to_dict()
    assert first == second
    json.dumps(first)


def test_delay_run_recovery_stays_on_same_generation() -> None:
    events = _load_run(DELAY_RUN)
    graph = build_graph(events, run_id=DELAY_RUN).to_dict()
    fault = next(node for node in _nodes(graph, "fault_event"))
    recovery = next(
        node
        for node in _nodes(graph, "recovery_event")
        if node["attributes"]["phase"] == "stable"
    )
    assert fault["attributes"]["type"] == "ipc_delay"
    assert recovery["generation"] == 1
    assert _edge(graph, fault["node_id"], recovery["node_id"], "mitigation")
    assert not _nodes(graph, "restart_event")


# ---------------------------------------------------------------------------
# Synthetic fixtures (clearly hand-built; no QNX evidence implied)


class _Stream:
    """Build contract-valid synthetic events with contiguous sequences."""

    def __init__(self, run_id: str = RUN_ID) -> None:
        self.run_id = run_id
        self._sequence: dict[tuple[str, int], int] = defaultdict(int)
        self.events: list[c.Event] = []

    def add(
        self,
        kind: str,
        data: dict[str, Any],
        *,
        source: str = "supervisor",
        generation: int = 1,
        mono_us: int,
        seq: int | None = None,
    ) -> c.Event:
        key = (source, generation)
        if seq is None:
            seq = self._sequence[key] + 1
        self._sequence[key] = max(self._sequence[key], seq)
        envelope = {
            "schema_version": 1,
            "event_id": f"{self.run_id}/{source}/{generation}/{seq}",
            "run_id": self.run_id,
            "target_boot_id": BOOT_ID,
            "source_id": source,
            "generation": generation,
            "seq": seq,
            "mono_us": mono_us,
            "kind": kind,
            "severity": "INFO",
            "data": data,
        }
        event = c.parse_event(json.dumps(envelope).encode("utf-8"))
        self.events.append(event)
        return event


def _run_start(mode: str = "protected") -> dict[str, Any]:
    return {
        "config_hash": CONFIG_HASH,
        "mode": mode,
        "start_us": 1000,
        "duration_us": 12000,
        "expected_sources": ["fusion", "control", "supervisor"],
        "environment_id": "qnx-native-vm",
    }


def _run_end() -> dict[str, Any]:
    return {
        "status": "COMPLETED",
        "end_us": 20000,
        "cleanup_ok": True,
        "expected_cycles": 0,
        "source_summaries": [
            {
                "source_id": "supervisor",
                "first_seq": 1,
                "last_seq": 1,
                "produced": 0,
                "dropped": 0,
                "generation": 1,
            }
        ],
    }


def _start(stream: _Stream, *, mode: str = "protected") -> None:
    stream.add("RUN_START", _run_start(mode), mono_us=1000)
    stream.add(
        "PROCESS_STARTED",
        {"service": "fusion", "generation": 1, "pid": 101},
        mono_us=1000,
    )
    stream.add(
        "PROCESS_STARTED",
        {"service": "control", "generation": 1, "pid": 102},
        mono_us=1000,
    )


def _crash_fault(
    stream: _Stream, fault_id: str = "crash-1", applied_us: int = 3000
) -> None:
    stream.add(
        "FAULT_REQUESTED",
        {
            "fault_id": fault_id,
            "type": "process_crash",
            "target": "fusion",
            "reason": "fault_scheduled",
        },
        mono_us=applied_us - 1000,
    )
    stream.add(
        "FAULT_APPLIED",
        {
            "fault_id": fault_id,
            "type": "process_crash",
            "target": "fusion",
            "reason": "fault_applied",
            "actual_time_us": applied_us,
        },
        mono_us=applied_us,
    )


def _fallback(
    stream: _Stream,
    kind: str,
    *,
    cycle: int,
    mono_us: int,
    service: str = "control",
    reason: str = "peer_gone",
) -> None:
    stream.add(
        kind,
        {"reason": reason, "service": service, "cycle_index": cycle},
        source="control",
        mono_us=mono_us,
    )


def _recovery(
    stream: _Stream,
    kind: str,
    *,
    generation: int,
    mono_us: int,
    service: str = "fusion",
    fault_id: str | None = None,
) -> None:
    data: dict[str, Any] = {
        "service": service,
        "generation": generation,
        "reason": "stable_cycles_3",
    }
    if fault_id is not None:
        data["fault_id"] = fault_id
    stream.add(kind, data, mono_us=mono_us)


def _chain(
    *,
    stable: bool = True,
    restart_generation: int = 2,
    exit_mono: int = 4500,
    stable_generation: int = 2,
) -> _Stream:
    stream = _Stream()
    _start(stream)
    _crash_fault(stream)
    _fallback(stream, "FALLBACK_ENTER", cycle=1, mono_us=4000)
    stream.add(
        "PROCESS_EXITED",
        {
            "service": "fusion",
            "generation": 1,
            "pid": 101,
            "exit_status": 9,
        },
        mono_us=exit_mono,
    )
    stream.add(
        "PROCESS_STARTED",
        {
            "service": "fusion",
            "generation": restart_generation,
            "pid": 201,
        },
        mono_us=5000,
    )
    _recovery(
        stream,
        "RECOVERY_STARTED",
        generation=restart_generation,
        mono_us=5100,
        fault_id="crash-1",
    )
    if stable:
        _recovery(
            stream,
            "RECOVERY_STABLE",
            generation=stable_generation,
            mono_us=6000,
        )
        _fallback(stream, "FALLBACK_EXIT", cycle=2, mono_us=6000)
    stream.add("RUN_END", _run_end(), mono_us=7000)
    return stream


def _node_by_kind(
    graph: dict[str, Any], kind: str, phase: str | None = None
) -> dict[str, Any]:
    for node in _nodes(graph, kind):
        if phase is None or node["attributes"].get("phase") == phase:
            return node
    raise AssertionError(f"no {kind} node with phase {phase!r}")


def test_synthetic_complete_chain_is_confirmed_where_correlated() -> None:
    graph = build_graph(_chain().events, run_id=RUN_ID).to_dict()
    assert graph["integrity"] == "complete"
    assert graph["warnings"] == []

    fault = _node_by_kind(graph, "fault_event")
    fallback = _node_by_kind(graph, "fallback_event", "enter")
    restart = _node_by_kind(graph, "restart_event")
    started = _node_by_kind(graph, "recovery_event", "started")
    stable = _node_by_kind(graph, "recovery_event", "stable")

    assert _edge(graph, fault["node_id"], fallback["node_id"], "mitigation")
    assert _edge(graph, fallback["node_id"], restart["node_id"], "mitigation")
    assert _edge(
        graph,
        restart["node_id"],
        stable["node_id"],
        "explicit_dependency",
        "confirmed",
    )
    assert _edge(
        graph,
        fault["node_id"],
        started["node_id"],
        "explicit_dependency",
        "confirmed",
    )
    assert _edge(
        graph,
        started["node_id"],
        stable["node_id"],
        "explicit_dependency",
        "confirmed",
    )

    for edge in graph["edges"]:
        if edge["basis"] == "confirmed":
            assert edge["relation"] in (
                "explicit_dependency",
                "request_response",
            )
            assert edge["confidence"] == 1.0
            assert edge["rule"] is None
        if edge["basis"] == "temporal_only":
            assert edge["relation"] == "temporal_association"
            assert edge["confidence"] <= 0.2
            assert edge["rule"] is None


def test_temporal_edge_never_claims_causation() -> None:
    stream = _chain()
    stream.add(
        "CONTROL_CYCLE",
        {
            "cycle_index": 9,
            "release_us": 6000,
            "start_us": 6100,
            "finish_us": 6600,
            "deadline_us": 6200,
            "output_mode": "NORMAL",
            "output_valid": True,
        },
        source="control",
        mono_us=6600,
    )
    graph = build_graph(stream.events, run_id=RUN_ID).to_dict()
    temporal = [
        edge for edge in graph["edges"] if edge["basis"] == "temporal_only"
    ]
    assert temporal
    for edge in temporal:
        assert edge["relation"] == "temporal_association"
        assert edge["rule"] is None
        assert edge["confidence"] <= 0.2
        assert edge["evidence"]
    assert not any(
        edge["relation"] == "temporal_association" and edge["basis"] != "temporal_only"
        for edge in graph["edges"]
    )


def test_stale_process_exit_is_not_cited() -> None:
    stream = _chain(exit_mono=1500)  # exit precedes the fault
    graph = build_graph(stream.events, run_id=RUN_ID).to_dict()
    stale_id = next(
        event.event_id
        for event in stream.events
        if event.kind == "PROCESS_EXITED"
    )
    fault = _node_by_kind(graph, "fault_event")
    restart = _node_by_kind(graph, "restart_event")
    edge = _edge(
        graph, fault["node_id"], restart["node_id"], "observed_propagation"
    )
    assert edge is not None
    assert stale_id not in {item["event_id"] for item in edge["evidence"]}
    for candidate in graph["edges"]:
        assert stale_id not in {
            item["event_id"] for item in candidate["evidence"]
        }


def test_previous_generation_recovery_is_not_linked() -> None:
    stream = _Stream()
    _start(stream)
    stream.add(
        "PROCESS_STARTED",
        {"service": "fusion", "generation": 2, "pid": 202},
        mono_us=2000,
    )
    _crash_fault(stream)
    stream.add(
        "PROCESS_EXITED",
        {
            "service": "fusion",
            "generation": 2,
            "pid": 202,
            "exit_status": 9,
        },
        mono_us=4500,
    )
    stream.add(
        "PROCESS_STARTED",
        {"service": "fusion", "generation": 3, "pid": 303},
        mono_us=5000,
    )
    _fallback(stream, "FALLBACK_ENTER", cycle=1, mono_us=4000)
    _recovery(stream, "RECOVERY_STABLE", generation=2, mono_us=6000)
    _recovery(
        stream,
        "RECOVERY_STARTED",
        generation=2,
        mono_us=6100,
        fault_id="crash-1",
    )
    _fallback(stream, "FALLBACK_EXIT", cycle=2, mono_us=6200)
    stream.add("RUN_END", _run_end(), mono_us=7000)

    graph = build_graph(stream.events, run_id=RUN_ID).to_dict()
    fault = _node_by_kind(graph, "fault_event")
    stale = _node_by_kind(graph, "recovery_event", "stable")
    stale_started = _node_by_kind(graph, "recovery_event", "started")
    assert stale["generation"] == 2
    assert stale_started["generation"] == 2
    assert _edge(graph, fault["node_id"], stale["node_id"]) is None
    assert _edge(graph, fault["node_id"], stale_started["node_id"]) is None
    assert any(
        warning["code"] == "RECOVERY_GENERATION_MISMATCH"
        for warning in graph["warnings"]
    )
    assert not any(
        edge["target"] == stale["node_id"] for edge in graph["edges"]
    )


def test_missing_restart_blocks_crash_recovery_edge() -> None:
    stream = _Stream()
    _start(stream)
    _crash_fault(stream)
    _fallback(stream, "FALLBACK_ENTER", cycle=1, mono_us=4000)
    _recovery(stream, "RECOVERY_STABLE", generation=2, mono_us=6000)
    stream.add("RUN_END", _run_end(), mono_us=7000)

    graph = build_graph(stream.events, run_id=RUN_ID).to_dict()
    fault = _node_by_kind(graph, "fault_event")
    stable = _node_by_kind(graph, "recovery_event", "stable")
    assert _edge(graph, fault["node_id"], stable["node_id"]) is None
    assert not any(
        edge["target"] == stable["node_id"] for edge in graph["edges"]
    )
    assert any(
        warning["code"] == "MISSING_RESTART"
        for warning in graph["warnings"]
    )


def test_duplicate_recovery_yields_one_edge_and_warning() -> None:
    stream = _chain()
    _recovery(stream, "RECOVERY_STABLE", generation=2, mono_us=6500)
    graph = build_graph(stream.events, run_id=RUN_ID).to_dict()
    fault = _node_by_kind(graph, "fault_event")
    stables = _nodes(graph, "recovery_event")
    stables = [node for node in stables if node["attributes"]["phase"] == "stable"]
    assert len(stables) == 2
    linked = [
        node
        for node in stables
        if _edge(graph, fault["node_id"], node["node_id"], "mitigation")
    ]
    unlinked = [node for node in stables if node not in linked]
    assert len(linked) == 1
    assert len(unlinked) == 1
    assert not any(
        edge["target"] == unlinked[0]["node_id"] for edge in graph["edges"]
    )
    assert any(
        warning["code"] == "DUPLICATE_RECOVERY"
        for warning in graph["warnings"]
    )


def test_missing_recovery_warns_without_recovery_edge() -> None:
    stream = _chain(stable=False)
    graph = build_graph(stream.events, run_id=RUN_ID).to_dict()
    assert any(
        warning["code"] == "MISSING_RECOVERY"
        for warning in graph["warnings"]
    )
    assert not [
        node
        for node in _nodes(graph, "recovery_event")
        if node["attributes"]["phase"] == "stable"
    ]
    assert not any(
        edge["relation"] == "mitigation" and "recovery" in edge["target"]
        for edge in graph["edges"]
    )


def test_duplicate_fault_applied_yields_no_fault_edges() -> None:
    stream = _Stream()
    _start(stream)
    _crash_fault(stream)
    stream.add(
        "FAULT_APPLIED",
        {
            "fault_id": "crash-1",
            "type": "process_crash",
            "target": "fusion",
            "reason": "fault_applied",
            "actual_time_us": 3100,
        },
        mono_us=3100,
    )
    _fallback(stream, "FALLBACK_ENTER", cycle=1, mono_us=4000)
    stream.add(
        "PROCESS_STARTED",
        {"service": "fusion", "generation": 2, "pid": 201},
        mono_us=5000,
    )
    _recovery(
        stream,
        "RECOVERY_STARTED",
        generation=2,
        mono_us=5100,
        fault_id="crash-1",
    )
    _recovery(stream, "RECOVERY_STABLE", generation=2, mono_us=6000)
    stream.add("RUN_END", _run_end(), mono_us=7000)

    graph = build_graph(stream.events, run_id=RUN_ID).to_dict()
    assert any(
        warning["code"] == "DUPLICATE_FAULT_APPLIED"
        for warning in graph["warnings"]
    )
    fault = _node_by_kind(graph, "fault_event")
    assert not any(edge["source"] == fault["node_id"] for edge in graph["edges"])


def test_multi_episode_attribution_does_not_cross() -> None:
    stream = _Stream()
    _start(stream)
    _crash_fault(stream, fault_id="crash-1", applied_us=3000)
    _fallback(stream, "FALLBACK_ENTER", cycle=1, mono_us=4000)
    stream.add(
        "PROCESS_STARTED",
        {"service": "fusion", "generation": 2, "pid": 202},
        mono_us=5000,
    )
    _recovery(stream, "RECOVERY_STABLE", generation=2, mono_us=6000)
    _fallback(stream, "FALLBACK_EXIT", cycle=2, mono_us=6000)

    _crash_fault(stream, fault_id="crash-2", applied_us=9000)
    _fallback(stream, "FALLBACK_ENTER", cycle=3, mono_us=10000)
    stream.add(
        "PROCESS_STARTED",
        {"service": "fusion", "generation": 3, "pid": 303},
        mono_us=11000,
    )
    _recovery(stream, "RECOVERY_STABLE", generation=3, mono_us=12000)
    _fallback(stream, "FALLBACK_EXIT", cycle=4, mono_us=12000)
    stream.add("RUN_END", _run_end(), mono_us=15000)

    graph = build_graph(stream.events, run_id=RUN_ID).to_dict()
    faults = {
        node["label"]: node for node in _nodes(graph, "fault_event")
    }
    stables = {
        node["generation"]: node
        for node in _nodes(graph, "recovery_event")
        if node["attributes"]["phase"] == "stable"
    }
    assert _edge(
        graph,
        faults["crash-1"]["node_id"],
        stables[2]["node_id"],
        "mitigation",
    )
    assert _edge(
        graph,
        faults["crash-2"]["node_id"],
        stables[3]["node_id"],
        "mitigation",
    )
    assert _edge(
        graph, faults["crash-1"]["node_id"], stables[3]["node_id"]
    ) is None
    assert _edge(
        graph, faults["crash-2"]["node_id"], stables[2]["node_id"]
    ) is None


def test_invalid_report_marks_graph_incomplete() -> None:
    stream = _chain()
    report = {
        "run_id": RUN_ID,
        "verdict": "INVALID",
        "state": "ERROR",
        "assertions": [],
    }
    graph = build_graph(stream.events, report=report, run_id=RUN_ID).to_dict()
    assert graph["integrity"] == "incomplete"
    codes = {warning["code"] for warning in graph["warnings"]}
    assert "REPORT_INVALID" in codes
    assert "REPORT_NOT_COMPLETED" in codes


def test_completed_pass_report_keeps_graph_complete() -> None:
    stream = _chain()
    report = {
        "run_id": RUN_ID,
        "verdict": "PASS",
        "state": "COMPLETED",
        "assertions": [],
    }
    graph = build_graph(stream.events, report=report, run_id=RUN_ID).to_dict()
    assert graph["integrity"] == "complete"


def test_event_from_another_run_is_excluded() -> None:
    stream = _chain()
    foreign = _Stream(run_id=OTHER_RUN_ID)
    foreign.add(
        "FAULT_APPLIED",
        {
            "fault_id": "crash-9",
            "type": "process_crash",
            "target": "fusion",
            "reason": "fault_applied",
            "actual_time_us": 3000,
        },
        mono_us=3000,
    )
    graph = build_graph(
        [*stream.events, *foreign.events], run_id=RUN_ID
    ).to_dict()
    assert graph["integrity"] == "incomplete"
    codes = {warning["code"] for warning in graph["warnings"]}
    assert "EVENT_RUN_MISMATCH" in codes
    assert all(
        node["label"] != "crash-9" for node in _nodes(graph, "fault_event")
    )


def test_duplicate_event_line_does_not_duplicate_edges() -> None:
    stream = _chain()
    baseline = build_graph(stream.events, run_id=RUN_ID).to_dict()
    duplicated = build_graph(
        [*stream.events, stream.events[0]], run_id=RUN_ID
    ).to_dict()
    assert any(
        warning["code"] == "DUPLICATE_EVENT"
        for warning in duplicated["warnings"]
    )
    assert {edge["edge_id"] for edge in baseline["edges"]} == {
        edge["edge_id"] for edge in duplicated["edges"]
    }
    assert duplicated["integrity"] == "complete"


def test_late_cycle_with_failed_ipc_result_propagates() -> None:
    stream = _Stream()
    stream.add("RUN_START", _run_start(), mono_us=1000)
    stream.add(
        "PROCESS_STARTED",
        {"service": "control", "generation": 1, "pid": 102},
        mono_us=1000,
    )
    result = stream.add(
        "IPC_RESULT",
        {
            "request_id": REQUEST_ID,
            "peer": "fusion",
            "elapsed_us": 50,
            "result": "TIMEOUT",
            "errno": 110,
        },
        source="control",
        mono_us=1000,
    )
    cycle = stream.add(
        "CONTROL_CYCLE",
        {
            "cycle_index": 0,
            "release_us": 1000,
            "start_us": 1000,
            "finish_us": 1200,
            "deadline_us": 1100,
            "output_mode": "NORMAL",
            "output_valid": True,
            "request_id": REQUEST_ID,
        },
        source="control",
        mono_us=1200,
    )
    stream.add("RUN_END", _run_end(), mono_us=2000)

    graph = build_graph(stream.events, run_id=RUN_ID).to_dict()
    deadline = _node_by_kind(graph, "deadline_violation")
    ipc = next(node for node in _nodes(graph, "ipc_request"))
    edge = _edge(
        graph,
        ipc["node_id"],
        deadline["node_id"],
        "observed_propagation",
    )
    assert edge is not None
    assert edge["basis"] == "rule_inferred"
    assert edge["rule"] == "failed_ipc_result_before_late_cycle"
    evidence_ids = {item["event_id"] for item in edge["evidence"]}
    assert result.event_id in evidence_ids
    assert cycle.event_id in evidence_ids


def test_bad_inputs_are_rejected() -> None:
    with pytest.raises(CausalGraphError):
        build_graph([b"{}"], run_id=RUN_ID)
    with pytest.raises(CausalGraphError):
        build_graph([object()], run_id=RUN_ID)  # type: ignore[list-item]
    with pytest.raises(CausalGraphError):
        build_graph([], run_id="")
