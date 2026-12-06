"""Causal dependency graph over a run's validated v1 event stream.

The graph is built only from contract event models (the frozen NDJSON surface
parsed through :func:`contracts.parse_event` or loaded from ``RunStore``).  It
never parses raw bytes itself, so the v1 parsing rules stay in one place.

Edges are graded by how the link is known:

``confirmed``
    The two endpoints share an explicit correlation id carried by the events:
    a fault id, an IPC request id, or a service generation (+ run id).
``rule_inferred``
    A named, deterministic rule matched (for example "the fault target exited
    after the fault was applied").  The rule name is stored on the edge.
``temporal_only``
    The events merely fall inside a bounded time window.  These edges never
    claim causation, always use ``relation="temporal_association"`` and are
    never upgraded to a stronger basis.

The recovery-to-fault association deliberately reuses the verifier's candidate
filtering rules from :mod:`metrics` (single run id, monotonic ordering, and the
fact that a recovered service generation must be the generation that was
restarted).  It never links a recovery event across a mismatched run id or
service generation.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Mapping

from . import contracts as c

__all__ = [
    "BASES",
    "NODE_KINDS",
    "RELATIONS",
    "CausalEdge",
    "CausalGraph",
    "CausalGraphError",
    "CausalNode",
    "EvidenceRef",
    "GraphWarning",
    "build_graph",
]

NODE_KINDS = (
    "service",
    "thread",
    "ipc_request",
    "fault_event",
    "deadline_violation",
    "fallback_event",
    "restart_event",
    "recovery_event",
)

RELATIONS = (
    "explicit_dependency",
    "request_response",
    "observed_propagation",
    "mitigation",
    "temporal_association",
)

BASES = ("confirmed", "rule_inferred", "temporal_only")

#: Temporal edges are only considered inside this window after a fault.
TEMPORAL_WINDOW_US = 60_000_000
#: Upper bound on temporal neighbours per fault episode (keeps graphs bounded).
MAX_TEMPORAL_NEIGHBOURS = 8

_BASE_CONFIDENCE = {
    "confirmed": 1.0,
    "rule_inferred": 0.75,
    "temporal_only": 0.2,
}

_RULE_CONFIDENCE = {
    "fault_target_process_exit": 0.8,
    "restart_of_fault_target_after_exit": 0.75,
    "fallback_after_fault_target_loss": 0.8,
    "fallback_after_ipc_delay": 0.8,
    "restart_after_fallback": 0.8,
    "stable_recovery_follows_fault": 0.7,
    "stable_recovery_after_delay_clear": 0.7,
    "recovery_started_after_fault": 0.7,
    "recovery_failed_after_fault": 0.7,
    "fallback_exit_after_recovery_stable": 0.8,
    "failed_ipc_result_before_late_cycle": 0.6,
    "ipc_elapsed_exceeds_cycle_budget": 0.6,
}

_INTEGRITY_WARNINGS = {
    "EVENT_RUN_MISMATCH",
    "SEQ_GAP",
    "MISSING_RUN_START",
    "DUPLICATE_RUN_START",
    "MISSING_RUN_END",
    "DUPLICATE_RUN_END",
    "RUN_NOT_COMPLETED",
    "CLEANUP_NOT_OK",
    "MIXED_BOOT_ID",
    "REPORT_INVALID",
    "REPORT_RUN_MISMATCH",
    "REPORT_NOT_COMPLETED",
}


class CausalGraphError(ValueError):
    """Raised when a graph cannot be built from the supplied inputs."""


def _text(value: Any) -> str | None:
    """Return the plain string value of an enum/str field."""
    if value is None:
        return None
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


def _attr(data: Any, name: str, default: Any = None) -> Any:
    """Read *name* from a contract data model or a plain mapping."""
    if isinstance(data, Mapping):
        return data.get(name, default)
    return getattr(data, name, default)


def _event_time(event: c.EventEnvelope) -> int:
    return int(event.mono_us)


def _event_seq(event: c.EventEnvelope) -> int:
    return int(event.seq)


@dataclass(frozen=True)
class EvidenceRef:
    """One real event cited by a node or edge."""

    event_id: str
    seq: int
    source_id: str
    kind: str
    mono_us: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "seq": self.seq,
            "source_id": self.source_id,
            "kind": self.kind,
            "mono_us": self.mono_us,
        }


@dataclass(frozen=True)
class CausalNode:
    """A typed graph node derived from one or more real events."""

    node_id: str
    kind: str
    label: str
    service: str | None = None
    generation: int | None = None
    event_ids: tuple[str, ...] = ()
    attributes: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "kind": self.kind,
            "label": self.label,
            "service": self.service,
            "generation": self.generation,
            "event_ids": list(self.event_ids),
            "attributes": {
                key: self.attributes[key] for key in sorted(self.attributes)
            },
        }


@dataclass(frozen=True)
class CausalEdge:
    """A directed, graded causal or temporal association."""

    edge_id: str
    source: str
    target: str
    relation: str
    basis: str
    confidence: float
    rule: str | None
    rationale: str
    evidence: tuple[EvidenceRef, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "edge_id": self.edge_id,
            "source": self.source,
            "target": self.target,
            "relation": self.relation,
            "basis": self.basis,
            "confidence": self.confidence,
            "rule": self.rule,
            "rationale": self.rationale,
            "evidence": [item.to_dict() for item in self.evidence],
        }


@dataclass(frozen=True)
class GraphWarning:
    """A reason an expected edge/node could not be created."""

    code: str
    message: str
    event_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "event_ids": list(self.event_ids),
        }


@dataclass(frozen=True)
class CausalGraph:
    """Deterministic JSON-ready causal graph for one run."""

    run_id: str
    integrity: str
    mode: str | None
    nodes: tuple[CausalNode, ...]
    edges: tuple[CausalEdge, ...]
    warnings: tuple[GraphWarning, ...]

    @property
    def complete(self) -> bool:
        """Return whether the source run looked structurally complete."""
        return self.integrity == "complete"

    def node(self, node_id: str) -> CausalNode | None:
        for candidate in self.nodes:
            if candidate.node_id == node_id:
                return candidate
        return None

    def edges_between(
        self, source: str, target: str
    ) -> tuple[CausalEdge, ...]:
        return tuple(
            edge
            for edge in self.edges
            if edge.source == source and edge.target == target
        )

    def to_dict(self) -> dict[str, Any]:
        nodes = sorted(self.nodes, key=lambda item: item.node_id)
        edges = sorted(
            self.edges,
            key=lambda item: (item.source, item.target, item.relation, item.basis),
        )
        kind_counts = Counter(node.kind for node in nodes)
        relation_counts = Counter(edge.relation for edge in edges)
        basis_counts = Counter(edge.basis for edge in edges)
        return {
            "schema_version": 1,
            "run_id": self.run_id,
            "integrity": self.integrity,
            "mode": self.mode,
            "summary": {
                "node_count": len(nodes),
                "edge_count": len(edges),
                "warning_count": len(self.warnings),
                "counts_by_kind": {
                    key: kind_counts[key] for key in sorted(kind_counts)
                },
                "counts_by_relation": {
                    key: relation_counts[key] for key in sorted(relation_counts)
                },
                "counts_by_basis": {
                    key: basis_counts[key] for key in sorted(basis_counts)
                },
            },
            "nodes": [node.to_dict() for node in nodes],
            "edges": [edge.to_dict() for edge in edges],
            "warnings": [warning.to_dict() for warning in self.warnings],
        }


class _WarningSink:
    """Ordered, duplicate-free warning collector."""

    def __init__(self) -> None:
        self.items: list[GraphWarning] = []
        self._seen: set[tuple[str, str, tuple[str, ...]]] = set()

    def add(
        self,
        code: str,
        message: str,
        event_ids: Iterable[str] = (),
    ) -> None:
        ids = tuple(event_ids)
        key = (code, message, ids)
        if key in self._seen:
            return
        self._seen.add(key)
        self.items.append(GraphWarning(code=code, message=message, event_ids=ids))


class _Builder:
    """Mutable working state for one graph construction pass."""

    def __init__(
        self,
        run_id: str,
        events: Iterable[c.Event],
        report: c.Report | Mapping[str, Any] | None,
    ) -> None:
        self.run_id = run_id
        self.report = report
        self.events_in: list[c.Event] = _coerce_events(events)
        self.events: list[c.Event] = []
        self.by_kind: dict[str, list[c.Event]] = defaultdict(list)
        self.evidence_by_id: dict[str, c.Event] = {}
        self.warnings = _WarningSink()
        self.incomplete = False
        self.mode: str | None = None

        self.nodes: dict[str, CausalNode] = {}
        self.edges: dict[tuple[str, str, str], CausalEdge] = {}
        self.node_mono: dict[str, int] = {}
        self.assigned_nodes: set[str] = set()

        self.service_nodes: dict[str, str] = {}
        self.ipc_nodes: dict[str, str] = {}
        self.fault_nodes: dict[str, str] = {}
        self.fallback_enter_nodes: list[CausalNode] = []
        self.fallback_exit_nodes: list[CausalNode] = []
        self.restart_nodes: list[CausalNode] = []
        self.recovery_started: list[CausalNode] = []
        self.recovery_stable: list[CausalNode] = []
        self.recovery_failed: list[CausalNode] = []
        self.deadline_nodes: list[CausalNode] = []
        self.episodes: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # Primitive helpers

    def warn(
        self,
        code: str,
        message: str,
        event_ids: Iterable[str] = (),
    ) -> None:
        self.warnings.add(code, message, event_ids)
        if code in _INTEGRITY_WARNINGS:
            self.incomplete = True

    def evidence(self, event_ids: Iterable[str]) -> tuple[EvidenceRef, ...]:
        refs: list[EvidenceRef] = []
        seen: set[str] = set()
        for event_id in event_ids:
            if event_id in seen:
                continue
            event = self.evidence_by_id.get(event_id)
            if event is None:
                continue
            seen.add(event_id)
            refs.append(
                EvidenceRef(
                    event_id=event.event_id,
                    seq=int(event.seq),
                    source_id=_text(event.source_id) or "",
                    kind=event.kind,
                    mono_us=int(event.mono_us),
                )
            )
        refs.sort(key=lambda item: (item.mono_us, item.event_id))
        return tuple(refs)

    def node(self, node: CausalNode, mono_us: int | None = None) -> CausalNode:
        existing = self.nodes.get(node.node_id)
        if existing is not None:
            return existing
        self.nodes[node.node_id] = node
        if mono_us is not None:
            self.node_mono[node.node_id] = mono_us
        return node

    def ensure_service(self, service: str) -> str:
        node_id = f"service:{service}"
        if node_id not in self.nodes:
            self.node(CausalNode(
                node_id=node_id,
                kind="service",
                label=service,
                service=service,
                attributes={"generations": []},
            ))
            self.service_nodes[service] = node_id
        return node_id

    def edge(
        self,
        source: str,
        target: str,
        relation: str,
        basis: str,
        *,
        rule: str | None = None,
        evidence_ids: Iterable[str] = (),
        rationale: str,
    ) -> None:
        if relation not in RELATIONS:
            raise CausalGraphError(f"unknown relation {relation!r}")
        if basis not in BASES:
            raise CausalGraphError(f"unknown basis {basis!r}")
        if basis == "rule_inferred" and not rule:
            raise CausalGraphError("rule_inferred edges must name their rule")
        if basis != "rule_inferred" and rule is not None:
            raise CausalGraphError("only rule_inferred edges may name a rule")
        if basis == "confirmed" and relation not in (
            "explicit_dependency",
            "request_response",
        ):
            raise CausalGraphError(
                "confirmed edges require an explicit id/correlation relation"
            )
        if basis == "temporal_only" and relation != "temporal_association":
            raise CausalGraphError(
                "temporal_only edges may only use temporal_association"
            )
        if source == target or source not in self.nodes or target not in self.nodes:
            return
        key = (source, target, relation)
        if key in self.edges:
            return
        confidence = (
            _RULE_CONFIDENCE.get(rule, _BASE_CONFIDENCE["rule_inferred"])
            if basis == "rule_inferred"
            else _BASE_CONFIDENCE[basis]
        )
        edge_id = f"{relation}:{source}->{target}"
        self.edges[key] = CausalEdge(
            edge_id=edge_id,
            source=source,
            target=target,
            relation=relation,
            basis=basis,
            confidence=confidence,
            rule=rule,
            rationale=rationale,
            evidence=self.evidence(evidence_ids),
        )

    # ------------------------------------------------------------------
    # Input normalisation

    def collect_events(self) -> None:
        ordered: list[c.Event] = []
        for event in self.events_in:
            if event.run_id != self.run_id:
                self.warn(
                    "EVENT_RUN_MISMATCH",
                    f"event belongs to run {event.run_id}, not {self.run_id}",
                    [event.event_id],
                )
                continue
            existing = self.evidence_by_id.get(event.event_id)
            if existing is not None:
                if existing == event:
                    self.warn(
                        "DUPLICATE_EVENT",
                        f"duplicate event {event.event_id} ignored",
                        [event.event_id],
                    )
                else:
                    self.warn(
                        "DUPLICATE_EVENT_CONFLICT",
                        f"conflicting duplicate event {event.event_id} ignored",
                        [event.event_id],
                    )
                continue
            self.evidence_by_id[event.event_id] = event
            ordered.append(event)
        ordered.sort(
            key=lambda item: (
                int(item.mono_us),
                _text(item.source_id) or "",
                int(item.generation),
                int(item.seq),
                item.event_id,
            )
        )
        self.events = ordered
        for event in ordered:
            self.by_kind[event.kind].append(event)

    def check_run_integrity(self) -> None:
        boot_ids = {event.target_boot_id for event in self.events}
        if len(boot_ids) > 1:
            self.warn(
                "MIXED_BOOT_ID",
                f"{len(boot_ids)} target_boot_id values observed in one run",
            )

        sequences: dict[tuple[str, int], list[int]] = defaultdict(list)
        for event in self.events:
            sequences[(_text(event.source_id) or "", int(event.generation))].append(
                int(event.seq)
            )
        for (source, generation), seqs in sequences.items():
            if sorted(seqs) != list(range(1, len(seqs) + 1)):
                self.warn(
                    "SEQ_GAP",
                    f"{source}/{generation} sequences are not contiguous 1..N",
                )

        starts = self.by_kind["RUN_START"]
        ends = self.by_kind["RUN_END"]
        if not starts:
            self.warn("MISSING_RUN_START", "no RUN_START event in the stream")
        elif len(starts) > 1:
            self.warn(
                "DUPLICATE_RUN_START",
                f"{len(starts)} RUN_START events in the stream",
            )
        else:
            self.mode = _text(_attr(starts[0].data, "mode"))
        if not ends:
            self.warn("MISSING_RUN_END", "no RUN_END event in the stream")
        elif len(ends) > 1:
            self.warn(
                "DUPLICATE_RUN_END",
                f"{len(ends)} RUN_END events in the stream",
            )
        if len(ends) == 1:
            data = ends[0].data
            if _text(_attr(data, "status")) != "COMPLETED":
                self.warn(
                    "RUN_NOT_COMPLETED",
                    f"RUN_END.status is {_text(_attr(data, 'status'))}",
                    [ends[0].event_id],
                )
            if _attr(data, "cleanup_ok") is False:
                self.warn(
                    "CLEANUP_NOT_OK",
                    "RUN_END.cleanup_ok is false",
                    [ends[0].event_id],
                )

    def check_report(self) -> None:
        if self.report is None:
            return
        report_run_id = _attr(self.report, "run_id")
        if report_run_id is not None and str(report_run_id) != self.run_id:
            self.warn(
                "REPORT_RUN_MISMATCH",
                f"report run_id {report_run_id} does not match {self.run_id}",
            )
        verdict = _text(_attr(self.report, "verdict"))
        if verdict in ("INVALID", "NOT_EVALUATED"):
            self.warn(
                "REPORT_INVALID",
                f"report verdict is {verdict}",
            )
        state = _text(_attr(self.report, "state"))
        if state is not None and state != "COMPLETED":
            self.warn(
                "REPORT_NOT_COMPLETED",
                f"report state is {state}",
            )
        assertions = _attr(self.report, "assertions") or ()
        if any(_text(_attr(item, "status")) == "INVALID" for item in assertions):
            self.warn(
                "REPORT_INVALID",
                "report contains an INVALID assertion",
            )

    # ------------------------------------------------------------------
    # Nodes

    def collect_services(self) -> None:
        generations: dict[str, set[int]] = defaultdict(set)
        evidence_ids: dict[str, list[str]] = defaultdict(list)
        lifecycle = {
            "RUN_START",
            "PROCESS_STARTED",
            "PROCESS_EXITED",
            "HEALTH_CHANGED",
            "FALLBACK_ENTER",
            "FALLBACK_EXIT",
            "RECOVERY_STARTED",
            "RECOVERY_STABLE",
            "RECOVERY_FAILED",
        }
        names: set[str] = set()
        for event in self.events:
            data = event.data
            if event.kind == "RUN_START":
                for source in _attr(data, "expected_sources") or ():
                    name = _text(source)
                    if name:
                        names.add(name)
                continue
            if event.kind == "IPC_RESULT":
                peer = _text(_attr(data, "peer"))
                if peer:
                    names.add(peer)
                continue
            name = _text(_attr(data, "service"))
            if not name:
                continue
            names.add(name)
            generation = _attr(data, "generation")
            if isinstance(generation, int):
                generations[name].add(generation)
            if event.kind in lifecycle:
                evidence_ids[name].append(event.event_id)
        for name in sorted(names):
            node_id = f"service:{name}"
            if node_id in self.nodes:
                continue
            attrs = {"generations": sorted(generations.get(name, set()))}
            self.node(
                CausalNode(
                    node_id=node_id,
                    kind="service",
                    label=name,
                    service=name,
                    event_ids=tuple(evidence_ids.get(name, [])),
                    attributes=attrs,
                )
            )
            self.service_nodes[name] = node_id

    def collect_threads(self) -> None:
        seen: set[str] = set()
        for event in self.events:
            data = event.data
            thread = _text(_attr(data, "thread_id"))
            if thread is None:
                thread = _text(_attr(data, "thread"))
            if not thread:
                continue
            service = _text(_attr(data, "service"))
            if not service:
                service = _text(event.source_id) or "unknown"
            key = f"{service}:{thread}"
            if key in seen:
                continue
            seen.add(key)
            service_id = self.ensure_service(service)
            node_id = f"thread:{key}"
            self.node(
                CausalNode(
                    node_id=node_id,
                    kind="thread",
                    label=thread,
                    service=service,
                    event_ids=(event.event_id,),
                    attributes={"thread": thread},
                ),
                int(event.mono_us),
            )
            self.edge(
                service_id,
                node_id,
                "explicit_dependency",
                "confirmed",
                evidence_ids=[event.event_id],
                rationale="event data names this thread for the service",
            )

    def collect_ipc(self) -> None:
        requests: dict[str, dict[str, Any]] = {}
        for event in self.events:
            if event.kind not in ("IPC_RESULT", "CONTROL_CYCLE"):
                continue
            data = event.data
            request_id = _text(_attr(data, "request_id"))
            if not request_id:
                continue
            entry = requests.setdefault(
                request_id,
                {
                    "ids": [],
                    "peer": None,
                    "result": None,
                    "elapsed_us": None,
                    "cycles": [],
                    "mono": int(event.mono_us),
                },
            )
            entry["ids"].append(event.event_id)
            entry["mono"] = min(entry["mono"], int(event.mono_us))
            if event.kind == "IPC_RESULT":
                entry["peer"] = _text(_attr(data, "peer"))
                entry["result"] = _text(_attr(data, "result"))
                entry["elapsed_us"] = int(_attr(data, "elapsed_us"))
            else:
                cycle = int(_attr(data, "cycle_index"))
                if cycle not in entry["cycles"]:
                    entry["cycles"].append(cycle)
        for request_id in sorted(requests):
            entry = requests[request_id]
            node_id = f"ipc:{request_id}"
            self.node(
                CausalNode(
                    node_id=node_id,
                    kind="ipc_request",
                    label=request_id,
                    event_ids=tuple(entry["ids"]),
                    attributes={
                        "peer": entry["peer"],
                        "result": entry["result"],
                        "elapsed_us": entry["elapsed_us"],
                        "cycle_indices": sorted(entry["cycles"]),
                    },
                ),
                entry["mono"],
            )
            self.ipc_nodes[request_id] = node_id

    def collect_deadlines(self) -> None:
        by_cycle: dict[int, c.Event] = {}
        for event in self.by_kind["CONTROL_CYCLE"]:
            data = event.data
            cycle = int(_attr(data, "cycle_index"))
            finish = int(_attr(data, "finish_us"))
            deadline = int(_attr(data, "deadline_us"))
            if finish <= deadline:
                continue
            existing = by_cycle.get(cycle)
            if existing is not None:
                if existing.data == data:
                    self.warn(
                        "DUPLICATE_EVENT",
                        f"duplicate CONTROL_CYCLE {cycle} ignored",
                        [event.event_id],
                    )
                else:
                    self.warn(
                        "DUPLICATE_CYCLE",
                        f"CONTROL_CYCLE {cycle} repeated with different data",
                        [existing.event_id, event.event_id],
                    )
                continue
            by_cycle[cycle] = event
        for cycle in sorted(by_cycle):
            event = by_cycle[cycle]
            data = event.data
            node_id = f"deadline:{cycle}"
            self.node(
                CausalNode(
                    node_id=node_id,
                    kind="deadline_violation",
                    label=f"cycle {cycle}",
                    service="control",
                    event_ids=(event.event_id,),
                    attributes={
                        "cycle_index": cycle,
                        "release_us": int(_attr(data, "release_us")),
                        "deadline_us": int(_attr(data, "deadline_us")),
                        "finish_us": int(_attr(data, "finish_us")),
                        "late_us": int(_attr(data, "finish_us"))
                        - int(_attr(data, "deadline_us")),
                        "request_id": _text(_attr(data, "request_id")),
                        "output_mode": _text(_attr(data, "output_mode")),
                    },
                ),
                int(event.mono_us),
            )
            self.deadline_nodes.append(self.nodes[node_id])

    def collect_faults(self) -> None:
        grouped: dict[str, list[c.Event]] = defaultdict(list)
        for kind in ("FAULT_REQUESTED", "FAULT_APPLIED", "FAULT_CLEARED"):
            for event in self.by_kind[kind]:
                fault_id = _text(_attr(event.data, "fault_id"))
                if fault_id:
                    grouped[fault_id].append(event)
        for fault_id in sorted(grouped):
            events = sorted(grouped[fault_id], key=lambda item: int(item.mono_us))
            first = events[0]
            target = _text(_attr(first.data, "target"))
            node_id = f"fault:{fault_id}"
            attrs: dict[str, Any] = {
                "fault_id": fault_id,
                "type": _text(_attr(first.data, "type")),
                "target": target,
            }
            applied = [
                event for event in events if event.kind == "FAULT_APPLIED"
            ]
            if len(applied) == 1:
                attrs["applied_time_us"] = int(
                    _attr(applied[0].data, "actual_time_us")
                )
                attrs["applied_event_id"] = applied[0].event_id
            requested = [
                event for event in events if event.kind == "FAULT_REQUESTED"
            ]
            if len(requested) == 1:
                attrs["requested_event_id"] = requested[0].event_id
            cleared = [
                event for event in events if event.kind == "FAULT_CLEARED"
            ]
            if cleared:
                attrs["cleared_event_ids"] = [item.event_id for item in cleared]
            node = self.node(
                CausalNode(
                    node_id=node_id,
                    kind="fault_event",
                    label=fault_id,
                    service=target,
                    event_ids=tuple(event.event_id for event in events),
                    attributes=attrs,
                ),
                int(first.mono_us),
            )
            self.fault_nodes[fault_id] = node.node_id

    def collect_fallbacks(self) -> None:
        seen: set[tuple[str, str, int, str]] = set()
        for kind, phase, bucket in (
            ("FALLBACK_ENTER", "enter", self.fallback_enter_nodes),
            ("FALLBACK_EXIT", "exit", self.fallback_exit_nodes),
        ):
            for event in self.by_kind[kind]:
                data = event.data
                service = _text(_attr(data, "service")) or "unknown"
                cycle = int(_attr(data, "cycle_index"))
                key = (phase, service, cycle, _text(_attr(data, "reason")) or "")
                if key in seen:
                    self.warn(
                        "DUPLICATE_FALLBACK",
                        f"duplicate {kind} for {service} cycle {cycle} ignored",
                        [event.event_id],
                    )
                    continue
                seen.add(key)
                node_id = f"fallback:{service}:{cycle}:{phase}"
                bucket.append(self.node(
                    CausalNode(
                        node_id=node_id,
                        kind="fallback_event",
                        label=f"{service} fallback {phase} (cycle {cycle})",
                        service=service,
                        event_ids=(event.event_id,),
                        attributes={
                            "phase": phase,
                            "reason": _text(_attr(data, "reason")),
                            "cycle_index": cycle,
                            "event_id": event.event_id,
                        },
                    ),
                    int(event.mono_us),
                ))
        self.fallback_enter_nodes.sort(
            key=lambda node: (self.node_mono.get(node.node_id, 0), node.node_id)
        )
        self.fallback_exit_nodes.sort(
            key=lambda node: (self.node_mono.get(node.node_id, 0), node.node_id)
        )

    def collect_restarts(self) -> None:
        starts: dict[str, list[c.Event]] = defaultdict(list)
        for event in self.by_kind["PROCESS_STARTED"]:
            service = _text(_attr(event.data, "service"))
            if service:
                starts[service].append(event)
        for service in sorted(starts):
            events = sorted(starts[service], key=lambda item: int(item.mono_us))
            minimum = min(int(_attr(item.data, "generation")) for item in events)
            seen_generations: set[int] = set()
            for event in events:
                generation = int(_attr(event.data, "generation"))
                if generation <= minimum:
                    continue
                if generation in seen_generations:
                    self.warn(
                        "DUPLICATE_RESTART",
                        f"{service} generation {generation} started twice",
                        [event.event_id],
                    )
                    continue
                seen_generations.add(generation)
                node_id = f"restart:{service}:g{generation}"
                self.restart_nodes.append(self.node(
                    CausalNode(
                        node_id=node_id,
                        kind="restart_event",
                        label=f"{service} restart generation {generation}",
                        service=service,
                        generation=generation,
                        event_ids=(event.event_id,),
                        attributes={
                            "reason": _text(_attr(event.data, "reason")),
                            "pid": int(_attr(event.data, "pid")),
                            "event_id": event.event_id,
                        },
                    ),
                    int(event.mono_us),
                ))
        self.restart_nodes.sort(
            key=lambda node: (self.node_mono.get(node.node_id, 0), node.node_id)
        )

    def collect_recoveries(self) -> None:
        phases = (
            ("RECOVERY_STARTED", "started", self.recovery_started),
            ("RECOVERY_STABLE", "stable", self.recovery_stable),
            ("RECOVERY_FAILED", "failed", self.recovery_failed),
        )
        for kind, phase, bucket in phases:
            for event in self.by_kind[kind]:
                data = event.data
                service = _text(_attr(data, "service")) or "unknown"
                generation = int(_attr(data, "generation"))
                node_id = (
                    f"recovery:{service}:g{generation}:{phase}:{int(event.seq)}"
                )
                bucket.append(self.node(
                    CausalNode(
                        node_id=node_id,
                        kind="recovery_event",
                        label=f"{service} recovery {phase} g{generation}",
                        service=service,
                        generation=generation,
                        event_ids=(event.event_id,),
                        attributes={
                            "phase": phase,
                            "reason": _text(_attr(data, "reason")),
                            "fault_id": _text(_attr(data, "fault_id")),
                            "event_id": event.event_id,
                        },
                    ),
                    int(event.mono_us),
                ))
        for bucket in (
            self.recovery_started,
            self.recovery_stable,
            self.recovery_failed,
        ):
            bucket.sort(
                key=lambda node: (
                    self.node_mono.get(node.node_id, 0),
                    node.node_id,
                )
            )

    # ------------------------------------------------------------------
    # Helpers over collected state

    def _process_starts(self) -> list[c.Event]:
        return sorted(
            self.by_kind["PROCESS_STARTED"],
            key=lambda item: (int(item.mono_us), int(item.seq)),
        )

    def _process_exits(self) -> list[c.Event]:
        return sorted(
            self.by_kind["PROCESS_EXITED"],
            key=lambda item: (int(item.mono_us), int(item.seq)),
        )

    def _generation_at(self, service: str, at_us: int) -> int | None:
        generation: int | None = None
        for event in self._process_starts():
            data = event.data
            if _text(_attr(data, "service")) != service:
                continue
            if int(event.mono_us) <= at_us:
                generation = int(_attr(data, "generation"))
            else:
                break
        return generation

    def _restart_for(
        self, service: str, generation: int, before_us: int
    ) -> CausalNode | None:
        candidate: CausalNode | None = None
        for node in self.restart_nodes:
            if node.service != service or node.generation != generation:
                continue
            if self.node_mono.get(node.node_id, 0) <= before_us:
                candidate = node
        return candidate

    def _exit_for(
        self, service: str, generation: int, start_us: int, end_us: int
    ) -> c.Event | None:
        for event in self._process_exits():
            if _text(_attr(event.data, "service")) != service:
                continue
            if int(_attr(event.data, "generation")) != generation:
                continue
            if start_us <= int(event.mono_us) <= end_us:
                return event
        return None

    # ------------------------------------------------------------------
    # Edges

    def link_ipc(self) -> None:
        for request_id in sorted(self.ipc_nodes):
            ipc_id = self.ipc_nodes[request_id]
            cycle_events: list[c.Event] = []
            result_events: list[c.Event] = []
            for event in self.events:
                if event.kind not in ("CONTROL_CYCLE", "IPC_RESULT"):
                    continue
                if _text(_attr(event.data, "request_id")) != request_id:
                    continue
                if event.kind == "CONTROL_CYCLE":
                    cycle_events.append(event)
                else:
                    result_events.append(event)
            for event in cycle_events:
                service = _text(event.source_id) or "control"
                service_id = self.ensure_service(service)
                self.edge(
                    service_id,
                    ipc_id,
                    "explicit_dependency",
                    "confirmed",
                    evidence_ids=[event.event_id],
                    rationale="CONTROL_CYCLE.request_id names this request",
                )
            for event in result_events:
                peer = _text(_attr(event.data, "peer"))
                if not peer:
                    continue
                peer_id = self.ensure_service(peer)
                self.edge(
                    ipc_id,
                    peer_id,
                    "request_response",
                    "confirmed",
                    evidence_ids=[event.event_id],
                    rationale="IPC_RESULT.peer names the responding service",
                )

            deadline_for_request = [
                node
                for node in self.deadline_nodes
                if node.attributes.get("request_id") == request_id
            ]
            for deadline in deadline_for_request:
                cycle_index = int(deadline.attributes["cycle_index"])
                cycle = next(
                    (
                        event
                        for event in cycle_events
                        if int(_attr(event.data, "cycle_index")) == cycle_index
                    ),
                    None,
                )
                failed = [
                    event
                    for event in result_events
                    if _text(_attr(event.data, "result")) != "OK"
                ]
                if failed:
                    self.edge(
                        ipc_id,
                        deadline.node_id,
                        "observed_propagation",
                        "rule_inferred",
                        rule="failed_ipc_result_before_late_cycle",
                        evidence_ids=[
                            failed[0].event_id,
                            *([cycle.event_id] if cycle else []),
                            *deadline.event_ids,
                        ],
                        rationale=(
                            "IPC_RESULT failed for the request that the late "
                            "cycle issued"
                        ),
                    )
                    self.assigned_nodes.add(deadline.node_id)
                    continue
                if cycle is not None:
                    budget = int(_attr(cycle.data, "deadline_us")) - int(
                        _attr(cycle.data, "release_us")
                    )
                    elapsed = max(
                        (
                            int(_attr(event.data, "elapsed_us"))
                            for event in result_events
                        ),
                        default=0,
                    )
                    if elapsed > budget:
                        self.edge(
                            ipc_id,
                            deadline.node_id,
                            "observed_propagation",
                            "rule_inferred",
                            rule="ipc_elapsed_exceeds_cycle_budget",
                            evidence_ids=[
                                *[event.event_id for event in result_events],
                                cycle.event_id,
                                *deadline.event_ids,
                            ],
                            rationale=(
                                "IPC elapsed_us exceeds the cycle deadline budget"
                            ),
                        )
                        self.assigned_nodes.add(deadline.node_id)

    def build_episodes(self) -> None:
        applied_times: dict[str, int] = {}
        for fault_id, node_id in self.fault_nodes.items():
            node = self.nodes[node_id]
            if "applied_time_us" in node.attributes:
                applied_times[fault_id] = int(node.attributes["applied_time_us"])
        ordered_faults = sorted(
            self.fault_nodes,
            key=lambda fault_id: (
                applied_times.get(fault_id, 1 << 62),
                fault_id,
            ),
        )
        used_fallbacks: set[str] = set()
        used_restarts: set[str] = set()
        protected = self.mode == "protected"

        for index, fault_id in enumerate(ordered_faults):
            node = self.nodes[self.fault_nodes[fault_id]]
            attributes = node.attributes
            target = _text(attributes.get("target"))
            fault_type = _text(attributes.get("type"))
            applied_events = self.by_kind["FAULT_APPLIED"]
            applied_events = [
                event
                for event in applied_events
                if _text(_attr(event.data, "fault_id")) == fault_id
            ]
            applied_event = applied_events[0] if len(applied_events) == 1 else None
            ambiguous = False
            if not applied_events:
                self.warn(
                    "MISSING_FAULT_APPLIED",
                    f"fault {fault_id} has no FAULT_APPLIED event",
                    [node.node_id],
                )
                ambiguous = True
            elif len(applied_events) > 1:
                self.warn(
                    "DUPLICATE_FAULT_APPLIED",
                    f"fault {fault_id} has {len(applied_events)} "
                    "FAULT_APPLIED events",
                    [event.event_id for event in applied_events],
                )
                ambiguous = True

            next_applied: int | None = None
            for later_id in ordered_faults[index + 1:]:
                later_time = applied_times.get(later_id)
                if later_time is not None:
                    next_applied = later_time
                    break

            episode: dict[str, Any] = {
                "fault_id": fault_id,
                "node_id": node.node_id,
                "target": target,
                "type": fault_type,
                "applied_event": applied_event,
                "applied_time": (
                    int(_attr(applied_event.data, "actual_time_us"))
                    if applied_event is not None
                    else None
                ),
                "next_applied": next_applied,
                "ambiguous": ambiguous,
                "protected": protected,
                "gen_at_fault": None,
                "restart": None,
                "fallback_enter": None,
                "recovery": None,
                "recovery_started": None,
                "recovery_failed": None,
            }
            if not ambiguous and target and episode["applied_time"] is not None:
                applied_us = int(episode["applied_time"])
                episode["gen_at_fault"] = self._generation_at(target, applied_us)
                window_end = (
                    next_applied
                    if next_applied is not None
                    else 1 << 62
                )
                candidates = [
                    candidate
                    for candidate in self.fallback_enter_nodes
                    if candidate.node_id not in used_fallbacks
                    and applied_us <= self.node_mono.get(candidate.node_id, 0)
                    < window_end
                ]
                if candidates:
                    episode["fallback_enter"] = candidates[0]
                    used_fallbacks.add(candidates[0].node_id)
                generation = episode["gen_at_fault"]
                restart_candidates = [
                    candidate
                    for candidate in self.restart_nodes
                    if candidate.node_id not in used_restarts
                    and candidate.service == target
                    and applied_us
                    <= self.node_mono.get(candidate.node_id, 0)
                    < window_end
                    and (
                        generation is None
                        or (candidate.generation or 0) > generation
                    )
                ]
                if restart_candidates:
                    episode["restart"] = restart_candidates[0]
                    used_restarts.add(restart_candidates[0].node_id)
            self.episodes.append(episode)

    def link_episodes(self) -> None:
        for episode in self.episodes:
            if episode["ambiguous"] or episode["applied_event"] is None:
                continue
            fault_id = episode["fault_id"]
            fault_node = episode["node_id"]
            applied_event = episode["applied_event"]
            applied_us = int(episode["applied_time"])
            target = episode["target"]
            generation = episode["gen_at_fault"]
            fallback = episode["fallback_enter"]
            restart = episode["restart"]

            if fallback is not None:
                rule = (
                    "fallback_after_ipc_delay"
                    if episode["type"] == "ipc_delay"
                    else "fallback_after_fault_target_loss"
                )
                fallback_event_ids = list(fallback.event_ids)
                self.edge(
                    fault_node,
                    fallback.node_id,
                    "mitigation",
                    "rule_inferred",
                    rule=rule,
                    evidence_ids=[applied_event.event_id, *fallback_event_ids],
                    rationale=(
                        "control entered fallback after the fault became "
                        "effective, before the next fault episode"
                    ),
                )
                self.assigned_nodes.add(fallback.node_id)

            if fallback is None and episode["protected"]:
                self.warn(
                    "MISSING_FALLBACK",
                    f"protected fault {fault_id} has no fallback entry",
                    [applied_event.event_id],
                )

            if restart is not None:
                restart_us = self.node_mono.get(restart.node_id, applied_us)
                exit_event = None
                if target and generation is not None:
                    exit_event = self._exit_for(
                        target, generation, applied_us, restart_us
                    )
                evidence_ids = [applied_event.event_id]
                if exit_event is not None:
                    evidence_ids.append(exit_event.event_id)
                evidence_ids.extend(restart.event_ids)
                self.edge(
                    fault_node,
                    restart.node_id,
                    "observed_propagation",
                    "rule_inferred",
                    rule="restart_of_fault_target_after_exit",
                    evidence_ids=evidence_ids,
                    rationale=(
                        "the fault target restarted at a later generation in "
                        "the same fault window"
                    ),
                )
                self.assigned_nodes.add(restart.node_id)
                if fallback is not None:
                    self.edge(
                        fallback.node_id,
                        restart.node_id,
                        "mitigation",
                        "rule_inferred",
                        rule="restart_after_fallback",
                        evidence_ids=[
                            *fallback.event_ids,
                            *restart.event_ids,
                        ],
                        rationale=(
                            "restart of the fault target follows fallback entry"
                        ),
                    )

            if episode["type"] == "process_crash" and restart is None:
                if episode["protected"]:
                    self.warn(
                        "MISSING_RESTART",
                        f"protected crash fault {fault_id} has no restart event",
                        [applied_event.event_id],
                    )
            if episode["type"] == "process_crash" and restart is not None:
                expected = restart.generation
                if generation is not None and expected == generation:
                    self.warn(
                        "RESTART_GENERATION_NOT_ADVANCED",
                        f"restart for {target} did not advance generation",
                        list(restart.event_ids),
                    )

    def link_recovery_events(self) -> None:
        episodes_by_restart: dict[str, dict[str, Any]] = {}
        for episode in self.episodes:
            if episode["restart"] is not None:
                episodes_by_restart[episode["restart"].node_id] = episode

        # -- RECOVERY_STARTED ------------------------------------------
        for node in self.recovery_started:
            event = self.evidence_by_id.get(node.event_ids[0])
            if event is None:
                continue
            fault_id = _text(_attr(event.data, "fault_id"))
            restart = self._restart_for(
                node.service or "",
                node.generation or 0,
                self.node_mono.get(node.node_id, 0),
            )
            episode = (
                episodes_by_restart.get(restart.node_id)
                if restart is not None
                else None
            )
            fault_node: CausalNode | None = None
            fault_episode: dict[str, Any] | None = None
            if fault_id is not None and fault_id in self.fault_nodes:
                fault_node = self.nodes[self.fault_nodes[fault_id]]
                fault_episode = next(
                    (
                        item
                        for item in self.episodes
                        if item["fault_id"] == fault_id
                    ),
                    None,
                )
                if fault_episode is not None and fault_episode["ambiguous"]:
                    self.assigned_nodes.add(node.node_id)
                    continue
                if episode is None:
                    episode = fault_episode
                target = _text(fault_node.attributes.get("target"))
                if target != node.service:
                    self.warn(
                        "RECOVERY_SERVICE_MISMATCH",
                        f"recovery for {node.service} references fault "
                        f"{fault_id} targeting {target}",
                        [event.event_id],
                    )
                    self.assigned_nodes.add(node.node_id)
                    continue
                if (
                    fault_episode is not None
                    and fault_episode["restart"] is not None
                    and fault_episode["restart"].generation != node.generation
                ):
                    self.warn(
                        "RECOVERY_GENERATION_MISMATCH",
                        f"recovery generation {node.generation} is not the "
                        f"restarted generation for fault {fault_id}",
                        [event.event_id],
                    )
                    self.assigned_nodes.add(node.node_id)
                    continue
                if fault_episode is not None:
                    generation_at_fault = fault_episode["gen_at_fault"]
                    recovery_generation = node.generation or 0
                    if fault_episode["type"] == "process_crash":
                        advanced = (
                            generation_at_fault is not None
                            and recovery_generation > generation_at_fault
                        )
                        if generation_at_fault is not None and not advanced:
                            self.warn(
                                "RECOVERY_GENERATION_MISMATCH",
                                f"recovery generation {recovery_generation} "
                                f"does not advance past the crashed "
                                f"generation {generation_at_fault}",
                                [event.event_id],
                            )
                            self.assigned_nodes.add(node.node_id)
                            continue
                    elif (
                        fault_episode["type"] == "ipc_delay"
                        and generation_at_fault is not None
                        and recovery_generation != generation_at_fault
                    ):
                        self.warn(
                            "RECOVERY_GENERATION_MISMATCH",
                            f"recovery generation {recovery_generation} is "
                            f"not the delayed generation "
                            f"{generation_at_fault}",
                            [event.event_id],
                        )
                        self.assigned_nodes.add(node.node_id)
                        continue
            if episode is not None and episode["recovery_started"] is not None:
                self.warn(
                    "DUPLICATE_RECOVERY",
                    f"fault {episode['fault_id']} already has a started "
                    "recovery",
                    [event.event_id],
                )
                self.assigned_nodes.add(node.node_id)
                continue
            if restart is not None:
                self.edge(
                    restart.node_id,
                    node.node_id,
                    "explicit_dependency",
                    "confirmed",
                    evidence_ids=[*restart.event_ids, event.event_id],
                    rationale=(
                        "RECOVERY_STARTED names the same service generation "
                        "as the restart"
                    ),
                )
                self.assigned_nodes.add(node.node_id)
            if episode is not None:
                episode["recovery_started"] = node
            if fault_node is not None:
                self.edge(
                    fault_node.node_id,
                    node.node_id,
                    "explicit_dependency",
                    "confirmed",
                    evidence_ids=[
                        *fault_node.event_ids,
                        event.event_id,
                    ],
                    rationale=(
                        "RECOVERY_STARTED.fault_id names this fault and the "
                        "service generation matches"
                    ),
                )
                self.assigned_nodes.add(node.node_id)
            elif restart is not None and episode is not None:
                self.edge(
                    episode["node_id"],
                    node.node_id,
                    "mitigation",
                    "rule_inferred",
                    rule="recovery_started_after_fault",
                    evidence_ids=[
                        *[episode["applied_event"].event_id],
                        *node.event_ids,
                    ],
                    rationale=(
                        "recovery started for the restarted fault target "
                        "inside the same fault window"
                    ),
                )
                self.assigned_nodes.add(node.node_id)


        # -- RECOVERY_STABLE ------------------------------------------
        for node in self.recovery_stable:
            event = self.evidence_by_id.get(node.event_ids[0])
            if event is None or node.service is None:
                continue
            stable_us = self.node_mono.get(node.node_id, 0)
            episode = self._episode_for_recovery(node, stable_us)
            if episode is None:
                self.warn(
                    "UNMATCHED_RECOVERY",
                    f"RECOVERY_STABLE for {node.service} g{node.generation} "
                    "does not match a fault episode",
                    [event.event_id],
                )
                continue
            if episode["recovery"] is not None:
                self.warn(
                    "DUPLICATE_RECOVERY",
                    f"fault {episode['fault_id']} already has a stable recovery",
                    [event.event_id],
                )
                self.assigned_nodes.add(node.node_id)
                continue
            if (
                episode["type"] == "process_crash"
                and episode["restart"] is None
            ):
                self.warn(
                    "RECOVERY_WITHOUT_RESTART",
                    f"stable recovery for crash fault "
                    f"{episode['fault_id']} has no restart to attach to",
                    [event.event_id],
                )
                self.assigned_nodes.add(node.node_id)
                continue
            expected = (
                episode["restart"].generation
                if episode["restart"] is not None
                else episode["gen_at_fault"]
            )
            if (
                episode["type"] == "process_crash"
                and expected is not None
                and node.generation != expected
            ):
                self.warn(
                    "RECOVERY_GENERATION_MISMATCH",
                    f"recovery generation {node.generation} is not the "
                    f"restarted generation {expected} for fault "
                    f"{episode['fault_id']}",
                    [event.event_id],
                )
                self.assigned_nodes.add(node.node_id)
                continue
            episode["recovery"] = node
            self.assigned_nodes.add(node.node_id)
            restart = episode["restart"]
            if restart is not None:
                self.edge(
                    restart.node_id,
                    node.node_id,
                    "explicit_dependency",
                    "confirmed",
                    evidence_ids=[*restart.event_ids, event.event_id],
                    rationale=(
                        "RECOVERY_STABLE names the same service generation "
                        "as the restart"
                    ),
                )
            started = episode["recovery_started"]
            if started is not None:
                self.edge(
                    started.node_id,
                    node.node_id,
                    "explicit_dependency",
                    "confirmed",
                    evidence_ids=[*started.event_ids, event.event_id],
                    rationale=(
                        "RECOVERY_STABLE follows RECOVERY_STARTED for the "
                        "same service generation"
                    ),
                )
            rule = (
                "stable_recovery_after_delay_clear"
                if episode["type"] == "ipc_delay"
                else "stable_recovery_follows_fault"
            )
            self.edge(
                episode["node_id"],
                node.node_id,
                "mitigation",
                "rule_inferred",
                rule=rule,
                evidence_ids=[
                    *[episode["applied_event"].event_id],
                    *node.event_ids,
                ],
                rationale=(
                    "stable recovery of the fault target after the fault "
                    "became effective"
                ),
            )
            for exit_node in self.fallback_exit_nodes:
                if self.node_mono.get(exit_node.node_id, 0) < stable_us:
                    continue
                if episode["next_applied"] is not None and (
                    self.node_mono.get(exit_node.node_id, 0)
                    >= episode["next_applied"]
                ):
                    break
                self.edge(
                    node.node_id,
                    exit_node.node_id,
                    "mitigation",
                    "rule_inferred",
                    rule="fallback_exit_after_recovery_stable",
                    evidence_ids=[*node.event_ids, *exit_node.event_ids],
                    rationale="fallback exited after the stable recovery",
                )
                self.assigned_nodes.add(exit_node.node_id)
                break

        # -- RECOVERY_FAILED ------------------------------------------
        for node in self.recovery_failed:
            event = self.evidence_by_id.get(node.event_ids[0])
            if event is None or node.service is None:
                continue
            restart = self._restart_for(
                node.service,
                node.generation or 0,
                self.node_mono.get(node.node_id, 0),
            )
            if restart is None:
                continue
            self.edge(
                restart.node_id,
                node.node_id,
                "explicit_dependency",
                "confirmed",
                evidence_ids=[*restart.event_ids, event.event_id],
                rationale=(
                    "RECOVERY_FAILED names the same service generation as "
                    "the restart"
                ),
            )
            episode = episodes_by_restart.get(restart.node_id)
            if episode is not None and episode["recovery_failed"] is None:
                episode["recovery_failed"] = node
                self.edge(
                    episode["node_id"],
                    node.node_id,
                    "mitigation",
                    "rule_inferred",
                    rule="recovery_failed_after_fault",
                    evidence_ids=[
                        *[episode["applied_event"].event_id],
                        *node.event_ids,
                    ],
                    rationale="recovery failed for the restarted fault target",
                )
                self.assigned_nodes.add(node.node_id)

        for episode in self.episodes:
            if (
                episode["ambiguous"]
                or not episode["protected"]
                or episode["recovery"] is not None
                or episode["recovery_failed"] is not None
            ):
                continue
            if episode["restart"] is not None or episode["type"] == "ipc_delay":
                self.warn(
                    "MISSING_RECOVERY",
                    f"fault {episode['fault_id']} has no stable recovery",
                    [episode["applied_event"].event_id],
                )

    def _episode_for_recovery(
        self, node: CausalNode, stable_us: int
    ) -> dict[str, Any] | None:
        service = node.service or ""
        generation = node.generation or 0
        restart = self._restart_for(service, generation, stable_us)
        if restart is not None:
            for episode in self.episodes:
                if episode["restart"] is restart:
                    return episode
        candidate: dict[str, Any] | None = None
        for episode in self.episodes:
            if episode["ambiguous"] or episode["applied_event"] is None:
                continue
            if episode["target"] != service:
                continue
            if episode["applied_time"] is None:
                continue
            if int(episode["applied_time"]) > stable_us:
                continue
            if episode["next_applied"] is not None and (
                stable_us >= episode["next_applied"]
            ):
                continue
            if episode["type"] == "ipc_delay":
                if episode["gen_at_fault"] == generation:
                    candidate = episode
            elif episode["gen_at_fault"] == generation:
                candidate = episode
        return candidate

    def link_temporal(self) -> None:
        candidates: list[CausalNode] = [
            *self.fallback_enter_nodes,
            *self.fallback_exit_nodes,
            *self.restart_nodes,
            *self.recovery_started,
            *self.recovery_stable,
            *self.recovery_failed,
            *self.deadline_nodes,
        ]
        for episode in self.episodes:
            if episode["ambiguous"] or episode["applied_event"] is None:
                continue
            applied_us = int(episode["applied_time"])
            limit = applied_us + TEMPORAL_WINDOW_US
            if episode["next_applied"] is not None:
                limit = min(limit, int(episode["next_applied"]))
            start_nodes = sorted(
                (
                    node
                    for node in candidates
                    if node.node_id not in self.assigned_nodes
                    and applied_us < self.node_mono.get(node.node_id, -1) <= limit
                    and (episode["node_id"], node.node_id, "temporal_association")
                    not in self.edges
                ),
                key=lambda node: (
                    self.node_mono.get(node.node_id, 0),
                    node.node_id,
                ),
            )
            added = 0
            for node in start_nodes:
                if added >= MAX_TEMPORAL_NEIGHBOURS:
                    break
                if node.kind == "recovery_event" and node.generation is not None:
                    expected = (
                        episode["restart"].generation
                        if episode["restart"] is not None
                        else episode["gen_at_fault"]
                    )
                    if expected is not None and node.generation != expected:
                        self.warn(
                            "RECOVERY_GENERATION_MISMATCH",
                            f"recovery generation {node.generation} does not "
                            f"match fault {episode['fault_id']}",
                            list(node.event_ids),
                        )
                        continue
                if node.kind == "restart_event" and node.generation is not None:
                    generation = episode["gen_at_fault"]
                    if (
                        generation is not None
                        and node.generation <= generation
                    ):
                        continue
                self.edge(
                    episode["node_id"],
                    node.node_id,
                    "temporal_association",
                    "temporal_only",
                    evidence_ids=[
                        *[episode["applied_event"].event_id],
                        *node.event_ids,
                    ],
                    rationale=(
                        "events fall inside the same bounded time window; "
                        "this is temporal co-occurrence, not causation"
                    ),
                )
                self.assigned_nodes.add(node.node_id)
                added += 1

    def build(self) -> CausalGraph:
        self.collect_events()
        self.check_run_integrity()
        self.check_report()
        self.collect_services()
        self.collect_threads()
        self.collect_ipc()
        self.collect_deadlines()
        self.collect_faults()
        self.collect_fallbacks()
        self.collect_restarts()
        self.collect_recoveries()
        self.link_ipc()
        self.build_episodes()
        self.link_episodes()
        self.link_recovery_events()
        self.link_temporal()
        return CausalGraph(
            run_id=self.run_id,
            integrity="incomplete" if self.incomplete else "complete",
            mode=self.mode,
            nodes=tuple(self.nodes.values()),
            edges=tuple(self.edges.values()),
            warnings=tuple(self.warnings.items),
        )


def _coerce_events(events: Iterable[c.Event]) -> list[c.Event]:
    if isinstance(events, (bytes, bytearray, str)):
        raise CausalGraphError(
            "build_graph accepts validated contract event models; parse raw "
            "NDJSON through contracts.parse_event or store.RunStore first"
        )
    result = list(events)
    for event in result:
        if not isinstance(event, c.EventEnvelope):
            raise CausalGraphError(
                "build_graph accepts validated contract event models; "
                f"got {type(event).__name__}"
            )
    return result


def build_graph(
    events: Iterable[c.Event],
    report: c.Report | Mapping[str, Any] | None = None,
    *,
    run_id: str,
) -> CausalGraph:
    """Build a deterministic causal graph for one run.

    Args:
        events: Validated v1 event models from ``contracts.parse_event`` or
            ``store.RunStore``.  Raw bytes are rejected so the frozen parser
            remains authoritative.
        report: Optional frozen :class:`contracts.Report` (or an equivalent
            mapping).  An INVALID verdict or a non-COMPLETED state marks the
            graph ``integrity="incomplete"``.
        run_id: The run whose events are graphed.  Events carrying a different
            run id are excluded and produce an ``EVENT_RUN_MISMATCH`` warning.

    Returns:
        A :class:`CausalGraph` whose ``to_dict()`` output is JSON-serializable
        and deterministically ordered.
    """
    if not isinstance(run_id, str) or not run_id:
        raise CausalGraphError("run_id must be a non-empty string")
    return _Builder(run_id, events, report).build()
