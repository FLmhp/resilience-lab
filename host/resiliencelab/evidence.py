"""Strict local verification for T04 fault-injection evidence.

The verifier consumes the raw ``events.ndjson`` written by the native
supervisor and judges the run from the frozen v1 contract models only.  It
never repairs, infers, or synthesises an event: a missing or duplicated
sequence number, a source-summary mismatch, a dropped-telemetry counter, or an
ambiguous restart makes the run ``INVALID``.  Behavioural violations on an
intact log make it ``FAIL``.

Four fault kinds are supported: ``process_crash`` (generation change and
restart), ``ipc_delay`` (bounded REPLY-phase timeout without a restart),
``cpu_load`` (bounded registered CPU duty) and ``sensor_fault`` (bounded
virtual-sensor stale/invalid/anomaly/delayed program).  P1 assertions are
classified per FIX-009: protected targets are required, v1 unprotected
comparisons are advisory, and P1 unprotected comparisons are expected
negative controls.

Usage:
    >>> evidence = verify_run(raw_bytes, "experiments/fusion-crash.yaml", "protected")
    >>> evidence.verdict
    <Verdict.PASS: 'PASS'>
"""

from __future__ import annotations

import hashlib
import operator
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

from pydantic import ValidationError

from . import contracts as c
from . import metrics as metrics_module

MAX_EVIDENCE_BYTES = 50 * 1024 * 1024
IPC_LATENCY_MARGIN_US = 5_000
# The supervisor samples its clock after kill(); Control can emit the matching
# FALLBACK_ENTER a few microseconds before the first failed IPC_RESULT of the
# same cycle.  This is an emission-order tolerance, not a timing threshold.
FALLBACK_ORDER_MARGIN_US = 1_000
# A delay window may overshoot its declared hold by this much and still count
# as a bounded, self-clearing fault.
DELAY_WINDOW_MARGIN_US = 250_000
DELAY_WINDOW_CAP_US = 2_000_000
# Native telemetry names a REPLY-phase timeout ``TIMEOUT``; the crash fixtures
# historically used ``TIMEOUT`` as well.  Accept the errno spellings too.
_IPC_TIMEOUT_RESULTS = frozenset({"TIMEOUT", "ETIMEDOUT", "REPLY_TIMEOUT"})

_OPERATORS = {
    c.Op.EQ: operator.eq,
    c.Op.LE: operator.le,
    c.Op.GE: operator.ge,
    c.Op.LT: operator.lt,
    c.Op.GT: operator.gt,
}

_REQUIRED_SUMMARIES = (c.SourceId.SUPERVISOR, c.SourceId.CONTROL)
# Native v1 producers: the supervisor owns restart/failure announcements while
# Control reports that Fusion itself is stable again.  These are the only
# explicit producer qualifiers a recovery event can be checked against.
_RECOVERY_PRODUCERS = {
    "RECOVERY_STARTED": c.SourceId.SUPERVISOR,
    "RECOVERY_STABLE": c.SourceId.CONTROL,
    "RECOVERY_FAILED": c.SourceId.SUPERVISOR,
}


@dataclass(frozen=True)
class Reason:
    """One machine-readable verification finding."""

    code: str
    detail: str


@dataclass(frozen=True)
class AssertionResult:
    """One experiment assertion evaluated against recomputed metrics."""

    metric: str
    op: str
    expected: str
    actual: str | None
    status: str
    advisory: bool = False
    classification: str = ""


