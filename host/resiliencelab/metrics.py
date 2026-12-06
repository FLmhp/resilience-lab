"""Authoritative v1 metric computation for ResilienceLab runs.

The engine consumes already-validated :mod:`resiliencelab.contracts` event
models — parsing and schema rules stay in the frozen contract module.  It
implements the plan §5.1 rules over the analysis window
``[start + warmup, start + duration)``:

* expected cycles are the release slots that fall inside the window;
* ``cycle_index`` deduplicates events and verifies completeness;
* only ``finish_us > deadline_us`` is a deadline miss (strict ``>``);
* each explicitly skipped or unrecorded window cycle counts as one miss;
* latency percentiles are nearest-rank over completed response times;
* an unrecovered fault yields ``recovery.duration_ms = None`` (never ``0``);
* a metric with no computable sample is ``None`` and its assertion ``INVALID``;
* ``telemetry.required_dropped`` covers Control, Supervisor and Gateway.

A run that cannot be measured (missing window, incomplete cycles, negative
durations, mixed run/boot identity, sequence gaps, required drops) records
machine-readable reasons in :attr:`Metrics.invalid_reasons`; the report layer
turns those into ``Verdict.INVALID``.  Behavioural failures that still have a
measurable run are recorded in :attr:`Metrics.failure_reasons`.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Iterable, Sequence

from . import contracts as c

__all__ = [
    "AnalysisWindow",
    "AssertionOutcome",
    "LatencySummary",
    "Metrics",
    "MetricsError",
    "assertion_class",
    "compute_metrics",
    "decimal_text",
    "evaluate_assertions",
    "nearest_rank",
]

# Sources whose telemetry is required for a valid measurement (§5.1).
REQUIRED_SOURCES = (c.SourceId.CONTROL, c.SourceId.SUPERVISOR, c.SourceId.GATEWAY)

MIN_WATCHDOG_US = 60_000_000


class MetricsError(ValueError):
    """Raised when a caller supplies input that cannot form metrics at all."""


@dataclass(frozen=True)
class AnalysisWindow:
    """The measured schedule window in target monotonic microseconds."""

    start_us: int
    duration_ms: int
    warmup_ms: int
    period_us: int
    deadline_us: int
    first_index: int
    expected_cycles: int

    @property
    def start_in_window_us(self) -> int:
        return self.start_us + self.warmup_ms * 1000

    @property
    def end_us(self) -> int:
        return self.start_us + self.duration_ms * 1000


@dataclass(frozen=True)
class LatencySummary:
    """Nearest-rank latency statistics over completed window cycles."""

    p50_us: int | None
    p95_us: int | None
    p99_us: int | None
    max_us: int | None
    sample_count: int
    skipped_count: int

    def to_dict(self) -> dict[str, int | None]:
        return {
            "p50_us": self.p50_us,
            "p95_us": self.p95_us,
            "p99_us": self.p99_us,
            "max_us": self.max_us,
            "sample_count": self.sample_count,
            "skipped_count": self.skipped_count,
        }


@dataclass(frozen=True)
class AssertionOutcome:
    """One experiment assertion evaluated at full precision.

    ``classification`` is the additive FIX-009-style tag: protected runs are
    ``required``, existing unprotected comparisons are ``advisory`` and P1
    negative-control comparisons are ``expected_negative``.
    """

    metric: c.Metric
    op: c.Op
    expected: Decimal
    actual: Decimal | None
    status: c.AssertionStatus
    reason: str | None = None
    classification: c.AssertionClass = c.AssertionClass.REQUIRED


@dataclass(frozen=True)
class Metrics:
    """Recomputed metrics for one run plus its validity findings."""

    run_id: str | None
    mode: c.Mode
    window: AnalysisWindow
    expected_cycles: int
    completed_cycles: int
    skipped_cycles: int
    missing_cycles: int
    total_expected_cycles: int
    total_completed_cycles: int
    total_skipped_cycles: int
    deadline_miss_rate: Decimal | None
    valid_output_rate: Decimal | None
    fallback_rate: Decimal | None
    recovery_duration_ms: Decimal | None
    required_dropped: int | None
    latency: LatencySummary
    detection_time_us: int | None
    fallback_time_us: int | None
    max_execution_elapsed_us: int | None
    start_jitter_min_us: int | None
    start_jitter_max_us: int | None
    start_jitter_abs_us: tuple[int | None, int | None, int | None]
    fault_confirmed: bool
    unrecovered: bool
    cleanup_ok: bool | None
    load_measured_percent: Decimal | None = None
    invalid_reasons: tuple[str, ...] = field(default_factory=tuple)
    failure_reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def valid(self) -> bool:
        return not self.invalid_reasons

    @property
    def passed(self) -> bool:
        return not self.invalid_reasons and not self.failure_reasons

    def value_for(self, metric: c.Metric) -> Decimal | None:
        """Return the metric value used by assertions, or ``None``."""
        if metric is c.Metric.DEADLINE_MISS_RATE:
            return self.deadline_miss_rate
        if metric is c.Metric.VALID_OUTPUT_RATE:
            return self.valid_output_rate
        if metric is c.Metric.RECOVERY_DURATION_MS:
            return self.recovery_duration_ms
        if metric is c.Metric.TELEMETRY_REQUIRED_DROPPED:
            return (
                None if self.required_dropped is None else Decimal(self.required_dropped)
            )
        if metric is c.Metric.CONTROL_LATENCY_P95_US:
            return None if self.latency.p95_us is None else Decimal(self.latency.p95_us)
        if metric is c.Metric.CONTROL_JITTER_P99_US:
            value = self.start_jitter_abs_us[2]
            return None if value is None else Decimal(value)
        if metric is c.Metric.CONTROL_DEGRADED_RATE:
            return self.fallback_rate
        if metric is c.Metric.LOAD_MEASURED_PERCENT:
            return self.load_measured_percent
        raise MetricsError(f"unknown metric {metric.value!r}")

    def report_metrics(self) -> c.ReportMetrics:
        """Return the frozen report metrics model."""
        return c.ReportMetrics(
            **{
                "control.deadline_miss_rate": self.deadline_miss_rate,
                "control.valid_output_rate": self.valid_output_rate,
                "recovery.duration_ms": self.recovery_duration_ms,
                "telemetry.required_dropped": self.required_dropped,
            }
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly view; decimals stay canonical strings."""
        return {
            "run_id": self.run_id,
            "mode": self.mode.value,
            "window": {
                "start_us": self.window.start_us,
                "duration_ms": self.window.duration_ms,
                "warmup_ms": self.window.warmup_ms,
                "period_us": self.window.period_us,
                "deadline_us": self.window.deadline_us,
                "first_index": self.window.first_index,
                "expected_cycles": self.window.expected_cycles,
            },
            "cycles": {
                "expected": self.expected_cycles,
                "completed": self.completed_cycles,
                "skipped": self.skipped_cycles,
                "missing": self.missing_cycles,
                "total_expected": self.total_expected_cycles,
                "total_completed": self.total_completed_cycles,
                "total_skipped": self.total_skipped_cycles,
            },
            "metrics": {
                "control.deadline_miss_rate": decimal_text(self.deadline_miss_rate),
                "control.valid_output_rate": decimal_text(self.valid_output_rate),
                "control.fallback_rate": decimal_text(self.fallback_rate),
                "recovery.duration_ms": decimal_text(self.recovery_duration_ms),
                "telemetry.required_dropped": self.required_dropped,
            },
            "latency": self.latency.to_dict(),
            "detection_time_us": self.detection_time_us,
            "fallback_time_us": self.fallback_time_us,
            "max_execution_elapsed_us": self.max_execution_elapsed_us,
            "start_jitter_us": {
                "min": self.start_jitter_min_us,
                "max": self.start_jitter_max_us,
                "abs_p50": self.start_jitter_abs_us[0],
                "abs_p95": self.start_jitter_abs_us[1],
                "abs_p99": self.start_jitter_abs_us[2],
            },
            "fault_confirmed": self.fault_confirmed,
            "unrecovered": self.unrecovered,
            "cleanup_ok": self.cleanup_ok,
            "load.measured_percent": decimal_text(self.load_measured_percent),
            "invalid_reasons": list(self.invalid_reasons),
            "failure_reasons": list(self.failure_reasons),
        }