@dataclass(frozen=True)
class RunEvidence:
    """The verdict plus the recomputed metrics for one raw run."""

    verdict: c.Verdict
    reasons: tuple[Reason, ...]
    run_id: str | None
    mode: str
    event_count: int
    bytes_read: int
    events_sha256: str
    metrics: Mapping[str, str | None]
    assertions: tuple[AssertionResult, ...] = ()
    completed_cycles: int = 0
    skipped_cycles: int = 0
    expected_cycles: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable evidence view for the runner."""
        return {
            "verdict": self.verdict.value,
            "run_id": self.run_id,
            "mode": self.mode,
            "event_count": self.event_count,
            "bytes": self.bytes_read,
            "events_sha256": self.events_sha256,
            "cycles": {
                "completed": self.completed_cycles,
                "skipped": self.skipped_cycles,
                "expected": self.expected_cycles,
            },
            "reasons": [
                {"code": reason.code, "detail": reason.detail}
                for reason in self.reasons
            ],
            "metrics": dict(self.metrics),
            "assertions": [
                {
                    "metric": result.metric,
                    "op": result.op,
                    "expected": result.expected,
                    "actual": result.actual,
                    "status": result.status,
                    "advisory": result.advisory,
                    "classification": result.classification
                    or ("advisory" if result.advisory else "required"),
                }
                for result in self.assertions
            ],
        }


class _ExperimentError(ValueError):
    """Raised when the supplied experiment cannot describe a T04 crash run."""


def _mode(value: c.Mode | str) -> c.Mode:
    if isinstance(value, c.Mode):
        return value
    return c.Mode(value)


def _resolve_experiment(
    source: c.Experiment | str | Path, mode: c.Mode
) -> c.Experiment:
    """Load the experiment and apply the frozen unprotected transform."""
    if isinstance(source, c.Experiment):
        experiment = source
    else:
        try:
            experiment = c.load_experiment_yaml(Path(source).read_bytes())
        except (OSError, c.ContractError, ValidationError) as exc:
            raise _ExperimentError(f"experiment cannot be loaded: {exc}") from exc
    if experiment.run.mode is not mode:
        if mode is c.Mode.UNPROTECTED and experiment.run.mode is c.Mode.PROTECTED:
            experiment = c.unprotected_comparison(experiment)
        else:
            raise _ExperimentError(
                f"experiment mode {experiment.run.mode.value} does not match {mode.value}"
            )
    if experiment.fault is not None and not isinstance(
        experiment.fault,
        (c.CrashFault, c.DelayFault, c.CpuLoadFault, c.SensorFault),
    ):
        raise _ExperimentError("experiment has no supported fault")
    return experiment


def _decimal_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


class _Verifier:
    """Accumulate findings over one parsed run."""

    def __init__(
        self, raw: bytes, experiment: c.Experiment, mode: c.Mode
    ) -> None:
        self.raw = raw
        self.experiment = experiment
        self.mode = mode
        self.invalid: list[Reason] = []
        self.failures: list[Reason] = []
        self.events: list[c.Event] = []
        self.by_kind: dict[str, list[c.Event]] = defaultdict(list)
        self.by_pair: dict[tuple[c.SourceId, int], list[c.Event]] = defaultdict(list)
        self.run_id: str | None = None
        self.metrics: dict[str, Decimal | None] = {}
        self.assertions: tuple[AssertionResult, ...] = ()
        self.stable_us: int | None = None

    # -- findings ---------------------------------------------------------

    def _invalid(self, code: str, detail: str) -> None:
        self.invalid.append(Reason(code, detail))

    def _fail(self, code: str, detail: str) -> None:
        self.failures.append(Reason(code, detail))

    # -- parsing ----------------------------------------------------------

    def parse(self) -> bool:
        if len(self.raw) > MAX_EVIDENCE_BYTES:
            self._invalid("EVIDENCE_TOO_LARGE", f"{len(self.raw)} bytes exceeds 50 MiB")
            return False
        try:
            text = self.raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            self._invalid("INVALID_ENCODING", f"events are not UTF-8: {exc}")
            return False
        if "\r" in text:
            self._invalid("INVALID_LINE_ENDING", "raw CR bytes are not allowed")
            return False
        if not text:
            self._invalid("EMPTY_EVIDENCE", "events stream is empty")
            return False
        if not text.endswith("\n"):
            self._invalid("TRUNCATED_EVIDENCE", "events stream has no trailing LF")
            return False
        lines = text[:-1].split("\n")
        for number, line in enumerate(lines, start=1):
            if not line:
                self._invalid("EMPTY_LINE", f"line {number} is empty")
                continue
            encoded = line.encode("utf-8")
            if len(encoded) > c.MAX_FRAME_BYTES:
                self._invalid("FRAME_TOO_LARGE", f"line {number} exceeds 64 KiB")
                continue
            try:
                event = c.parse_event(encoded)
            except (c.ContractError, ValidationError) as exc:
                self._invalid("EVENT_PARSE", f"line {number} is not a v1 event: {exc}")
                continue
            self.events.append(event)
            self.by_kind[event.kind].append(event)
            self.by_pair[(event.source_id, event.generation)].append(event)
        return not self.invalid

    # -- envelope and lifecycle ------------------------------------------

    def structure(self) -> bool:
        if not self.events:
            return False
        ids = [event.event_id for event in self.events]
        if len(set(ids)) != len(ids):
            self._invalid("DUPLICATE_EVENT_ID", "event_id is not unique")
        run_ids = {event.run_id for event in self.events}
        if len(run_ids) != 1:
            self._invalid("MIXED_RUN_ID", f"{len(run_ids)} run_id values observed")
        boot_ids = {event.target_boot_id for event in self.events}
        if len(boot_ids) != 1:
            self._invalid("MIXED_BOOT_ID", f"{len(boot_ids)} target_boot_id values observed")
        self.run_id = self.events[0].run_id

        for (source, generation), pair in self.by_pair.items():
            sequences = [event.seq for event in pair]
            if sequences != list(range(1, len(sequences) + 1)):
                self._invalid(
                    "SEQ_GAP",
                    f"{source.value}/{generation} sequences are not 1..N contiguous",
                )

        # Reported before any early return so a noticed drop is distinguished
        # from a silent sequence gap even when the gap stops further checks.
        drops = self.by_kind["TELEMETRY_DROPPED"]
        if drops:
            total = sum(event.data.count for event in drops)
            self._invalid(
                "TELEMETRY_DROPPED",
                f"{total} records dropped in {len(drops)} notifications",
            )

        starts = self.by_kind["RUN_START"]
        ends = self.by_kind["RUN_END"]
        if len(starts) != 1:
            self._invalid("RUN_START_COUNT", f"{len(starts)} RUN_START events")
        if len(ends) != 1:
            self._invalid("RUN_END_COUNT", f"{len(ends)} RUN_END events")
        if starts and self.events[0].kind != "RUN_START":
            self._invalid("RUN_START_NOT_FIRST", "first event is not RUN_START")
        if ends and self.events[-1].kind != "RUN_END":
            self._invalid("RUN_END_NOT_LAST", "last event is not RUN_END")
        if starts and starts[0].source_id is not c.SourceId.SUPERVISOR:
            self._invalid("RUN_START_SOURCE", "RUN_START must come from supervisor")
        if ends and ends[0].source_id is not c.SourceId.SUPERVISOR:
            self._invalid("RUN_END_SOURCE", "RUN_END must come from supervisor")
        if self.invalid:
            return False

        start, end = starts[0], ends[0]
        expected_sources = list(start.data.expected_sources)
        expected = set(expected_sources)
        declared_required = {c.SourceId.SUPERVISOR, c.SourceId.CONTROL}
        if not declared_required <= expected:
            self._invalid(
                "REQUIRED_SOURCE_NOT_DECLARED",
                "RUN_START.expected_sources must include supervisor and control",
            )
        observed = {event.source_id for event in self.events}
        if not observed <= expected:
            extra = sorted(source.value for source in observed - expected)
            self._invalid("UNEXPECTED_SOURCE", f"undeclared sources: {', '.join(extra)}")
        if start.data.mode is not self.mode:
            self._invalid(
                "MODE_MISMATCH",
                f"RUN_START mode is {start.data.mode.value}, verifier mode is {self.mode.value}",
            )
        if start.data.config_hash != c.config_hash(self.experiment):
            self._invalid("CONFIG_HASH_MISMATCH", "RUN_START.config_hash is not canonical")
        duration_us = self.experiment.run.duration_ms * 1000
        if start.data.duration_us != duration_us:
            self._invalid(
                "DURATION_MISMATCH",
                f"RUN_START.duration_us={start.data.duration_us} expected {duration_us}",
            )
        start_us = start.data.start_us
        for event in self.events:
            if event.mono_us < start_us:
                self._invalid(
                    "EVENT_BEFORE_START",
                    f"event {event.event_id} precedes RUN_START.start_us",
                )
                break
        if end.data.end_us < start_us + duration_us:
            self._invalid("RUN_END_TIME", "RUN_END.end_us precedes the run window end")
        if end.data.end_us > start_us + 60_000_000:
            self._invalid("RUN_END_TIME", "RUN_END.end_us exceeds the 60 s watchdog")
        if end.data.status is not c.RunState.COMPLETED:
            self._invalid(
                "STATUS_NOT_COMPLETED",
                f"RUN_END.status is {end.data.status.value}",
            )
        return not self.invalid

    # -- summaries --------------------------------------------------------

    def summaries(self) -> bool:
        end = self.by_kind["RUN_END"][0]
        summaries = self.by_kind["SOURCE_SUMMARY"]
        by_pair: dict[tuple[c.SourceId, int], c.SourceSummaryEvent] = {}
        for summary in summaries:
            key = (summary.source_id, summary.generation)
            source = summary.source_id.value
            if key in by_pair:
                self._invalid(
                    "DUPLICATE_SOURCE_SUMMARY",
                    f"{source}/{summary.generation} has two summaries",
                )
                continue
            by_pair[key] = summary
            data = summary.data
            if data.generation != summary.generation:
                self._invalid(
                    "SUMMARY_MISMATCH",
                    f"{source} summary generation disagrees with its envelope",
                )
            if data.first_seq != 1:
                self._invalid("SUMMARY_MISMATCH", f"{source} first_seq is not 1")
            if data.last_seq != summary.seq:
                self._invalid(
                    "SUMMARY_MISMATCH",
                    f"{source} last_seq={data.last_seq} must equal summary seq {summary.seq}",
                )
            if data.produced != summary.seq - 1:
                self._invalid(
                    "SUMMARY_MISMATCH",
                    f"{source} produced={data.produced} does not match {summary.seq - 1} events",
                )
            if data.dropped != 0:
                self._invalid(
                    "TELEMETRY_DROPPED",
                    f"{source} reports {data.dropped} dropped records",
                )
            later = [
                event
                for event in self.by_pair[(summary.source_id, summary.generation)]
                if event.seq > summary.seq
            ]
            if source == "supervisor":
                if any(event.kind != "RUN_END" for event in later):
                    self._invalid(
                        "SUMMARY_MISMATCH", "supervisor events follow its summary"
                    )
            elif later:
                self._invalid("SUMMARY_MISMATCH", f"{source} summary is not terminal")

        summary_sources = {source for source, _ in by_pair}
        for required in _REQUIRED_SUMMARIES:
            if required not in summary_sources:
                self._invalid(
                    "MISSING_SOURCE_SUMMARY",
                    f"required source {required.value} has no SOURCE_SUMMARY",
                )

        starts = self.by_kind["PROCESS_STARTED"]
        exits = self.by_kind["PROCESS_EXITED"]
        fusion_gens = {
            event.data.generation
            for event in starts
            if event.data.service is c.Service.FUSION
        }
        fusion_exits = {
            event.data.generation
            for event in exits
            if event.data.service is c.Service.FUSION
        }
        if fusion_gens:
            live = max(fusion_gens)
            if live not in fusion_exits and (c.SourceId.FUSION, live) not in by_pair:
                self._invalid(
                    "MISSING_SOURCE_SUMMARY",
                    f"live fusion generation {live} has no summary",
                )
        for source, generation in by_pair:
            if source is c.SourceId.FUSION and generation not in fusion_gens:
                self._invalid(
                    "SUMMARY_MISMATCH", "fusion summary generation was never started"
                )

        final_generation: dict[c.SourceId, int] = {}
        for event in self.events:
            final_generation[event.source_id] = max(
                final_generation.get(event.source_id, 0), event.generation
            )
        entries: dict[str, c.RunEndSummary] = {}
        for entry in end.data.source_summaries:
            source = entry.source_id.value
            if source in entries:
                self._invalid("SUMMARY_MISMATCH", f"RUN_END duplicates {source}")
                continue
            entries[source] = entry
            if entry.dropped != 0:
                self._invalid(
                    "TELEMETRY_DROPPED", f"RUN_END reports dropped for {source}"
                )
        for (source_enum, generation), summary in by_pair.items():
            if final_generation.get(source_enum) != generation:
                continue
            source = source_enum.value
            entry = entries.get(source)
            if entry is None:
                self._invalid(
                    "SUMMARY_MISMATCH", f"RUN_END has no summary for {source}"
                )
                continue
            pairs = (
                (entry.first_seq, summary.data.first_seq),
                (entry.last_seq, summary.data.last_seq),
                (entry.produced, summary.data.produced),
                (entry.dropped, summary.data.dropped),
                (entry.generation, summary.generation),
            )
            if any(left != right for left, right in pairs):
                self._invalid(
                    "SUMMARY_MISMATCH", f"RUN_END summary for {source} differs"
                )
        for source, entry in entries.items():
            if (entry.source_id, entry.generation) in by_pair:
                continue
            if source == "fusion" and entry.generation in fusion_exits:
                continue
            self._invalid(
                "SUMMARY_MISMATCH", f"RUN_END summary for unobserved source {source}"
            )
        return not self.invalid

    # -- cycle accounting -------------------------------------------------

    def _cycles(self) -> bool:
        end = self.by_kind["RUN_END"][0]
        start = self.by_kind["RUN_START"][0]
        run = self.experiment.run
        period = run.period_us
        expected = end.data.expected_cycles
        self.start_us = start.data.start_us
        self.expected_cycles = expected
        full = (run.duration_ms * 1000) // period
        if expected != full:
            self._invalid(
                "CYCLE_ACCOUNTING",
                f"expected_cycles={expected} but a {run.duration_ms} ms run has {full}",
            )
        cycles = self.by_kind["CONTROL_CYCLE"]
        skipped = [
            event
            for event in self.by_kind["CYCLE_SKIPPED"]
            if event.source_id is c.SourceId.CONTROL
        ]
        indexes: dict[int, c.ControlCycleEvent] = {}
        for cycle in cycles:
            if cycle.source_id is not c.SourceId.CONTROL:
                self._invalid("CYCLE_SOURCE", "CONTROL_CYCLE must come from control")
            index = cycle.data.cycle_index
            if index in indexes:
                self._invalid("DUPLICATE_CYCLE", f"cycle_index {index} repeated")
                continue
            if index >= expected:
                self._invalid("CYCLE_OUT_OF_RANGE", f"cycle_index {index} >= {expected}")
                continue
            indexes[index] = cycle
            release = cycle.data.release_us
            planned = self.start_us + index * period
            if abs(release - planned) > period:
                self._invalid(
                    "CYCLE_RELEASE",
                    f"cycle {index} release_us does not match the period schedule",
                )
            if cycle.data.deadline_us != release + run.deadline_us:
                self._invalid(
                    "CYCLE_DEADLINE",
                    f"cycle {index} deadline is not release + {run.deadline_us}",
                )
            if not (
                cycle.data.release_us <= cycle.data.start_us <= cycle.data.finish_us
            ):
                self._invalid("CYCLE_ORDER", f"cycle {index} start/finish order is invalid")
        covered = set(indexes)
        skip_total = 0
        for event in skipped:
            if event.source_id is not c.SourceId.CONTROL:
                self._invalid("CYCLE_SOURCE", "CYCLE_SKIPPED must come from control")
            first = event.data.first_cycle_index
            count = event.data.count
            if first + count > expected:
                self._invalid("CYCLE_OUT_OF_RANGE", f"skip range {first}+{count} overruns")
                continue
            for index in range(first, first + count):
                if index in covered:
                    self._invalid(
                        "DUPLICATE_CYCLE", f"cycle_index {index} both complete and skipped"
                    )
                covered.add(index)
            skip_total += count
        completed = len(indexes)
        if completed + skip_total != expected or len(covered) != expected:
            self._invalid(
                "CYCLE_ACCOUNTING",
                f"completed={completed} skipped={skip_total} expected={expected}",
            )
        warmup = (run.warmup_ms * 1000) // period
        self.window_expected = expected - warmup
        self.window_cycles = [
            indexes[index] for index in range(warmup, expected) if index in indexes
        ]
        self.window_skips = sum(
            1
            for event in skipped
            for index in range(
                event.data.first_cycle_index,
                min(event.data.first_cycle_index + event.data.count, expected),
            )
            if index >= warmup
        )
        if len(self.window_cycles) + self.window_skips != self.window_expected:
            self._invalid(
                "WINDOW_ACCOUNTING",
                f"window completed={len(self.window_cycles)} "
                f"skipped={self.window_skips} expected={self.window_expected}",
            )
        self.completed_cycles = completed
        self.skipped_cycles = skip_total
        return not self.invalid

    # -- shared fault evidence -------------------------------------------

    def _fault(self) -> None:
        fault = self.experiment.fault
        assert isinstance(fault, (c.CrashFault, c.DelayFault))
        expected_type = (
            c.FaultType.PROCESS_CRASH
            if isinstance(fault, c.CrashFault)
            else c.FaultType.IPC_DELAY
        )
        requested = self.by_kind["FAULT_REQUESTED"]
        applied = self.by_kind["FAULT_APPLIED"]
        if len(requested) != 1 or len(applied) != 1:
            self._invalid(
                "FAULT_EVENT_COUNT",
                f"FAULT_REQUESTED={len(requested)} FAULT_APPLIED={len(applied)}",
            )
            self.fault_us = None
            return
        for event in (*requested, *applied):
            data = event.data
            if (
                data.fault_id != fault.id
                or data.type is not expected_type
                or data.target != "fusion"
            ):
                self._invalid("FAULT_MISMATCH", "fault identity differs from the experiment")
        applied_us = applied[0].data.actual_time_us
        self.fault_us = applied_us
        scheduled = self.start_us + fault.at_ms * 1000
        if applied_us < scheduled or applied_us > scheduled + 1_000_000:
            self._invalid(
                "FAULT_TIMING",
                f"FAULT_APPLIED is {applied_us - scheduled} us from the schedule",
            )
        window_start = self.start_us + self.experiment.run.warmup_ms * 1000
        window_end = self.start_us + self.experiment.run.duration_ms * 1000
        if not window_start <= applied_us < window_end:
            self._invalid("FAULT_TIMING", "FAULT_APPLIED is outside the analysis window")

    def _recovery_identity_reason(self, event: c.Event) -> tuple[str, str] | None:
        """Return why a recovery event contradicts the run, if it does.

        Only explicit fields are checked.  ``fault_id`` is optional in the
        frozen v1 schema and the native Control producer omits it on
        ``RECOVERY_STABLE``, so absence is not a contradiction.
        """
        expected_source = _RECOVERY_PRODUCERS[event.kind]
        if event.run_id != self.run_id:
            return (
                "RECOVERY_RUN",
                f"{event.kind} belongs to run {event.run_id}, not {self.run_id}",
            )
        if event.source_id is not expected_source:
            return (
                "RECOVERY_SOURCE",
                f"{event.kind} must come from {expected_source.value}, "
                f"not {event.source_id.value}",
            )
        data = event.data
        if data.service is not c.Service.FUSION:
            return (
                "RECOVERY_SERVICE",
                f"{event.kind} names service {data.service.value}, expected fusion",
            )
        fault = self.experiment.fault
        if (
            data.fault_id is not None
            and fault is not None
            and data.fault_id != fault.id
        ):
            return (
                "RECOVERY_FAULT",
                f"{event.kind} names fault {data.fault_id!r}, "
                f"expected {fault.id!r}",
            )
        return None

    def _check_recovery_identity(self, event: c.Event) -> bool:
        reason = self._recovery_identity_reason(event)
        if reason is None:
            return True
        self._invalid(*reason)
        return False

    def _fusion_crash(self) -> bool:
        starts = [
            event
            for event in self.by_kind["PROCESS_STARTED"]
            if event.data.service is c.Service.FUSION
        ]
        exits = [
            event
            for event in self.by_kind["PROCESS_EXITED"]
            if event.data.service is c.Service.FUSION
        ]
        first = next((event for event in starts if event.data.generation == 1), None)
        crash = next(
            (
                event
                for event in exits
                if event.data.generation == 1
                and self.fault_us is not None
                and event.mono_us >= self.fault_us
            ),
            None,
        )
        if first is None:
            self._invalid("MISSING_PROCESS_STARTED", "fusion generation 1 never started")
        if crash is None:
            self._invalid(
                "MISSING_PROCESS_EXITED",
                "fusion generation 1 has no exit at or after the fault",
            )
        if first is None or crash is None or self.fault_us is None:
            return False
        if first.mono_us > self.fault_us:
            self._invalid("PROCESS_START_AFTER_FAULT", "fusion started after the fault")
        if crash.data.exit_status == 0:
            self._fail("CRASH_NOT_SIGNALLED", "fusion exit_status reports a clean exit")
        self.fusion_starts = starts
        self.fusion_gen1_pid = first.data.pid
        self.fusion_exit = crash
        return True

    def _failed_ipc(self) -> c.IpcResultEvent | None:
        # v1 IPC_RESULT and CONTROL_CYCLE records carry no Fusion generation
        # or fault id.  This only proves that Control observed a post-fault
        # peer failure; ordering against fallback remains time-based and must
        # not be read as per-generation causality.
        candidates = [
            event
            for event in self.by_kind["IPC_RESULT"]
            if event.source_id is c.SourceId.CONTROL
            and event.data.result != "OK"
            and self.fault_us is not None
            and event.mono_us >= self.fault_us
        ]
        if not candidates:
            self._invalid("MISSING_FAILED_IPC", "no failed IPC_RESULT after the fault")
            return None
        first = min(candidates, key=lambda event: event.mono_us)
        if first.data.peer is not c.Service.FUSION:
            self._invalid("IPC_PEER", "failed IPC peer is not fusion")
        if first.source_id is not c.SourceId.CONTROL:
            self._invalid("IPC_SOURCE", "IPC_RESULT must come from control")
        return first

    def _cleanup(self) -> None:
        results = self.by_kind["CLEANUP_RESULT"]
        end = self.by_kind["RUN_END"][0]
        if len(results) != 1:
            self._invalid("CLEANUP_COUNT", f"{len(results)} CLEANUP_RESULT events")
        else:
            data = results[0].data
            if data.remaining_workloads or data.active_faults:
                self._fail(
                    "CLEANUP_INCOMPLETE",
                    f"remaining_workloads={data.remaining_workloads} "
                    f"active_faults={data.active_faults}",
                )
        if not end.data.cleanup_ok:
            self._fail("CLEANUP_INCOMPLETE", "RUN_END.cleanup_ok is false")

    # -- fault-free baseline chain ----------------------------------------

    def baseline_chain(self) -> None:
        """Verify a healthy no-fault run: one generation, no recovery events.

        The frozen baseline experiment declares deadline and valid-output
        targets but no recovery target.  A fault-free run must therefore show
        one Fusion generation, a clean exit, and NORMAL valid output for every
        cycle; any fallback, recovery or fault event contradicts the input
        experiment and makes the evidence INVALID.
        """
        self._cleanup()
        starts = [
            event
            for event in self.by_kind["PROCESS_STARTED"]
            if event.data.service is c.Service.FUSION
        ]
        exits = [
            event
            for event in self.by_kind["PROCESS_EXITED"]
            if event.data.service is c.Service.FUSION
        ]
        if len(starts) != 1:
            self._invalid(
                "FUSION_GENERATION_COUNT",
                f"{len(starts)} fusion PROCESS_STARTED events in a fault-free run",
            )
        if len(exits) != 1:
            self._invalid(
                "FUSION_EXIT_COUNT",
                f"{len(exits)} fusion PROCESS_EXITED events in a fault-free run",
            )
        if starts and starts[0].data.generation != 1:
            self._invalid("FUSION_GENERATION_COUNT", "fault-free fusion is not generation 1")
        if exits and exits[0].data.exit_status != 0:
            self._fail(
                "UNEXPECTED_PROCESS_EXIT",
                f"fusion exited with status {exits[0].data.exit_status}",
            )
        for kind in (
            "FAULT_REQUESTED",
            "FAULT_APPLIED",
            "FAULT_CLEARED",
        ):
            if self.by_kind[kind]:
                self._invalid("FAULT_IN_BASELINE", f"{kind} exists in a fault-free run")
        for kind in (
            "RECOVERY_STARTED",
            "RECOVERY_STABLE",
            "RECOVERY_FAILED",
        ):
            if self.by_kind[kind]:
                self._fail("UNEXPECTED_RECOVERY", f"{kind} exists in a fault-free run")
        cycles = sorted(
            self.by_kind["CONTROL_CYCLE"],
            key=lambda event: event.data.cycle_index,
        )
        first_normal = next(
            (
                cycle
                for cycle in cycles
                if cycle.data.output_mode is c.OutputMode.NORMAL
                and cycle.data.output_valid
            ),
            None,
        )
        if first_normal is None:
            self._fail(
                "MISSING_NORMAL_OUTPUT",
                "a fault-free run never produced a NORMAL valid control cycle",
            )
        # The Supervisor starts all children concurrently.  Control's first
        # releases can precede Fusion's first valid sample; that bounded
        # startup prefix is why the frozen valid-output target is 0.99 rather
        # than 1.00.  Degradation after the first NORMAL cycle is still a
        # contradiction.
        fallback = [*self.by_kind["FALLBACK_ENTER"], *self.by_kind["FALLBACK_EXIT"]]
        if len(fallback) % 2:
            self._fail(
                "UNEXPECTED_FALLBACK",
                "unbalanced fallback events in a fault-free run",
            )
        boundary = first_normal.mono_us if first_normal is not None else 0
        if any(event.mono_us >= boundary for event in fallback):
            self._fail(
                "UNEXPECTED_FALLBACK",
                "control entered fallback after startup without a fault",
            )
        for event in self.by_kind["HEALTH_CHANGED"]:
            if event.data.state in (
                c.ServiceState.LATCHED_FAILED,
                c.ServiceState.RESTARTING,
            ):
                self._fail(
                    "UNEXPECTED_HEALTH",
                    f"fault-free health state {event.data.state.value}",
                )
                break
        if first_normal is not None:
            for cycle in cycles:
                if cycle.data.cycle_index < first_normal.data.cycle_index:
                    continue
                if (
                    cycle.data.output_mode is not c.OutputMode.NORMAL
                    or not cycle.data.output_valid
                ):
                    self._fail(
                        "UNEXPECTED_DEGRADED_OUTPUT",
                        f"cycle {cycle.data.cycle_index} is not NORMAL valid output",
                    )
                    break

    # -- restart budget exhaustion chain ----------------------------------

    def restart_exhaust_chain(self) -> None:
        """Verify the fixed E04 budget-exhaustion chain.

        Expected: generation 1 dies at the fault, generations 2..4 start and
        are each killed, exactly one RECOVERY_FAILED (budget_exhausted) is
        emitted for generation 4, no fifth generation starts, the final
        Fusion failure is latched, Control degrades safely for the rest of the
        window, and cleanup is complete.  PASS means the fail-safe chain is
        correct; it does not claim a healthy recovered run.
        """
        self._fault()
        self._cleanup()
        starts = [
            event
            for event in self.by_kind["PROCESS_STARTED"]
            if event.data.service is c.Service.FUSION
        ]
        exits = [
            event
            for event in self.by_kind["PROCESS_EXITED"]
            if event.data.service is c.Service.FUSION
        ]
        generations = [event.data.generation for event in starts]
        if generations != [1, 2, 3, 4]:
            self._invalid(
                "RESTART_GENERATION_SEQUENCE",
                f"fusion generations are {generations}, expected [1, 2, 3, 4]",
            )
        exit_generations = [event.data.generation for event in exits]
        if exit_generations != [1, 2, 3, 4]:
            self._invalid(
                "RESTART_GENERATION_SEQUENCE",
                f"fusion exits are {exit_generations}, expected [1, 2, 3, 4]",
            )
        for event in exits:
            if event.data.exit_status == 0:
                self._fail(
                    "CRASH_NOT_SIGNALLED",
                    f"fusion generation {event.data.generation} exited cleanly",
                )
        restart_events = self.by_kind["RECOVERY_STARTED"]
        for event in restart_events:
            self._check_recovery_identity(event)
        restart_generations = [event.data.generation for event in restart_events]
        if restart_generations != [2, 3, 4]:
            self._fail(
                "RESTART_ATTEMPT_COUNT",
                f"RECOVERY_STARTED generations are {restart_generations}, "
                "expected [2, 3, 4]",
            )
        stable = self.by_kind["RECOVERY_STABLE"]
        failure_us_any = self.by_kind["RECOVERY_FAILED"][0].mono_us if self.by_kind["RECOVERY_FAILED"] else None
        stable_generations: set[int] = set()
        for event in stable:
            identified = self._check_recovery_identity(event)
            if identified and event.data.generation not in (2, 3, 4):
                self._invalid(
                    "RECOVERY_GENERATION",
                    "RECOVERY_STABLE names a generation outside the restart attempts",
                )
            if identified and event.data.generation in stable_generations:
                self._fail(
                    "DUPLICATE_RECOVERY_STABLE",
                    "multiple RECOVERY_STABLE events for one restart attempt",
                )
            if identified:
                stable_generations.add(event.data.generation)
            if failure_us_any is not None and event.mono_us > failure_us_any:
                self._fail(
                    "STABLE_AFTER_EXHAUSTION",
                    "RECOVERY_STABLE was emitted after the budget was exhausted",
                )
        failed = self.by_kind["RECOVERY_FAILED"]
        for event in failed:
            self._check_recovery_identity(event)
        if len(failed) != 1:
            self._fail(
                "RECOVERY_FAILED_COUNT",
                f"{len(failed)} RECOVERY_FAILED events, expected exactly 1",
            )
        else:
            data = failed[0].data
            if data.generation != 4:
                self._invalid(
                    "RECOVERY_GENERATION",
                    f"RECOVERY_FAILED names generation {data.generation}, expected 4",
                )
            if data.reason != "budget_exhausted":
                self._fail(
                    "RECOVERY_REASON",
                    f"RECOVERY_FAILED reason is {data.reason!r}, "
                    "expected 'budget_exhausted'",
                )
        health = [
            event
            for event in self.by_kind["HEALTH_CHANGED"]
            if event.data.service is c.Service.FUSION
        ]
        latched = [
            event
            for event in health
            if event.data.state is c.ServiceState.LATCHED_FAILED
            and event.data.generation == 4
        ]
        if not latched:
            self._fail(
                "MISSING_LATCHED_FAILED",
                "generation 4 never reached LATCHED_FAILED",
            )
        failure_us = failed[0].mono_us if failed else None
        if failure_us is not None:
            for event in health:
                if (
                    event.data.state is c.ServiceState.RESTARTING
                    and event.mono_us >= failure_us
                ):
                    self._fail(
                        "RESTART_AFTER_EXHAUSTION",
                        "a restart was scheduled after RECOVERY_FAILED",
                    )
                    break
            for event in self.by_kind["PROCESS_STARTED"]:
                if (
                    event.data.service is c.Service.FUSION
                    and event.mono_us > failure_us
                ):
                    self._fail(
                        "RESTART_AFTER_EXHAUSTION",
                        "a fusion generation started after RECOVERY_FAILED",
                    )
                    break
        if not exits:
            return
        final_exit = exits[-1]
        normal_before = [
            cycle
            for cycle in self.by_kind["CONTROL_CYCLE"]
            if cycle.data.release_us < exits[0].mono_us
            and cycle.data.output_valid
            and cycle.data.output_mode is c.OutputMode.NORMAL
        ]
        if not normal_before:
            self._fail(
                "MISSING_NORMAL_OUTPUT",
                "no valid NORMAL control cycle before the first crash",
            )
        post = [
            cycle
            for cycle in self.by_kind["CONTROL_CYCLE"]
            if cycle.data.release_us > final_exit.mono_us
        ]
        if not post:
            self._fail(
                "MISSING_DEGRADED_OUTPUT",
                "no control cycle after the final fusion exit",
            )
        for cycle in post:
            if (
                cycle.data.output_mode is not c.OutputMode.DEGRADED
                or not cycle.data.output_valid
                or cycle.data.speed_mm_s != 0
            ):
                self._fail(
                    "STALE_GENERATION_OUTPUT",
                    f"cycle {cycle.data.cycle_index} after the final exit is not "
                    "zero-speed DEGRADED output",
                )
                break
        enters = self.by_kind["FALLBACK_ENTER"]
        exits_fb = self.by_kind["FALLBACK_EXIT"]
        if not enters:
            self._fail("MISSING_FALLBACK", "control never entered fallback")
        if len(exits_fb) > len(enters):
            self._invalid(
                "FALLBACK_UNBALANCED",
                f"{len(enters)} FALLBACK_ENTER vs {len(exits_fb)} FALLBACK_EXIT",
            )

    # -- protected chain --------------------------------------------------

    def protected_chain(self) -> None:
        assert isinstance(self.experiment.fault, c.CrashFault)
        self._fault()
        ok = self._fusion_crash()
        failed_ipc = self._failed_ipc()
        self._cleanup()
        if not ok or failed_ipc is None or self.fault_us is None:
            return

        enters = self.by_kind["FALLBACK_ENTER"]
        exits = self.by_kind["FALLBACK_EXIT"]
        if not enters:
            self._fail("MISSING_FALLBACK", "control never entered fallback")
        if len(exits) != len(enters):
            self._fail(
                "FALLBACK_UNBALANCED",
                f"{len(enters)} FALLBACK_ENTER vs {len(exits)} FALLBACK_EXIT",
            )
        for event in (*enters, *exits):
            if (
                event.data.service is not c.Service.CONTROL
                or event.source_id is not c.SourceId.CONTROL
            ):
                self._invalid("FALLBACK_SERVICE", "fallback events must come from control")
        # Only fallback episodes at/after the fault belong to this chain.  A
        # pre-fault transient fallback (e.g. a startup stale sample) must not
        # be compared with the first fault-induced failure.
        fault_enters = [
            event for event in enters
            if self.fault_us is not None and event.mono_us >= self.fault_us
        ]
        if not fault_enters:
            self._fail(
                "MISSING_FALLBACK", "control never entered fallback after the fault"
            )
        else:
            first_enter = min(fault_enters, key=lambda event: event.mono_us)
            if failed_ipc.mono_us > first_enter.mono_us + FALLBACK_ORDER_MARGIN_US:
                self._invalid(
                    "CHAIN_ORDER",
                    "fallback was entered before the observed IPC failure",
                )

        cycles = self.by_kind["CONTROL_CYCLE"]
        degraded = [
            cycle for cycle in cycles if cycle.data.output_mode is c.OutputMode.DEGRADED
        ]
        if not degraded:
            self._fail("MISSING_DEGRADED_OUTPUT", "no zero-speed DEGRADED cycle")
        if any(not cycle.data.output_valid for cycle in degraded):
            self._fail("DEGRADED_OUTPUT_INVALID", "a DEGRADED cycle is not valid output")

        started = self.by_kind["RECOVERY_STARTED"]
        stable_events = self.by_kind["RECOVERY_STABLE"]
        recovery_failures = self.by_kind["RECOVERY_FAILED"]
        for event in recovery_failures:
            self._check_recovery_identity(event)
        if recovery_failures:
            self._fail(
                "UNEXPECTED_RECOVERY_FAILED",
                "a crash run expecting recovery emitted RECOVERY_FAILED",
            )
        second = min(
            (
                event
                for event in self.fusion_starts
                if event.data.generation >= 2
                and event.mono_us >= self.fault_us
            ),
            key=lambda event: (event.mono_us, event.data.generation),
            default=None,
        )
        if (started or stable_events) and second is None:
            self._invalid("UNVERIFIABLE_RESTART", "recovery events have no new generation")
        if second is None:
            self._fail("RECOVERY_NOT_RESTARTED", "fusion generation 2 never started")
            self.stable_us = None
            return
        if second.data.generation != 2:
            self._invalid(
                "RECOVERY_GENERATION",
                f"fusion restarted at generation {second.data.generation}, "
                "expected 2 after the generation 1 crash",
            )
        if second.data.pid == self.fusion_gen1_pid:
            self._fail("REUSED_PID", "fusion generation 2 reused the generation 1 pid")
        if second.mono_us < self.fusion_exit.mono_us:
            self._invalid("RESTART_BEFORE_EXIT", "generation 2 started before generation 1 exited")

        stable_generation = second.data.generation
        # Warmup and pre-fault episodes do not describe the recovery after
        # this fault.  Only post-fault announcements can qualify.
        post_fault_started = [
            event for event in started if event.mono_us >= self.fault_us
        ]
        identified_started = [
            event
            for event in post_fault_started
            if self._check_recovery_identity(event)
        ]
        matching_started = [
            event
            for event in identified_started
            if event.data.generation == stable_generation
        ]
        for event in identified_started:
            if event.data.generation != stable_generation:
                self._invalid(
                    "RECOVERY_GENERATION",
                    "RECOVERY_STARTED does not name the restarted generation",
                )
                break
        if len(matching_started) > 1:
            self._fail(
                "DUPLICATE_RECOVERY_STARTED",
                "multiple RECOVERY_STARTED events for the restarted generation",
            )
        elif not post_fault_started:
            self._invalid(
                "MISSING_RECOVERY_STARTED",
                "generation 2 started without a RECOVERY_STARTED event",
            )

        post_fault_stable = [
            event for event in stable_events if event.mono_us >= self.fault_us
        ]
        identified_stable = [
            event
            for event in post_fault_stable
            if self._check_recovery_identity(event)
        ]
        generation_matched = [
            event
            for event in identified_stable
            if event.data.generation == stable_generation
        ]
        stable_candidates: list[c.Event] = []
        for event in generation_matched:
            if event.mono_us < second.mono_us:
                self._invalid(
                    "RECOVERY_ATTRIBUTION",
                    "RECOVERY_STABLE precedes the restarted generation",
                )
                continue
            stable_candidates.append(event)
        if len(stable_candidates) > 1:
            self._fail(
                "DUPLICATE_RECOVERY_STABLE",
                "multiple RECOVERY_STABLE events for the recovered generation",
            )
        stable = (
            min(stable_candidates, key=lambda event: event.mono_us)
            if stable_candidates
            else None
        )
        if stable is None:
            if not post_fault_stable:
                self._fail(
                    "RECOVERY_NOT_STABLE",
                    "no RECOVERY_STABLE event after the fault",
                )
            elif not identified_stable:
                pass  # explicit identity contradiction already recorded
            elif not generation_matched:
                self._invalid(
                    "RECOVERY_GENERATION",
                    "RECOVERY_STABLE does not name the recovered generation",
                )

        ordered = sorted(cycles, key=lambda cycle: cycle.data.cycle_index)
        # CONTROL_CYCLE carries no Fusion generation, so this window can only
        # be linked to the restart by time.  Do not claim per-generation cycle
        # correlation that v1 does not encode.
        valid = [
            cycle
            for cycle in ordered
            if cycle.data.release_us >= second.mono_us
            and cycle.mono_us >= second.mono_us
            and cycle.data.output_valid
            and cycle.data.output_mode is c.OutputMode.NORMAL
        ]
        stable_run, premature = self._stable_run(valid)
        if stable is not None and stable_run is not None:
            if stable.mono_us < stable_run.mono_us:
                self._fail(
                    "PREMATURE_RECOVERY_STABLE",
                    "RECOVERY_STABLE precedes three consecutive valid cycles",
                )
        elif stable is not None and premature:
            self._fail(
                "PREMATURE_RECOVERY_STABLE",
                "three valid cycles exist but finish after RECOVERY_STABLE",
            )
        elif stable is not None:
            self._fail(
                "INSUFFICIENT_STABLE_CYCLES",
                "fewer than three consecutive valid NORMAL cycles after restart",
            )
        if stable is not None and stable.mono_us < self.fault_us:
            self._fail("NEGATIVE_RECOVERY_TIME", "RECOVERY_STABLE precedes the fault")

        if stable is None:
            self.stable_us = None
        else:
            self.stable_us = stable.mono_us
        if exits and self.stable_us is not None:
            if max(event.mono_us for event in exits) < self.stable_us:
                self._fail(
                    "FALLBACK_EXIT_BEFORE_STABLE",
                    "FALLBACK_EXIT precedes RECOVERY_STABLE",
                )
        if enters and not exits:
            self._fail("MISSING_FALLBACK_EXIT", "fallback never exited")

        if second is not None and self.fault_us is not None:
            for cycle in cycles:
                if (
                    cycle.data.release_us >= self.fault_us
                    and cycle.mono_us < second.mono_us
                    and cycle.data.output_mode is c.OutputMode.NORMAL
                ):
                    self._fail(
                        "STALE_GENERATION_OUTPUT",
                        f"cycle {cycle.data.cycle_index} reported NORMAL before restart",
                    )
                    break

    def _stable_run(
        self, valid: list[c.ControlCycleEvent]
    ) -> tuple[c.ControlCycleEvent | None, bool]:
        needed = self.experiment.recovery.stable_cycles
        runs: list[list[c.ControlCycleEvent]] = []
        current: list[c.ControlCycleEvent] = []
        for cycle in valid:
            if (
                current
                and cycle.data.cycle_index != current[-1].data.cycle_index + 1
            ):
                runs.append(current)
                current = []
            current.append(cycle)
        if current:
            runs.append(current)
        for run in runs:
            if len(run) >= needed:
                return run[needed - 1], False
        return None, any(len(run) >= needed for run in runs)

    # -- unprotected chain ------------------------------------------------

    def unprotected_chain(self) -> None:
        self._fault()
        ok = self._fusion_crash()
        failed_ipc = self._failed_ipc()
        self._cleanup()
        if not ok or failed_ipc is None or self.fault_us is None:
            return
        if any(
            event.data.generation >= 2 for event in self.fusion_starts
        ):
            self._fail("UNEXPECTED_RESTART", "unprotected run restarted fusion")
        recovery_kinds = (
            "RECOVERY_STARTED",
            "RECOVERY_STABLE",
            "RECOVERY_FAILED",
        )
        if any(self.by_kind[kind] for kind in recovery_kinds):
            self._fail("UNEXPECTED_RECOVERY", "unprotected run emitted recovery events")

        boundary = failed_ipc.mono_us
        after = [
            cycle
            for cycle in self.by_kind["CONTROL_CYCLE"]
            if cycle.mono_us >= boundary
        ]
        unavailable = [
            cycle
            for cycle in after
            if cycle.data.output_mode is c.OutputMode.UNAVAILABLE
            and not cycle.data.output_valid
        ]
        if not unavailable:
            self._fail("MISSING_UNAVAILABLE_OUTPUT", "no UNAVAILABLE control cycle")
        if len(unavailable) != len(after):
            self._fail(
                "UNPROTECTED_OUTPUT_NOT_UNAVAILABLE",
                "a post-crash cycle is not UNAVAILABLE",
            )
        limit = self.experiment.run.ipc_timeout_us + IPC_LATENCY_MARGIN_US
        for event in self.by_kind["IPC_RESULT"]:
            if event.data.elapsed_us > limit:
                self._fail(
                    "IPC_LATENCY_EXCEEDED",
                    f"IPC_RESULT elapsed_us={event.data.elapsed_us} exceeds {limit}",
                )
                break

    # -- ipc_delay chains -------------------------------------------------

    def _delay_ipc(self) -> c.IpcResultEvent | None:
        """Require a real REPLY-phase timeout from control towards fusion."""
        timeout_us = self.experiment.run.ipc_timeout_us
        candidates = [
            event
            for event in self.by_kind["IPC_RESULT"]
            if event.source_id is c.SourceId.CONTROL
            and event.data.result != "OK"
            and self.fault_us is not None
            and event.mono_us >= self.fault_us
        ]
        if not candidates:
            self._fail("MISSING_FAILED_IPC", "no failed control IPC_RESULT after the fault")
            return None
        first = min(candidates, key=lambda event: event.mono_us)
        for event in candidates:
            if event.data.peer is not c.Service.FUSION:
                self._invalid("IPC_PEER", "failed IPC peer is not fusion")
            if event.data.result not in _IPC_TIMEOUT_RESULTS:
                # The unprotected comparison can additionally surface a stale
                # sample while the delayed reply is still being consumed.  A
                # REPLY timeout is still proven separately by LATE_REPLY.
                if self.mode is c.Mode.UNPROTECTED:
                    continue
                self._fail(
                    "IPC_RESULT_NOT_TIMEOUT",
                    f"IPC_RESULT result {event.data.result!r} is not a REPLY timeout",
                )
                break
            if (
                self.mode is c.Mode.PROTECTED
                and event.data.elapsed_us < timeout_us
            ):
                self._fail(
                    "IPC_TIMEOUT_EARLY",
                    f"IPC_RESULT timed out after {event.data.elapsed_us} us "
                    f"< {timeout_us} us",
                )
                break
            if event.data.elapsed_us > timeout_us + IPC_LATENCY_MARGIN_US:
                self._fail(
                    "IPC_LATENCY_EXCEEDED",
                    f"IPC_RESULT elapsed_us={event.data.elapsed_us} exceeds "
                    f"{timeout_us + IPC_LATENCY_MARGIN_US}",
                )
                break
        return first

    def _delay_late_replies(self) -> None:
        """Prove the reply, not the send, was delayed: fusion answers late."""
        fault = self.experiment.fault
        assert isinstance(fault, c.DelayFault)
        delay_us = fault.delay_ms * 1000
        late = [
            event
            for event in self.by_kind["IPC_RESULT"]
            if event.source_id is c.SourceId.FUSION
            and event.data.result == "LATE_REPLY"
        ]
        if not late:
            self._fail(
                "MISSING_LATE_REPLY",
                "no fusion LATE_REPLY IPC_RESULT proves a REPLY-phase timeout",
            )
            return
        timed_out = {
            event.data.request_id
            for event in self.by_kind["IPC_RESULT"]
            if event.source_id is c.SourceId.CONTROL
            and event.data.result in _IPC_TIMEOUT_RESULTS
        }
        if not any(event.data.request_id in timed_out for event in late):
            self._fail(
                "LATE_REPLY_UNMATCHED",
                "no LATE_REPLY answers a control request that timed out",
            )
        for event in late:
            if event.data.peer is not c.Service.CONTROL:
                self._invalid("IPC_PEER", "late reply peer is not control")
                break
            if event.data.elapsed_us > delay_us + IPC_LATENCY_MARGIN_US:
                self._fail(
                    "DELAY_BOUND_EXCEEDED",
                    f"LATE_REPLY elapsed_us={event.data.elapsed_us} exceeds the "
                    f"declared {delay_us} us delay",
                )
                break

    def _delay_exit_guard(self, clear_us: int) -> None:
        """No child may die inside the window; cleanup exits are clean.

        The supervisor reaps every child before ``RUN_END`` even on a healthy
        delay run, so a zero-status exit after the window is expected.  A
        nonzero status or any exit before the fault clears is not.
        """
        for event in self.by_kind["PROCESS_EXITED"]:
            if event.data.exit_status != 0:
                self._fail(
                    "UNEXPECTED_PROCESS_EXIT",
                    f"{event.data.service.value} generation "
                    f"{event.data.generation} exited with status "
                    f"{event.data.exit_status}",
                )
                continue
            if event.mono_us < clear_us:
                self._fail(
                    "UNEXPECTED_PROCESS_EXIT",
                    f"{event.data.service.value} exited before the delay window closed",
                )

    def _delay_live_generation(self) -> int | None:
        """Require exactly one fusion generation and no recovery restart."""
        starts = [
            event
            for event in self.by_kind["PROCESS_STARTED"]
            if event.data.service is c.Service.FUSION
        ]
        if len(starts) != 1:
            self._fail(
                "UNEXPECTED_RESTART",
                f"{len(starts)} fusion PROCESS_STARTED events in an ipc_delay run",
            )
            return None
        for kind in ("RECOVERY_STARTED", "RECOVERY_FAILED"):
            if self.by_kind[kind]:
                self._fail(
                    "UNEXPECTED_RECOVERY",
                    f"{kind} is not possible without a restart",
                )
        return starts[0].data.generation

    def _fault_clear(self) -> c.FaultClearedEvent | None:
        """Require exactly one FAULT_CLEARED that ends the delay window."""
        fault = self.experiment.fault
        assert isinstance(fault, c.DelayFault)
        clears = self.by_kind["FAULT_CLEARED"]
        if len(clears) != 1:
            self._fail(
                "MISSING_FAULT_CLEARED",
                f"{len(clears)} FAULT_CLEARED events; the delay window never closed",
            )
            return None
        clear = clears[0]
        data = clear.data
        if (
            data.fault_id != fault.id
            or data.type is not c.FaultType.IPC_DELAY
            or data.target != "fusion"
        ):
            self._invalid("FAULT_MISMATCH", "FAULT_CLEARED identity differs from the experiment")
        applied = self.by_kind["FAULT_APPLIED"]
        if applied and clear.mono_us < applied[0].mono_us:
            self._invalid("CHAIN_ORDER", "FAULT_CLEARED precedes FAULT_APPLIED")
        return clear

    def _delay_window(self, clear: c.FaultClearedEvent) -> None:
        """Enforce the bounded, self-clearing hold window."""
        fault = self.experiment.fault
        assert isinstance(fault, c.DelayFault)
        assert self.fault_us is not None
        delta = clear.mono_us - self.fault_us
        delay_us = fault.delay_ms * 1000
        hold_us = fault.hold_ms * 1000
        if delta < delay_us:
            self._fail(
                "DELAY_WINDOW_TOO_SHORT",
                f"window lasted {delta} us, shorter than one {delay_us} us delay",
            )
        if delta > hold_us + DELAY_WINDOW_MARGIN_US:
            self._fail(
                "DELAY_WINDOW_TOO_LONG",
                f"window lasted {delta} us, beyond hold {hold_us} us + "
                f"{DELAY_WINDOW_MARGIN_US} us margin",
            )
        if delta > DELAY_WINDOW_CAP_US:
            self._fail(
                "DELAY_WINDOW_TOO_LONG",
                f"window lasted {delta} us, beyond the {DELAY_WINDOW_CAP_US} us cap",
            )

    def _delay_active_cycles(
        self, clear_us: int, *, settled: bool = False
    ) -> list[c.ControlCycleEvent]:
        """Return control cycles scheduled inside the fault window.

        With ``settled`` the last cycle must finish at least one period before
        the clear instant, so a release that races the window teardown is not
        forced to degrade.
        """
        assert self.fault_us is not None
        period = self.experiment.run.period_us
        cycles = [
            cycle
            for cycle in sorted(
                self.by_kind["CONTROL_CYCLE"],
                key=lambda event: event.data.cycle_index,
            )
            if self.fault_us <= cycle.data.release_us < clear_us
        ]
        if settled:
            cycles = [
                cycle
                for cycle in cycles
                if cycle.data.release_us + period <= clear_us
            ]
        return cycles

    def _delay_failover(self, failed: c.IpcResultEvent, clear_us: int) -> None:
        """Validate the control fallback boundary around the delay window."""
        enters = self.by_kind["FALLBACK_ENTER"]
        exits = self.by_kind["FALLBACK_EXIT"]
        if not enters:
            self._fail("MISSING_FALLBACK", "control never entered fallback")
            return
        if len(exits) != len(enters):
            self._fail(
                "FALLBACK_UNBALANCED",
                f"{len(enters)} FALLBACK_ENTER vs {len(exits)} FALLBACK_EXIT",
            )
        for event in (*enters, *exits):
            if (
                event.data.service is not c.Service.CONTROL
                or event.source_id is not c.SourceId.CONTROL
            ):
                self._invalid("FALLBACK_SERVICE", "fallback events must come from control")
        # A pre-fault transient fallback is unrelated to the delay window.
        fault_enters = [
            event for event in enters
            if self.fault_us is not None and event.mono_us >= self.fault_us
        ]
        if not fault_enters:
            self._fail(
                "MISSING_FALLBACK", "control never entered fallback after the fault"
            )
            return
        first_enter = min(fault_enters, key=lambda event: event.mono_us)
        if first_enter.mono_us + FALLBACK_ORDER_MARGIN_US < failed.mono_us:
            self._invalid(
                "CHAIN_ORDER", "fallback was entered before the observed IPC failure"
            )
        if first_enter.mono_us > clear_us:
            self._fail("FALLBACK_AFTER_CLEAR", "fallback started after the window closed")
        if not exits:
            self._fail("MISSING_FALLBACK_EXIT", "fallback never exited")

    def protected_delay_chain(self) -> None:
        assert isinstance(self.experiment.fault, c.DelayFault)
        self._fault()
        self._cleanup()
        generation = self._delay_live_generation()
        failed = self._delay_ipc() if self.fault_us is not None else None
        self._delay_late_replies()
        clear = self._fault_clear()
        if clear is not None:
            self._delay_exit_guard(clear.mono_us)
        if self.fault_us is None or failed is None or clear is None:
            return
        self._delay_window(clear)

        active = self._delay_active_cycles(clear.mono_us, settled=True)
        if not active:
            self._fail("MISSING_DEGRADED_OUTPUT", "no control cycle inside the window")
        failed_ids = {
            event.data.request_id
            for event in self.by_kind["IPC_RESULT"]
            if event.source_id is c.SourceId.CONTROL
            and event.data.result in _IPC_TIMEOUT_RESULTS
        }
        for cycle in active:
            if (
                cycle.data.output_mode is not c.OutputMode.DEGRADED
                or not cycle.data.output_valid
            ):
                self._fail(
                    "STALE_REPLY_ACCEPTED",
                    f"cycle {cycle.data.cycle_index} did not degrade after the fault",
                )
                break
            if cycle.data.speed_mm_s != 0:
                self._fail(
                    "DEGRADED_OUTPUT_INVALID",
                    f"cycle {cycle.data.cycle_index} did not report zero speed",
                )
                break
            request = cycle.data.request_id
            if request is None or request not in failed_ids:
                self._fail(
                    "MISSING_FAILED_IPC",
                    f"cycle {cycle.data.cycle_index} has no matching timeout",
                )
                break

        self._delay_failover(failed, clear.mono_us)

        stable_events = self.by_kind["RECOVERY_STABLE"]
        post_fault_stable = [
            event for event in stable_events if event.mono_us >= self.fault_us
        ]
        identified_stable = [
            event
            for event in post_fault_stable
            if self._check_recovery_identity(event)
        ]
        generation_matched = [
            event
            for event in identified_stable
            if generation is not None and event.data.generation == generation
        ]
        if len(generation_matched) > 1:
            self._fail(
                "DUPLICATE_RECOVERY_STABLE",
                "multiple RECOVERY_STABLE events for the live generation",
            )
        stable = (
            min(generation_matched, key=lambda event: event.mono_us)
            if generation_matched
            else None
        )
        if stable is None:
            if not post_fault_stable:
                self._fail(
                    "MISSING_RECOVERY_STABLE",
                    "no RECOVERY_STABLE event after the fault",
                )
            elif not identified_stable:
                pass  # explicit identity contradiction already recorded
            elif generation is not None and not generation_matched:
                self._invalid(
                    "RECOVERY_GENERATION",
                    "RECOVERY_STABLE does not name the live fusion generation",
                )
        else:
            if stable.mono_us < clear.mono_us:
                self._fail(
                    "PREMATURE_RECOVERY_STABLE",
                    "RECOVERY_STABLE precedes the end of the delay window",
                )
            post = [
                cycle
                for cycle in self.by_kind["CONTROL_CYCLE"]
                if cycle.data.release_us + self.experiment.run.period_us
                > clear.mono_us
                and cycle.data.output_valid
                and cycle.data.output_mode is c.OutputMode.NORMAL
            ]
            settled, _ = self._stable_run(
                sorted(post, key=lambda event: event.data.cycle_index)
            )
            if settled is None:
                self._fail(
                    "INSUFFICIENT_STABLE_CYCLES",
                    "fewer than the required consecutive valid NORMAL cycles "
                    "after the window",
                )
            elif stable.mono_us < settled.mono_us:
                self._fail(
                    "PREMATURE_RECOVERY_STABLE",
                    "RECOVERY_STABLE precedes the required valid cycles",
                )
            self.stable_us = stable.mono_us

        exits = self.by_kind["FALLBACK_EXIT"]
        if exits and stable is not None:
            if max(event.mono_us for event in exits) < stable.mono_us:
                self._fail(
                    "FALLBACK_EXIT_BEFORE_STABLE",
                    "FALLBACK_EXIT precedes RECOVERY_STABLE",
                )

    def unprotected_delay_chain(self) -> None:
        assert isinstance(self.experiment.fault, c.DelayFault)
        self._fault()
        self._cleanup()
        self._delay_live_generation()
        if any(self.by_kind[kind] for kind in ("FALLBACK_ENTER", "FALLBACK_EXIT")):
            self._fail("UNEXPECTED_FALLBACK", "unprotected run entered fallback")
        if any(
            self.by_kind[kind]
            for kind in ("RECOVERY_STARTED", "RECOVERY_STABLE", "RECOVERY_FAILED")
        ):
            self._fail("UNEXPECTED_RECOVERY", "unprotected run emitted recovery events")
        failed = self._delay_ipc() if self.fault_us is not None else None
        self._delay_late_replies()
        clear = self._fault_clear()
        if clear is not None:
            self._delay_exit_guard(clear.mono_us)
        if self.fault_us is None or failed is None or clear is None:
            return
        self._delay_window(clear)

        # A 30 ms delay against a 30 ms timeout is not uniformly fatal: some
        # delayed replies still beat the timer and some releases are skipped.
        # Require only that the fault is observable as at least one bounded
        # UNAVAILABLE cycle; NORMAL late completions and skips are allowed.
        active = self._delay_active_cycles(clear.mono_us)
        unavailable = [
            cycle
            for cycle in active
            if cycle.data.output_mode is c.OutputMode.UNAVAILABLE
            and not cycle.data.output_valid
        ]
        if not unavailable:
            self._fail(
                "MISSING_UNAVAILABLE_OUTPUT",
                "no UNAVAILABLE control cycle inside the fault window",
            )
        resumed = [
            cycle
            for cycle in self.by_kind["CONTROL_CYCLE"]
            if cycle.data.release_us >= clear.mono_us
            and cycle.data.output_valid
            and cycle.data.output_mode is c.OutputMode.NORMAL
        ]
        if not resumed:
            self._fail(
                "MISSING_RESUMED_OUTPUT",
                "control never resumed NORMAL output after the window",
            )

    # -- P1 bounded CPU-load / virtual-sensor chains ----------------------

    _SENSOR_MODE_REASON = {
        c.SensorFaultMode.STALE_TIMESTAMP: "stale_timestamp",
        c.SensorFaultMode.INVALID_STATUS: "invalid_status",
        c.SensorFaultMode.BOUNDED_VALUE_ANOMALY: "value_anomaly",
        c.SensorFaultMode.DELAYED_UPDATE: "delayed_update",
    }

    def _p1_fault(self) -> None:
        """Check the frozen P1 fault identity, schedule and bounded clear."""
        fault = self.experiment.fault
        assert isinstance(fault, (c.CpuLoadFault, c.SensorFault))
        cpu = isinstance(fault, c.CpuLoadFault)
        target = "cpuload" if cpu else "sensor"
        expected_type = c.FaultType.CPU_LOAD if cpu else c.FaultType.SENSOR_FAULT
        producer = c.SourceId.CPULOAD if cpu else c.SourceId.SENSOR
        requested = self.by_kind["FAULT_REQUESTED"]
        applied = self.by_kind["FAULT_APPLIED"]
        cleared = self.by_kind["FAULT_CLEARED"]
        self.fault_us = None
        self.fault_clear_us = None
        if len(requested) != 1 or len(applied) != 1 or len(cleared) != 1:
            self._invalid(
                "FAULT_EVENT_COUNT",
                f"FAULT_REQUESTED={len(requested)} "
                f"FAULT_APPLIED={len(applied)} FAULT_CLEARED={len(cleared)}",
            )
            return
        if requested[0].source_id is not c.SourceId.SUPERVISOR:
            self._invalid("FAULT_SOURCE", "FAULT_REQUESTED must come from supervisor")
        requested_data = requested[0].data
        if (
            requested_data.fault_id != fault.id
            or requested_data.type is not expected_type
            or requested_data.target != target
        ):
            self._invalid(
                "FAULT_MISMATCH", "FAULT_REQUESTED identity differs from the experiment"
            )
        for event in applied:
            if event.source_id is not producer:
                self._invalid(
                    "FAULT_SOURCE",
                    f"FAULT_APPLIED must come from {producer.value}",
                )
            data = event.data
            if (
                data.fault_id != fault.id
                or data.type is not expected_type
                or data.target != target
            ):
                self._invalid(
                    "FAULT_MISMATCH", "FAULT_APPLIED identity differs from the experiment"
                )
        for event in cleared:
            if event.source_id is not producer:
                self._invalid(
                    "FAULT_SOURCE",
                    f"FAULT_CLEARED must come from {producer.value}",
                )
            data = event.data
            if (
                data.fault_id != fault.id
                or data.type is not expected_type
                or data.target != target
            ):
                self._invalid(
                    "FAULT_MISMATCH", "FAULT_CLEARED identity differs from the experiment"
                )
        scheduled = self.start_us + fault.at_ms * 1000
        applied_us = applied[0].data.actual_time_us
        self.fault_us = applied_us
        if applied_us < scheduled or applied_us > scheduled + 1_000_000:
            self._invalid(
                "FAULT_TIMING",
                f"FAULT_APPLIED is {applied_us - scheduled} us from the schedule",
            )
        window_start = self.start_us + self.experiment.run.warmup_ms * 1000
        window_end = self.start_us + self.experiment.run.duration_ms * 1000
        if not window_start <= applied_us < window_end:
            self._invalid("FAULT_TIMING", "FAULT_APPLIED is outside the analysis window")
        clear_us = cleared[0].mono_us
        self.fault_clear_us = clear_us
        if clear_us < applied_us:
            self._invalid("FAULT_CLEAR_TIMING", "FAULT_CLEARED precedes FAULT_APPLIED")
            return
        duration_us = fault.duration_ms * 1000
        tolerance_us = max(DELAY_WINDOW_MARGIN_US, duration_us // 10)
        if abs((clear_us - applied_us) - duration_us) > tolerance_us:
            self._invalid(
                "FAULT_CLEAR_TIMING",
                f"bounded duration {clear_us - applied_us} us differs from "
                f"{duration_us} us",
            )

    def _p1_processes(self) -> None:
        """Require one healthy generation and no restart/recovery machinery."""
        self._cleanup()
        services = [c.Service.SENSOR, c.Service.FUSION, c.Service.CONTROL]
        if isinstance(self.experiment.fault, c.CpuLoadFault):
            services.append(c.Service.CPULOAD)
        for service in services:
            starts = [
                event
                for event in self.by_kind["PROCESS_STARTED"]
                if event.data.service is service
            ]
            exits = [
                event
                for event in self.by_kind["PROCESS_EXITED"]
                if event.data.service is service
            ]
            if len(starts) != 1 or len(exits) != 1:
                self._invalid(
                    "PROCESS_GENERATION_COUNT",
                    f"{service.value} starts={len(starts)} exits={len(exits)}",
                )
                continue
            if starts[0].data.generation != 1 or exits[0].data.generation != 1:
                self._invalid(
                    "PROCESS_GENERATION_COUNT",
                    f"{service.value} is not generation 1",
                )
            if exits[0].data.exit_status != 0:
                self._fail(
                    "UNEXPECTED_PROCESS_EXIT",
                    f"{service.value} exited with status {exits[0].data.exit_status}",
                )
        if any(
            self.by_kind[kind]
            for kind in ("RECOVERY_STARTED", "RECOVERY_STABLE", "RECOVERY_FAILED")
        ):
            self._invalid(
                "UNEXPECTED_RECOVERY", "restart/recovery events in a bounded P1 run"
            )

    def _p1_cpu_load(self) -> None:
        fault = self.experiment.fault
        assert isinstance(fault, c.CpuLoadFault)
        samples = [
            event
            for event in self.by_kind["CPU_LOAD"]
            if event.source_id is c.SourceId.CPULOAD
        ]
        if not samples:
            self._invalid("MISSING_LOAD_MEASUREMENT", "no CPU_LOAD telemetry sample")
            return
        last = max(samples, key=lambda event: (event.mono_us, event.seq))
        data = last.data
        if data.intensity_percent != fault.intensity_percent:
            self._invalid(
                "LOAD_INTENSITY_MISMATCH",
                f"measured intensity {data.intensity_percent} != "
                f"{fault.intensity_percent}",
            )
        expected = Decimal(fault.intensity_percent)
        if abs(data.measured_percent - expected) > Decimal(20):
            self._fail(
                "LOAD_DUTY_OUT_OF_BOUND",
                f"measured {data.measured_percent} percent for a "
                f"{fault.intensity_percent} percent request",
            )

    def _p1_sensor(self) -> None:
        fault = self.experiment.fault
        assert isinstance(fault, c.SensorFault)
        assert self.fault_us is not None and self.fault_clear_us is not None
        states = [
            event
            for event in self.by_kind["SENSOR_FAULT"]
            if event.source_id is c.SourceId.SENSOR
        ]
        ordered: list[c.SensorFaultMode] = []
        for event in sorted(states, key=lambda item: item.mono_us):
            mode = event.data.mode
            if event.data.active and mode not in ordered:
                ordered.append(mode)
        if ordered != list(fault.modes):
            self._invalid(
                "SENSOR_MODE_SEQUENCE",
                f"observed {[mode.value for mode in ordered]} "
                f"expected {[mode.value for mode in fault.modes]}",
            )
        for event in states:
            if event.data.active:
                expected_reason = self._SENSOR_MODE_REASON[event.data.mode]
                if event.data.reason != expected_reason:
                    self._invalid(
                        "SENSOR_MODE_REASON",
                        f"{event.data.mode.value} reason is "
                        f"{event.data.reason!r}, expected {expected_reason!r}",
                    )
                if not self.fault_us <= event.mono_us <= self.fault_clear_us:
                    self._invalid(
                        "SENSOR_STATE_TIMING",
                        "active sensor fault state is outside the fault window",
                    )
        recovered = [
            event
            for event in states
            if not event.data.active
            and event.mono_us >= self.fault_clear_us
            and event.data.reason == "recovered_valid"
        ]
        if not recovered:
            self._invalid(
                "SENSOR_NO_RECOVERY_STATE",
                "no inactive recovered_valid SENSOR_FAULT transition",
            )
        active_cycles = [
            cycle
            for cycle in self.by_kind["CONTROL_CYCLE"]
            if self.fault_us <= cycle.data.release_us < self.fault_clear_us
        ]
        if not active_cycles:
            self._invalid("SENSOR_NO_CYCLES", "no control cycles in the fault window")
            return
        if self.mode is c.Mode.PROTECTED:
            enters = [
                event
                for event in self.by_kind["FALLBACK_ENTER"]
                if event.source_id is c.SourceId.CONTROL
                and event.mono_us >= self.fault_us
            ]
            expected_reason = self._SENSOR_MODE_REASON[fault.modes[0]]
            if not enters:
                self._fail(
                    "MISSING_FALLBACK_ENTER",
                    "protected sensor fault never entered the fallback policy",
                )
            elif enters[0].data.reason != expected_reason:
                self._invalid(
                    "FALLBACK_REASON",
                    f"first fallback reason {enters[0].data.reason!r} "
                    f"expected {expected_reason!r}",
                )
            degraded = [
                cycle
                for cycle in active_cycles
                if cycle.data.output_mode is c.OutputMode.DEGRADED
                and cycle.data.output_valid
            ]
            if not degraded:
                self._fail(
                    "MISSING_DEGRADED_OUTPUT",
                    "no DEGRADED valid control cycle inside the sensor fault",
                )
            exits = [
                event
                for event in self.by_kind["FALLBACK_EXIT"]
                if event.source_id is c.SourceId.CONTROL
                and event.mono_us >= self.fault_clear_us
            ]
            if not exits:
                self._fail(
                    "MISSING_FALLBACK_EXIT",
                    "protected sensor fault did not leave fallback",
                )
        else:
            if any(
                self.by_kind[kind] for kind in ("FALLBACK_ENTER", "FALLBACK_EXIT")
            ):
                self._fail(
                    "UNEXPECTED_FALLBACK", "unprotected run entered fallback"
                )
            unavailable = [
                cycle
                for cycle in active_cycles
                if not cycle.data.output_valid
                and cycle.data.output_mode is c.OutputMode.UNAVAILABLE
            ]
            if not unavailable:
                self._fail(
                    "MISSING_UNAVAILABLE_OUTPUT",
                    "unprotected run did not expose the sensor fault",
                )
        resumed = [
            cycle
            for cycle in self.by_kind["CONTROL_CYCLE"]
            if cycle.data.release_us >= self.fault_clear_us
            and cycle.data.output_valid
            and cycle.data.output_mode is c.OutputMode.NORMAL
        ]
        if not resumed:
            self._fail(
                "MISSING_RESUMED_OUTPUT",
                "control never resumed NORMAL output after the sensor fault",
            )

    def p1_chain(self) -> None:
        """Verify one bounded P1 CPU-load or virtual-sensor run."""
        fault = self.experiment.fault
        assert isinstance(fault, (c.CpuLoadFault, c.SensorFault))
        self._p1_fault()
        self._p1_processes()
        if isinstance(fault, c.CpuLoadFault):
            self._p1_cpu_load()
        else:
            if self.fault_us is not None and self.fault_clear_us is not None:
                self._p1_sensor()

        try:
            computed = metrics_module.compute_metrics(self.events, self.experiment)
        except metrics_module.MetricsError as exc:
            self._invalid("METRICS_ERROR", str(exc))
            return
        for reason in computed.invalid_reasons:
            self._invalid("METRICS_INVALID", reason)
        for reason in computed.failure_reasons:
            self._fail("METRICS_FAILURE", reason)

        classification = metrics_module.assertion_class(self.experiment)
        outcomes = metrics_module.evaluate_assertions(computed, self.experiment)
        results: list[AssertionResult] = []
        for outcome in outcomes:
            results.append(
                AssertionResult(
                    metric=outcome.metric.value,
                    op=outcome.op.value,
                    expected=_decimal_text(outcome.expected) or "0",
                    actual=_decimal_text(outcome.actual),
                    status=outcome.status.value,
                    advisory=classification is not c.AssertionClass.REQUIRED,
                    classification=classification.value,
                )
            )
            if outcome.status is c.AssertionStatus.INVALID:
                self._invalid(
                    "ASSERTION_INVALID",
                    f"{outcome.metric.value} cannot be computed",
                )
            elif (
                outcome.status is c.AssertionStatus.FAIL
                and classification is c.AssertionClass.REQUIRED
            ):
                self._fail(
                    "ASSERTION_FAILED",
                    outcome.reason
                    or f"{outcome.metric.value} breached its required target",
                )
        self.assertions = tuple(results)
        self.metrics = {
            metric.value: computed.value_for(metric) for metric in c.Metric
        }

    # -- metrics and assertions ------------------------------------------

    def evaluate(self) -> None:
        missed = sum(
            1
            for cycle in self.window_cycles
            if cycle.data.finish_us > cycle.data.deadline_us
        ) + self.window_skips
        valid = sum(
            1
            for cycle in self.window_cycles
            if cycle.data.output_valid
            and cycle.data.output_mode
            in (c.OutputMode.NORMAL, c.OutputMode.DEGRADED)
        )
        denominator = Decimal(self.window_expected)
        self.metrics = {
            c.Metric.DEADLINE_MISS_RATE.value: Decimal(missed) / denominator,
            c.Metric.VALID_OUTPUT_RATE.value: Decimal(valid) / denominator,
            c.Metric.TELEMETRY_REQUIRED_DROPPED.value: Decimal(0),
        }
        declares_recovery = any(
            assertion.metric is c.Metric.RECOVERY_DURATION_MS
            for assertion in self.experiment.assertions
        )
        recovery_ms = (
            None
            if self.stable_us is None
            else Decimal(self.stable_us - (self.fault_us or 0)) / Decimal(1000)
        )
        if declares_recovery:
            self.metrics[c.Metric.RECOVERY_DURATION_MS.value] = recovery_ms
        elif (
            self.mode is c.Mode.PROTECTED
            and isinstance(self.experiment.fault, c.DelayFault)
        ):
            # The frozen fusion-delay experiment asserts no recovery target;
            # still expose the measured time as a derived, non-asserted metric.
            self.metrics["derived.recovery_duration_ms"] = recovery_ms
        else:
            self.metrics[c.Metric.RECOVERY_DURATION_MS.value] = None

        results: list[AssertionResult] = []
        for assertion in self.experiment.assertions:
            actual = self.metrics.get(assertion.metric.value)
            if actual is None:
                status = (
                    c.AssertionStatus.FAIL
                    if assertion.metric is c.Metric.RECOVERY_DURATION_MS
                    else c.AssertionStatus.INVALID
                )
            else:
                passed = _OPERATORS[assertion.op](actual, assertion.value)
                status = c.AssertionStatus.PASS if passed else c.AssertionStatus.FAIL
            advisory = self.mode is c.Mode.UNPROTECTED
            results.append(
                AssertionResult(
                    metric=assertion.metric.value,
                    op=assertion.op.value,
                    expected=_decimal_text(assertion.value) or "0",
                    actual=_decimal_text(actual),
                    status=status.value,
                    advisory=advisory,
                )
            )
            if status is c.AssertionStatus.FAIL and not advisory:
                self._fail(
                    "ASSERTION_FAILED",
                    f"{assertion.metric.value} {assertion.op.value} "
                    f"{_decimal_text(assertion.value)} was "
                    f"{_decimal_text(actual) or 'null'}",
                )
            if status is c.AssertionStatus.INVALID:
                self._invalid(
                    "ASSERTION_INVALID", f"{assertion.metric.value} cannot be computed"
                )
        self.assertions = tuple(results)

    # -- result -----------------------------------------------------------

    def result(self) -> RunEvidence:
        reasons = tuple(self.invalid) + tuple(self.failures)
        if self.invalid:
            verdict = c.Verdict.INVALID
        elif self.failures:
            verdict = c.Verdict.FAIL
        else:
            verdict = c.Verdict.PASS
        metrics = {
            name: _decimal_text(value) for name, value in self.metrics.items()
        }
        return RunEvidence(
            verdict=verdict,
            reasons=reasons,
            run_id=self.run_id,
            mode=self.mode.value,
            event_count=len(self.events),
            bytes_read=len(self.raw),
            events_sha256=hashlib.sha256(self.raw).hexdigest(),
            metrics=metrics,
            assertions=self.assertions,
            completed_cycles=getattr(self, "completed_cycles", 0),
            skipped_cycles=getattr(self, "skipped_cycles", 0),
            expected_cycles=getattr(self, "expected_cycles", 0),
        )


def verify_run(
    events_text: str | bytes,
    experiment_yaml_path_or_model: c.Experiment | str | Path,
    mode: c.Mode | str,
) -> RunEvidence:
    """Verify one raw T04 event stream against a frozen experiment.

    Args:
        events_text: Raw NDJSON bytes or decoded text from ``events.ndjson``.
        experiment_yaml_path_or_model: Frozen experiment path or model.  An
            unprotected run may pass the protected source experiment; the
            frozen :func:`contracts.unprotected_comparison` transform is
            applied before hashing.
        mode: Expected run mode, ``protected`` or ``unprotected``.

    Returns:
        A :class:`RunEvidence` with ``PASS``, ``FAIL``, or ``INVALID`` and
        machine-readable reasons.  Unprotected assertion results are advisory:
        that comparison is expected to breach the protected output targets.
    """
    raw = events_text.encode("utf-8") if isinstance(events_text, str) else bytes(events_text)
    digest = hashlib.sha256(raw).hexdigest()
    try:
        resolved_mode = _mode(mode)
        experiment = _resolve_experiment(experiment_yaml_path_or_model, resolved_mode)
    except (ValueError, _ExperimentError) as exc:
        return RunEvidence(
            verdict=c.Verdict.INVALID,
            reasons=(Reason("INVALID_EXPERIMENT", str(exc)),),
            run_id=None,
            mode=str(mode),
            event_count=0,
            bytes_read=len(raw),
            events_sha256=digest,
            metrics={},
        )

    verifier = _Verifier(raw, experiment, resolved_mode)
    if verifier.parse() and verifier.structure() and verifier.summaries():
        verifier._cycles()
        fault = experiment.fault
        delay = isinstance(fault, c.DelayFault)
        p1 = isinstance(fault, (c.CpuLoadFault, c.SensorFault))
        exhaust = (
            isinstance(fault, c.CrashFault)
            and experiment.name == "fusion-restart-exhaust"
        )
        if p1:
            verifier.p1_chain()
        elif fault is None:
            verifier.baseline_chain()
        elif exhaust:
            verifier.restart_exhaust_chain()
        elif resolved_mode is c.Mode.PROTECTED:
            if delay:
                verifier.protected_delay_chain()
            else:
                verifier.protected_chain()
        else:
            if delay:
                verifier.unprotected_delay_chain()
            else:
                verifier.unprotected_chain()
        if not p1 and not verifier.invalid:
            verifier.evaluate()
    return verifier.result()


__all__ = [
    "AssertionResult",
    "IPC_LATENCY_MARGIN_US",
    "MAX_EVIDENCE_BYTES",
    "Reason",
    "RunEvidence",
    "verify_run",
]