def decimal_text(value: Decimal | int | None) -> str | None:
    """Return the canonical, non-exponential decimal notation of *value*."""
    if value is None:
        return None
    number = value if isinstance(value, Decimal) else Decimal(value)
    if not number.is_finite():
        raise MetricsError("non-finite decimal value")
    if number == number.to_integral_value():
        return str(int(number))
    return format(number.normalize(), "f")


def nearest_rank(values: Sequence[int], percentile: int) -> int | None:
    """Return the nearest-rank percentile of ascending *values*.

    ``rank = ceil(percentile / 100 * n)`` expressed in integer arithmetic so
    no floating point enters the metric.
    """
    if not 0 < percentile <= 100:
        raise MetricsError(f"percentile must be in 1..100, got {percentile}")
    if not values:
        return None
    count = len(values)
    rank = (percentile * count + 99) // 100
    return values[max(rank, 1) - 1]


def _rate(numerator: int, denominator: int) -> Decimal | None:
    if denominator <= 0:
        return None
    return Decimal(numerator) / Decimal(denominator)


def assertion_class(experiment: c.Experiment) -> c.AssertionClass:
    """Return the FIX-009-style class for every assertion of *experiment*.

    * protected runs: ``required`` (they gate acceptance);
    * existing unprotected comparisons: ``advisory`` (reported, never fails);
    * P1 cpu-load / sensor-fault unprotected comparisons:
      ``expected_negative`` (a negative control whose measured breaches are
      expected observations, never product acceptance).
    """
    if not isinstance(experiment, c.Experiment):
        raise MetricsError("experiment must be a validated contracts.Experiment")
    if experiment.run.mode is c.Mode.PROTECTED:
        return c.AssertionClass.REQUIRED
    if isinstance(experiment.fault, (c.CpuLoadFault, c.SensorFault)):
        return c.AssertionClass.EXPECTED_NEGATIVE
    return c.AssertionClass.ADVISORY


def _stable_recovery_us(
    cycles: Sequence[c.ControlCycleEvent], clear_us: int, stable_cycles: int
) -> int | None:
    """Return the finish time of the Nth consecutive healthy cycle late enough.

    A healthy cycle is a completed NORMAL output with a real sample age and a
    finish at or before its deadline.  The value returned is the elapsed time
    from *clear_us* to that cycle's finish, never negative.
    """
    streak = 0
    for event in cycles:
        data = event.data
        healthy = (
            data.finish_us >= clear_us
            and data.output_mode is c.OutputMode.NORMAL
            and data.output_valid
            and data.finish_us <= data.deadline_us
            and data.sample_age_us is not None
        )
        if not healthy:
            streak = 0
            continue
        streak += 1
        if streak >= stable_cycles:
            return data.finish_us - clear_us
    return None


def _coerce_events(events: Iterable[c.Event]) -> list[c.Event]:
    if isinstance(events, (bytes, bytearray, str)):
        raise TypeError(
            "compute_metrics accepts validated contract event models; parse raw "
            "NDJSON through contracts.parse_event or isolate/store.RunStore first"
        )
    result = list(events)
    if not result:
        raise MetricsError("at least one validated event is required")
    for event in result:
        if not isinstance(event, c.EventEnvelope):
            raise MetricsError(
                "compute_metrics accepts validated contract event models; "
                f"got {type(event).__name__}"
            )
    return result


def _append_unique(reasons: list[str], message: str) -> None:
    if message not in reasons:
        reasons.append(message)


def compute_metrics(
    events: Iterable[c.Event], experiment: c.Experiment
) -> Metrics:
    """Compute v1 metrics from validated events for *experiment*.

    Args:
        events: Contract event models (as returned by ``contracts.parse_event``
            or ``store.RunStore.load_events``).  Raw bytes are rejected so the
            frozen parsing rules are never duplicated.
        experiment: The exact experiment that produced the run.  For an
            unprotected comparison pass the frozen
            :func:`contracts.unprotected_comparison` transform.

    Returns:
        A :class:`Metrics` snapshot.  ``None`` always means "not computable",
        never zero; the reasons explain why an INVALID verdict is required.
    """
    if not isinstance(experiment, c.Experiment):
        raise MetricsError("experiment must be a validated contracts.Experiment")
    evs = _coerce_events(events)
    run = experiment.run
    period = run.period_us
    duration_us = run.duration_ms * 1000

    by_kind: dict[str, list[c.Event]] = defaultdict(list)
    for event in evs:
        by_kind[event.kind].append(event)

    invalid: list[str] = []
    failures: list[str] = []

    run_ids = {event.run_id for event in evs}
    boot_ids = {event.target_boot_id for event in evs}
    if len(run_ids) != 1:
        invalid.append(f"MIXED_RUN_ID: {len(run_ids)} run_id values observed")
    if len(boot_ids) != 1:
        invalid.append(f"MIXED_BOOT_ID: {len(boot_ids)} target_boot_id values observed")

    sequences: dict[tuple[c.SourceId, int], list[int]] = defaultdict(list)
    for event in evs:
        sequences[(event.source_id, event.generation)].append(event.seq)
    for (source, generation), seqs in sequences.items():
        if sorted(seqs) != list(range(1, len(seqs) + 1)):
            invalid.append(
                f"SEQ_GAP: {source.value}/{generation} sequences are not 1..N"
            )

    starts = by_kind["RUN_START"]
    ends = by_kind["RUN_END"]
    start_event = starts[0] if len(starts) == 1 else None
    end_event = ends[0] if len(ends) == 1 else None
    if len(starts) != 1:
        invalid.append(f"RUN_START_COUNT: {len(starts)} RUN_START events")
    if len(ends) != 1:
        invalid.append(f"RUN_END_COUNT: {len(ends)} RUN_END events")

    full_cycles = duration_us // period
    start_us = start_event.data.start_us if start_event is not None else 0
    if start_event is not None:
        data = start_event.data
        if data.mode != run.mode:
            invalid.append(
                f"MODE_MISMATCH: RUN_START mode {data.mode.value} != {run.mode.value}"
            )
        if data.duration_us != duration_us:
            invalid.append(
                f"DURATION_MISMATCH: RUN_START duration_us {data.duration_us} != {duration_us}"
            )
        if data.config_hash != c.config_hash(experiment):
            invalid.append("CONFIG_HASH_MISMATCH: RUN_START.config_hash is not canonical")
        if any(event.mono_us < start_us for event in evs):
            invalid.append("EVENT_BEFORE_START: an event precedes RUN_START.start_us")

    if end_event is not None:
        end_data = end_event.data
        if end_data.expected_cycles != full_cycles:
            invalid.append(
                "CYCLE_ACCOUNTING: RUN_END.expected_cycles "
                f"{end_data.expected_cycles} != {full_cycles}"
            )
        if end_data.status is not c.RunState.COMPLETED:
            invalid.append(f"RUN_NOT_COMPLETED: RUN_END.status is {end_data.status.value}")
        if end_data.end_us < start_us + duration_us:
            invalid.append("RUN_END_TIME: RUN_END.end_us precedes the window end")
        if end_data.end_us > start_us + MIN_WATCHDOG_US:
            invalid.append("RUN_END_TIME: RUN_END.end_us exceeds the 60 s watchdog")
        summary_sources = {entry.source_id for entry in end_data.source_summaries}
        for required in (c.SourceId.CONTROL, c.SourceId.SUPERVISOR):
            if required not in summary_sources:
                invalid.append(
                    f"MISSING_REQUIRED_SUMMARY: RUN_END has no summary for {required.value}"
                )

    warmup_us = run.warmup_ms * 1000
    first_index = (warmup_us + period - 1) // period
    expected_cycles = max(0, full_cycles - first_index)
    window = AnalysisWindow(
        start_us=start_us,
        duration_ms=run.duration_ms,
        warmup_ms=run.warmup_ms,
        period_us=period,
        deadline_us=run.deadline_us,
        first_index=first_index,
        expected_cycles=expected_cycles,
    )

    # -- completed cycles, deduplicated by cycle_index -------------------
    cycle_by_index: dict[int, c.ControlCycleEvent] = {}
    for event in by_kind["CONTROL_CYCLE"]:
        if event.source_id is not c.SourceId.CONTROL:
            invalid.append("CYCLE_SOURCE: CONTROL_CYCLE must come from control")
        data = event.data
        index = data.cycle_index
        if index >= full_cycles:
            invalid.append(f"CYCLE_OUT_OF_RANGE: cycle_index {index} >= {full_cycles}")
            continue
        existing = cycle_by_index.get(index)
        if existing is not None:
            if existing.data == data:
                continue  # exact duplicate event: cycle counts once
            invalid.append(f"DUPLICATE_CYCLE: cycle_index {index} repeated with different data")
            continue
        cycle_by_index[index] = event
        if event.mono_us != data.finish_us:
            invalid.append(
                f"CYCLE_TIMESTAMP: cycle {index} mono_us != finish_us"
            )
        release = data.release_us
        planned = start_us + index * period
        if abs(release - planned) > period:
            invalid.append(f"CYCLE_RELEASE: cycle {index} release_us is off schedule")
        if data.deadline_us != release + run.deadline_us:
            invalid.append(f"CYCLE_DEADLINE: cycle {index} deadline is not release + {run.deadline_us}")
        if not (data.release_us <= data.start_us <= data.finish_us):
            invalid.append(f"CYCLE_ORDER: cycle {index} start/finish order is invalid")
        if data.finish_us < data.release_us:
            invalid.append(f"NEGATIVE_TIME: cycle {index} finishes before release")

    # -- explicit skips ---------------------------------------------------
    skip_indices: set[int] = set()
    for event in by_kind["CYCLE_SKIPPED"]:
        # Only Control owns the measured cycle schedule.  A Sensor or Fusion
        # may explicitly skip its own release; that is not a Control cycle
        # skip and must not be mixed into the window accounting.
        if event.source_id is not c.SourceId.CONTROL:
            continue
        first = event.data.first_cycle_index
        count = event.data.count
        if first + count > full_cycles:
            invalid.append(
                f"CYCLE_OUT_OF_RANGE: skip range {first}+{count} exceeds {full_cycles}"
            )
            continue
        for index in range(first, first + count):
            if index in cycle_by_index:
                invalid.append(
                    f"DUPLICATE_CYCLE: cycle_index {index} both complete and skipped"
                )
            if index in skip_indices:
                invalid.append(f"DUPLICATE_CYCLE: cycle_index {index} skipped twice")
            skip_indices.add(index)

    missing_all = [
        index
        for index in range(full_cycles)
        if index not in cycle_by_index and index not in skip_indices
    ]
    if missing_all:
        preview = ", ".join(str(index) for index in missing_all[:8])
        invalid.append(
            f"INCOMPLETE_CYCLES: {len(missing_all)} cycle(s) neither completed nor skipped: {preview}"
        )

    window_completed = [
        cycle_by_index[index]
        for index in sorted(cycle_by_index)
        if first_index <= index < full_cycles
    ]
    window_skipped = {index for index in skip_indices if first_index <= index < full_cycles}
    window_missing = [
        index for index in missing_all if first_index <= index < full_cycles
    ]

    deadline_misses = sum(
        1
        for event in window_completed
        if event.data.finish_us > event.data.deadline_us
    )
    missed = deadline_misses + len(window_skipped) + len(window_missing)
    valid_outputs = sum(
        1
        for event in window_completed
        if event.data.output_valid
        and event.data.output_mode in (c.OutputMode.NORMAL, c.OutputMode.DEGRADED)
    )
    degraded_outputs = sum(
        1
        for event in window_completed
        if event.data.output_valid and event.data.output_mode is c.OutputMode.DEGRADED
    )

    deadline_miss_rate = _rate(missed, expected_cycles)
    valid_output_rate = _rate(valid_outputs, expected_cycles)
    fallback_rate = _rate(degraded_outputs, expected_cycles)

    responses = sorted(
        event.data.finish_us - event.data.release_us for event in window_completed
    )
    latency = LatencySummary(
        p50_us=nearest_rank(responses, 50),
        p95_us=nearest_rank(responses, 95),
        p99_us=nearest_rank(responses, 99),
        max_us=responses[-1] if responses else None,
        sample_count=len(responses),
        skipped_count=len(window_skipped),
    )
    max_elapsed = (
        max(event.data.finish_us - event.data.start_us for event in window_completed)
        if window_completed
        else None
    )

    jitters = sorted(
        event.data.start_us - event.data.release_us for event in window_completed
    )
    abs_jitters = sorted(abs(value) for value in jitters)
    jitter_abs = (
        nearest_rank(abs_jitters, 50),
        nearest_rank(abs_jitters, 95),
        nearest_rank(abs_jitters, 99),
    )

    # -- fault, detection, fallback, recovery -----------------------------
    fault = experiment.fault
    applied_events = by_kind["FAULT_APPLIED"]
    fault_us: int | None = None
    fault_confirmed = False
    if fault is None:
        if applied_events:
            invalid.append("UNEXPECTED_FAULT: FAULT_APPLIED without an experiment fault")
    elif len(applied_events) != 1:
        invalid.append(f"FAULT_NOT_CONFIRMED: {len(applied_events)} FAULT_APPLIED events")
    else:
        data = applied_events[0].data
        if (
            data.fault_id != fault.id
            or data.type.value != fault.type
            or data.target != fault.target
        ):
            invalid.append("FAULT_MISMATCH: FAULT_APPLIED identity differs from the experiment")
        else:
            fault_confirmed = True
            fault_us = data.actual_time_us
            if not (
                window.start_in_window_us
                <= fault_us
                < window.end_us
            ):
                invalid.append("FAULT_TIMING: FAULT_APPLIED is outside the analysis window")

    detection_time_us: int | None = None
    fallback_time_us: int | None = None
    recovery_duration_ms: Decimal | None = None
    unrecovered = False
    if fault_us is not None:
        detections = [
            event.mono_us
            for kind in ("PROCESS_EXITED", "HEALTH_CHANGED")
            for event in by_kind[kind]
            if event.data.service is c.Service.FUSION and event.mono_us >= fault_us
        ]
        if detections:
            detection_time_us = min(detections) - fault_us

        fallback_entries = [
            event.mono_us
            for event in by_kind["FALLBACK_ENTER"]
            if event.data.service is c.Service.CONTROL and event.mono_us >= fault_us
        ]
        if fallback_entries:
            fallback_time_us = min(fallback_entries) - fault_us

        stable = [
            event
            for event in by_kind["RECOVERY_STABLE"]
            if event.data.service is c.Service.FUSION
            and event.mono_us >= fault_us
            and event.data.fault_id in (None, fault.id)
        ]
        if stable:
            stable_us = min(event.mono_us for event in stable)
            recovery_duration_ms = Decimal(stable_us - fault_us) / Decimal(1000)
        elif (
            isinstance(fault, c.CrashFault)
            and run.mode is c.Mode.PROTECTED
        ):
            unrecovered = True
        elif isinstance(fault, (c.CpuLoadFault, c.SensorFault)):
            clears = by_kind["FAULT_CLEARED"]
            if len(clears) != 1:
                invalid.append(
                    f"FAULT_NOT_CLEARED: {len(clears)} FAULT_CLEARED events"
                )
            else:
                clear_event = clears[0]
                clear_data = clear_event.data
                if (
                    clear_data.fault_id != fault.id
                    or clear_data.type.value != fault.type
                    or clear_data.target != fault.target
                ):
                    invalid.append(
                        "FAULT_CLEAR_MISMATCH: FAULT_CLEARED identity differs "
                        "from the experiment"
                    )
                elif clear_event.mono_us < fault_us:
                    invalid.append(
                        "FAULT_CLEAR_TIME: FAULT_CLEARED precedes FAULT_APPLIED"
                    )
                else:
                    clear_us = clear_event.mono_us
                    tolerance_us = max(
                        250_000, fault.duration_ms * 1000 // 10
                    )
                    if abs((clear_us - fault_us) - fault.duration_ms * 1000) > (
                        tolerance_us
                    ):
                        invalid.append(
                            "FAULT_CLEAR_TIMING: bounded fault duration differs "
                            "from the experiment"
                        )
                    if detection_time_us is None:
                        detection_time_us = fallback_time_us
                    recovery_us = _stable_recovery_us(
                        window_completed,
                        clear_us,
                        experiment.recovery.stable_cycles,
                    )
                    if recovery_us is None:
                        unrecovered = True
                    else:
                        recovery_duration_ms = Decimal(recovery_us) / Decimal(1000)

    # -- P1-01 measured CPU duty -----------------------------------------
    cpu_load_events = by_kind["CPU_LOAD"]
    load_measured_percent: Decimal | None = None
    if cpu_load_events:
        last_load = max(cpu_load_events, key=lambda event: (event.mono_us, event.seq))
        load_measured_percent = last_load.data.measured_percent

    # -- required telemetry ----------------------------------------------
    required = set(REQUIRED_SOURCES)
    notified: dict[c.SourceId, int] = defaultdict(int)
    for event in by_kind["TELEMETRY_DROPPED"]:
        if event.data.source in required:
            notified[event.data.source] += event.data.count
    summarised: dict[c.SourceId, int] = defaultdict(int)
    for event in by_kind["SOURCE_SUMMARY"]:
        if event.source_id in required:
            summarised[event.source_id] = max(
                summarised[event.source_id], event.data.dropped
            )
    if end_event is not None:
        for entry in end_event.data.source_summaries:
            if entry.source_id in required:
                summarised[entry.source_id] = max(
                    summarised[entry.source_id], entry.dropped
                )
    required_dropped: int | None
    if end_event is None:
        required_dropped = None
    else:
        required_dropped = sum(
            max(notified.get(source, 0), summarised.get(source, 0))
            for source in required
        )
        if required_dropped:
            invalid.append(
                f"TELEMETRY_DROPPED_REQUIRED: {required_dropped} required record(s) dropped"
            )

    cleanup_ok = end_event.data.cleanup_ok if end_event is not None else None
    if cleanup_ok is False:
        failures.append("CLEANUP_INCOMPLETE: RUN_END.cleanup_ok is false")

    run_id = next(iter(run_ids)) if len(run_ids) == 1 else None
    return Metrics(
        run_id=run_id,
        mode=run.mode,
        window=window,
        expected_cycles=expected_cycles,
        completed_cycles=len(window_completed),
        skipped_cycles=len(window_skipped),
        missing_cycles=len(window_missing),
        total_expected_cycles=full_cycles,
        total_completed_cycles=len(cycle_by_index),
        total_skipped_cycles=len(skip_indices),
        deadline_miss_rate=deadline_miss_rate,
        valid_output_rate=valid_output_rate,
        fallback_rate=fallback_rate,
        recovery_duration_ms=recovery_duration_ms,
        required_dropped=required_dropped,
        latency=latency,
        detection_time_us=detection_time_us,
        fallback_time_us=fallback_time_us,
        max_execution_elapsed_us=max_elapsed,
        start_jitter_min_us=jitters[0] if jitters else None,
        start_jitter_max_us=jitters[-1] if jitters else None,
        start_jitter_abs_us=jitter_abs,
        fault_confirmed=fault_confirmed,
        unrecovered=unrecovered,
        cleanup_ok=cleanup_ok,
        load_measured_percent=load_measured_percent,
        invalid_reasons=tuple(invalid),
        failure_reasons=tuple(failures),
    )


_OPERATORS = {
    c.Op.EQ: lambda left, right: left == right,
    c.Op.LE: lambda left, right: left <= right,
    c.Op.GE: lambda left, right: left >= right,
    c.Op.LT: lambda left, right: left < right,
    c.Op.GT: lambda left, right: left > right,
}


def evaluate_assertions(
    metrics: Metrics, experiment: c.Experiment
) -> tuple[AssertionOutcome, ...]:
    """Evaluate every frozen experiment assertion at full precision.

    A missing ``recovery.duration_ms`` on a confirmed-but-unrecovered crash is
    a ``FAIL`` (never ``0``); other missing samples are ``INVALID``.
    """
    outcomes: list[AssertionOutcome] = []
    classification = assertion_class(experiment)
    for assertion in experiment.assertions:
        actual = metrics.value_for(assertion.metric)
        reason: str | None = None
        if actual is None:
            if (
                assertion.metric is c.Metric.RECOVERY_DURATION_MS
                and metrics.unrecovered
            ):
                status = c.AssertionStatus.FAIL
                reason = (
                    "recovery.duration_ms is null: fault confirmed but no RECOVERY_STABLE"
                )
            else:
                status = c.AssertionStatus.INVALID
                reason = f"{assertion.metric.value} has no computable sample"
        else:
            passed = _OPERATORS[assertion.op](actual, assertion.value)
            status = c.AssertionStatus.PASS if passed else c.AssertionStatus.FAIL
            if not passed:
                reason = (
                    f"{assertion.metric.value} {assertion.op.value} "
                    f"{decimal_text(assertion.value)} was {decimal_text(actual)}"
                )
        outcomes.append(
            AssertionOutcome(
                metric=assertion.metric,
                op=assertion.op,
                expected=assertion.value,
                actual=actual,
                status=status,
                reason=reason,
                classification=classification,
            )
        )
    return tuple(outcomes)
