"""Frozen v1 report assembly, comparison and multi-run aggregation.

Reports are built from recomputed metrics only; run state and verdict are
independent (a successfully executed run may legitimately report
``state=COMPLETED`` with ``verdict=FAIL``).  Evidence entries are relative
paths plus SHA-256 digests so a report never depends on host layout.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from decimal import Decimal
from html import escape as html_escape
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from . import contracts as c
from .metrics import compute_metrics, decimal_text, evaluate_assertions

__all__ = [
    "Aggregate",
    "Comparison",
    "MetricAggregate",
    "MetricComparison",
    "ReportError",
    "aggregate_reports",
    "build_report",
    "compare_reports",
    "hash_evidence",
    "report_document",
    "report_html",
    "report_json",
    "validate_report_schema",
]

_MAX_REASONS = 64
_MAX_REASON_CHARS = 256


class ReportError(ValueError):
    """Raised when a report cannot be assembled from the supplied inputs."""


def _clean_reason(text: str) -> str:
    cleaned = "".join(
        character if 0x20 <= ord(character) != 0x7F else " " for character in text
    ).strip()
    if not cleaned:
        cleaned = "unspecified"
    return cleaned[:_MAX_REASON_CHARS]


def _dedupe_reasons(reasons: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for reason in reasons:
        cleaned = _clean_reason(reason)
        if cleaned not in seen:
            seen.append(cleaned)
        if len(seen) >= _MAX_REASONS:
            break
    return seen


def _coerce_state(state: c.RunState | str) -> c.RunState:
    try:
        return c.RunState(state)
    except ValueError as exc:
        raise ReportError(f"unknown run state {state!r}") from exc


def _coerce_evidence(
    items: Iterable[c.EvidenceFile | tuple[str, str] | Mapping[str, str]],
) -> list[c.EvidenceFile]:
    evidence: list[c.EvidenceFile] = []
    paths: set[str] = set()
    for item in items:
        if isinstance(item, c.EvidenceFile):
            entry = item
        elif isinstance(item, tuple) and len(item) == 2:
            entry = c.EvidenceFile(path=item[0], sha256=item[1])
        elif isinstance(item, Mapping):
            entry = c.EvidenceFile(**item)
        else:
            raise ReportError(
                "evidence entries must be EvidenceFile models, (path, sha256) "
                f"tuples or mappings; got {type(item).__name__}"
            )
        if entry.path not in paths:
            paths.add(entry.path)
            evidence.append(entry)
    if len(evidence) > 64:
        raise ReportError(f"{len(evidence)} evidence files exceed the v1 limit of 64")
    return evidence


def hash_evidence(
    root: str | Path, paths: Iterable[str | Path]
) -> list[c.EvidenceFile]:
    """Hash files under *root* into relative :class:`contracts.EvidenceFile` entries.

    Paths must stay inside *root*; the stored path is POSIX-style and relative.
    """
    base = Path(root).resolve()
    entries: list[c.EvidenceFile] = []
    for supplied in paths:
        candidate = Path(supplied)
        if candidate.is_absolute():
            full = candidate.resolve()
        else:
            full = (base / candidate).resolve()
        if full != base and base not in full.parents:
            raise ReportError(f"evidence path escapes the run directory: {supplied}")
        if not full.is_file():
            raise ReportError(f"evidence file does not exist: {supplied}")
        relative = full.relative_to(base).as_posix()
        digest = hashlib.sha256()
        with full.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        entries.append(c.EvidenceFile(path=relative, sha256=digest.hexdigest()))
    return entries


def build_report(
    events: Iterable[c.Event],
    experiment: c.Experiment,
    *,
    state: c.RunState | str = c.RunState.COMPLETED,
    evidence: Iterable[
        c.EvidenceFile | tuple[str, str] | Mapping[str, str]
    ] = (),
) -> c.Report:
    """Build a schema-validated :class:`contracts.Report` for one run.

    Verdict is derived from the recomputed metrics and evaluated assertions,
    never from ``state``.  Missing samples make assertions ``INVALID``; a
    confirmed-but-unrecovered crash makes the recovery assertion ``FAIL``.
    """
    event_list = list(events)
    if not event_list:
        raise ReportError("cannot build a report from an empty event stream")
    metrics = compute_metrics(event_list, experiment)
    outcomes = evaluate_assertions(metrics, experiment)
    run_state = _coerce_state(state)

    run_ids = {event.run_id for event in event_list}
    boot_ids = {event.target_boot_id for event in event_list}
    if len(run_ids) != 1:
        raise ReportError(f"cannot pick run_id from {len(run_ids)} distinct values")
    if len(boot_ids) != 1:
        raise ReportError(f"cannot pick boot_id from {len(boot_ids)} distinct values")
    starts = [event for event in event_list if event.kind == "RUN_START"]
    if len(starts) != 1:
        raise ReportError(f"a report requires exactly one RUN_START, got {len(starts)}")

    invalid_reasons: list[str] = list(metrics.invalid_reasons)
    failure_reasons: list[str] = list(metrics.failure_reasons)
    # Unprotected runs are the frozen comparison: their protected-only targets
    # are expected to be breached, so a failed assertion is recorded but stays
    # advisory, matching resiliencelab.evidence.verdict semantics.  A genuinely
    # incomputable metric remains INVALID in both modes.
    advisory = experiment.run.mode is c.Mode.UNPROTECTED
    for outcome in outcomes:
        if outcome.status is c.AssertionStatus.INVALID and outcome.reason:
            invalid_reasons.append(outcome.reason)
        elif (
            outcome.status is c.AssertionStatus.FAIL
            and outcome.reason
            and not advisory
        ):
            failure_reasons.append(outcome.reason)

    if invalid_reasons:
        verdict = c.Verdict.INVALID
        reasons = invalid_reasons + failure_reasons
    elif failure_reasons:
        verdict = c.Verdict.FAIL
        reasons = failure_reasons
    else:
        verdict = c.Verdict.PASS
        reasons = []
    if verdict is not c.Verdict.PASS and not reasons:
        reasons = [f"verdict {verdict.value} without a recorded reason"]

    window = c.ReportWindow(
        start_us=metrics.window.start_us,
        duration_ms=experiment.run.duration_ms,
        warmup_ms=experiment.run.warmup_ms,
        expected_cycles=metrics.expected_cycles,
    )
    samples = c.ReportSamples(
        completed_cycles=metrics.completed_cycles,
        skipped_cycles=metrics.skipped_cycles,
        latency_samples=metrics.latency.sample_count,
    )
    assertions = [
        c.ReportAssertion(
            metric=outcome.metric,
            op=outcome.op,
            expected=outcome.expected,
            actual=outcome.actual,
            status=outcome.status,
        )
        for outcome in outcomes
    ]
    report = c.Report(
        schema_version=1,
        run_id=next(iter(run_ids)),
        config=experiment,
        config_hash=c.config_hash(experiment),
        mode=experiment.run.mode,
        state=run_state,
        verdict=verdict,
        environment_id=starts[0].data.environment_id,
        boot_id=next(iter(boot_ids)),
        window=window,
        metrics=metrics.report_metrics(),
        samples=samples,
        assertions=assertions,
        evidence=_coerce_evidence(evidence),
        verdict_reasons=_dedupe_reasons(reasons),
    )
    validate_report_schema(report)
    return report


def report_document(report: c.Report) -> dict[str, Any]:
    """Return the report as a Python-mode document with contract aliases."""
    return report.model_dump(mode="python", by_alias=True)


def validate_report_schema(report: c.Report) -> None:
    """Validate *report* against the frozen Draft 2020-12 JSON schema."""
    try:
        import jsonschema
    except ImportError as exc:  # pragma: no cover - test extra is installed
        raise ReportError(
            "jsonschema is required to validate reports; install the test extra"
        ) from exc
    schema = c.schema_for("report")
    try:
        jsonschema.Draft202012Validator(schema).validate(report_document(report))
    except jsonschema.ValidationError as exc:
        raise ReportError(f"report violates the frozen v1 schema: {exc.message}") from exc


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"cannot serialise {type(value).__name__}")


def report_json(report: c.Report) -> str:
    """Return compact JSON for display/files.

    Decimals are rendered as JSON numbers here (display rounding is allowed by
    plan §5.1); the model and assertion comparison keep full precision.
    """
    return json.dumps(
        report_document(report),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=_json_default,
    )


def report_html(
    report: c.Report,
    *,
    data_mode: str = "live",
    build_id: str | None = None,
    source_revision: str | None = None,
) -> str:
    """Render a self-contained HTML report.

    The HTML repeats only values that are already in the validated report;
    no verdict is recomputed in the browser.  ``data_mode`` is printed as a
    visible label so a replay is never mistaken for a live run.
    """

    def esc(value: Any) -> str:
        return html_escape("" if value is None else str(value))

    metric_rows = "".join(
        f"<tr><th>{esc(alias)}</th><td>{esc(decimal_text(value))}</td></tr>"
        for alias, value in (
            ("control.deadline_miss_rate", report.metrics.deadline_miss_rate),
            ("control.valid_output_rate", report.metrics.valid_output_rate),
            ("recovery.duration_ms", report.metrics.recovery_duration_ms),
            (
                "telemetry.required_dropped",
                None
                if report.metrics.required_dropped is None
                else Decimal(report.metrics.required_dropped),
            ),
        )
    )
    assertion_rows = "".join(
        "<tr>"
        f"<td>{esc(item.metric.value)}</td>"
        f"<td>{esc(item.op.value)}</td>"
        f"<td>{esc(decimal_text(item.expected))}</td>"
        f"<td>{esc(decimal_text(item.actual))}</td>"
        f"<td class=\"status\">{esc(item.status.value)}</td>"
        "</tr>"
        for item in report.assertions
    )
    evidence_rows = "".join(
        "<tr>"
        f"<td><code>{esc(item.path)}</code></td>"
        f"<td><code>{esc(item.sha256)}</code></td>"
        "</tr>"
        for item in report.evidence
    )
    reason_items = "".join(
        f"<li>{esc(reason)}</li>" for reason in report.verdict_reasons
    )
    build_text = " | ".join(
        part
        for part in (
            f"build {build_id}" if build_id else "",
            f"source {source_revision}" if source_revision else "",
        )
        if part
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ResilienceLab report {esc(report.run_id)}</title>
<style>
body {{ font-family: system-ui, -apple-system, Segoe UI, sans-serif; margin: 2rem; color: #1b1f24; }}
h1 {{ font-size: 1.4rem; margin: 0 0 .3rem; }}
table {{ border-collapse: collapse; margin: .8rem 0 1.2rem; width: 100%; }}
th, td {{ border: 1px solid #d8dde3; padding: .35rem .5rem; text-align: left; vertical-align: top; }}
th {{ background: #f5f7f9; }}
.meta td:first-child {{ width: 14rem; color: #4b5563; }}
.verdict {{ font-weight: 700; letter-spacing: .02em; }}
.badge {{ display: inline-block; padding: .1rem .5rem; border: 1px solid #b8c0c8; border-radius: .4rem; font-size: .8rem; text-transform: uppercase; }}
code {{ font-size: .82rem; }}
</style>
</head>
<body>
<h1>ResilienceLab run report</h1>
<p><span class="badge">{esc(data_mode)}</span> <span class="verdict">{esc(report.verdict.value)}</span>
 &middot; state {esc(report.state.value)} &middot; mode {esc(report.mode.value)}</p>
<table class="meta">
<tr><th>run_id</th><td><code>{esc(report.run_id)}</code></td></tr>
<tr><th>config_hash</th><td><code>{esc(report.config_hash)}</code></td></tr>
<tr><th>scenario</th><td>{esc(report.config.name)}</td></tr>
<tr><th>environment_id</th><td>{esc(report.environment_id)}</td></tr>
<tr><th>target_boot_id</th><td><code>{esc(report.boot_id)}</code></td></tr>
<tr><th>window</th><td>start_us {esc(report.window.start_us)}, duration {esc(report.window.duration_ms)} ms, warmup {esc(report.window.warmup_ms)} ms, expected {esc(report.window.expected_cycles)} cycles</td></tr>
<tr><th>samples</th><td>completed {esc(report.samples.completed_cycles)}, skipped {esc(report.samples.skipped_cycles)}, latency {esc(report.samples.latency_samples)}</td></tr>
<tr><th>build</th><td>{esc(build_text or "not recorded")}</td></tr>
</table>
<h2>Metrics</h2>
<table><thead><tr><th>metric</th><th>value</th></tr></thead><tbody>{metric_rows}</tbody></table>
<h2>Assertions</h2>
<table><thead><tr><th>metric</th><th>op</th><th>expected</th><th>actual</th><th>status</th></tr></thead><tbody>{assertion_rows}</tbody></table>
<h2>Verdict reasons</h2>
<ul>{reason_items or "<li>none</li>"}</ul>
<h2>Evidence</h2>
<table><thead><tr><th>path</th><th>sha256</th></tr></thead><tbody>{evidence_rows}</tbody></table>
<p><small>Generated by ResilienceLab from validated v1 events; no browser-side verdict.</small></p>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Comparison


_METRIC_FIELDS = {
    c.Metric.DEADLINE_MISS_RATE: ("control.deadline_miss_rate", "lower"),
    c.Metric.VALID_OUTPUT_RATE: ("control.valid_output_rate", "higher"),
    c.Metric.RECOVERY_DURATION_MS: ("recovery.duration_ms", "lower"),
    c.Metric.TELEMETRY_REQUIRED_DROPPED: ("telemetry.required_dropped", "lower"),
}


def _metric_value(report: c.Report, metric: c.Metric) -> Decimal | None:
    if metric is c.Metric.DEADLINE_MISS_RATE:
        return report.metrics.deadline_miss_rate
    if metric is c.Metric.VALID_OUTPUT_RATE:
        return report.metrics.valid_output_rate
    if metric is c.Metric.RECOVERY_DURATION_MS:
        return report.metrics.recovery_duration_ms
    if metric is c.Metric.TELEMETRY_REQUIRED_DROPPED:
        value = report.metrics.required_dropped
        return None if value is None else Decimal(value)
    raise ReportError(f"unknown metric {metric.value!r}")


@dataclass(frozen=True)
class MetricComparison:
    metric: c.Metric
    protected: Decimal | None
    unprotected: Decimal | None
    delta: Decimal | None
    direction: str
    better: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric.value,
            "protected": decimal_text(self.protected),
            "unprotected": decimal_text(self.unprotected),
            "delta": decimal_text(self.delta),
            "direction": self.direction,
            "better": self.better,
        }


@dataclass(frozen=True)
class Comparison:
    """Protected vs unprotected comparison of two finished runs."""

    comparison_id: str
    comparison_hash: str
    config_hash: str
    protected_run_id: str
    unprotected_run_id: str
    protected_verdict: c.Verdict
    unprotected_verdict: c.Verdict
    metrics: Mapping[str, MetricComparison]

    def to_dict(self) -> dict[str, Any]:
        return {
            "comparison_id": self.comparison_id,
            "comparison_hash": self.comparison_hash,
            "config_hash": self.config_hash,
            "members": {
                "protected": self.protected_run_id,
                "unprotected": self.unprotected_run_id,
            },
            "verdicts": {
                "protected": self.protected_verdict.value,
                "unprotected": self.unprotected_verdict.value,
            },
            "metrics": {
                name: entry.to_dict() for name, entry in self.metrics.items()
            },
        }


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _better(direction: str, protected: Decimal | None, unprotected: Decimal | None) -> str:
    if protected is None and unprotected is None:
        return "incomparable"
    if protected is None:
        return "unprotected"
    if unprotected is None:
        return "protected"
    if protected == unprotected:
        return "equal"
    if direction == "lower":
        return "protected" if protected < unprotected else "unprotected"
    return "protected" if protected > unprotected else "unprotected"


def compare_reports(protected: c.Report, unprotected: c.Report) -> Comparison:
    """Compare a protected run with its frozen unprotected counterpart.

    Raises:
        ReportError: modes are wrong or the unprotected config is not the
            deterministic ``contracts.unprotected_comparison`` transform.
    """
    if protected.mode is not c.Mode.PROTECTED:
        raise ReportError("the first report must be the protected run")
    if unprotected.mode is not c.Mode.UNPROTECTED:
        raise ReportError("the second report must be the unprotected run")
    expected = c.unprotected_comparison(protected.config)
    if expected != unprotected.config:
        raise ReportError(
            "unprotected report config is not the frozen comparison transform"
        )

    members = {
        "config_hash": protected.config_hash,
        "protected": protected.run_id,
        "unprotected": unprotected.run_id,
    }
    comparison_hash = hashlib.sha256(_canonical_json(members)).hexdigest()
    comparison_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"resiliencelab:comparison:{protected.run_id}:{unprotected.run_id}",
        )
    )

    metrics: dict[str, MetricComparison] = {}
    for metric, (_, direction) in _METRIC_FIELDS.items():
        left = _metric_value(protected, metric)
        right = _metric_value(unprotected, metric)
        delta = None if left is None or right is None else right - left
        metrics[metric.value] = MetricComparison(
            metric=metric,
            protected=left,
            unprotected=right,
            delta=delta,
            direction=direction,
            better=_better(direction, left, right),
        )

    return Comparison(
        comparison_id=comparison_id,
        comparison_hash=comparison_hash,
        config_hash=protected.config_hash,
        protected_run_id=protected.run_id,
        unprotected_run_id=unprotected.run_id,
        protected_verdict=protected.verdict,
        unprotected_verdict=unprotected.verdict,
        metrics=metrics,
    )


# ---------------------------------------------------------------------------
# Multi-run aggregation


@dataclass(frozen=True)
class MetricAggregate:
    metric: c.Metric
    median: Decimal | None
    minimum: Decimal | None
    maximum: Decimal | None
    n: int
    missing: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric.value,
            "median": decimal_text(self.median),
            "min": decimal_text(self.minimum),
            "max": decimal_text(self.maximum),
            "n": self.n,
            "missing": self.missing,
        }


@dataclass(frozen=True)
class Aggregate:
    """Cross-run median and range; percentiles are never averaged."""

    config_hash: str
    mode: c.Mode
    runs: int
    run_ids: tuple[str, ...]
    metrics: Mapping[str, MetricAggregate]

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "mode": self.mode.value,
            "runs": self.runs,
            "run_ids": list(self.run_ids),
            "metrics": {
                name: entry.to_dict() for name, entry in self.metrics.items()
            },
        }


def _median(values: Sequence[Decimal]) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / Decimal(2)


def aggregate_reports(reports: Iterable[c.Report]) -> Aggregate:
    """Aggregate same-config reports with median/min/max and non-null counts.

    Per-run percentile values stay per-run; this helper never averages
    percentiles or mixes different configurations.
    """
    run_reports = list(reports)
    if not run_reports:
        raise ReportError("aggregation needs at least one report")
    hashes = {report.config_hash for report in run_reports}
    if len(hashes) != 1:
        raise ReportError("aggregation requires one identical config_hash")
    modes = {report.mode for report in run_reports}
    if len(modes) != 1:
        raise ReportError("aggregation requires one identical run mode")
    run_ids = tuple(report.run_id for report in run_reports)
    if len(set(run_ids)) != len(run_ids):
        raise ReportError("aggregation received a duplicate run_id")

    metrics: dict[str, MetricAggregate] = {}
    for metric in _METRIC_FIELDS:
        values = [
            value
            for report in run_reports
            if (value := _metric_value(report, metric)) is not None
        ]
        metrics[metric.value] = MetricAggregate(
            metric=metric,
            median=_median(values),
            minimum=min(values) if values else None,
            maximum=max(values) if values else None,
            n=len(values),
            missing=len(run_reports) - len(values),
        )
    return Aggregate(
        config_hash=next(iter(hashes)),
        mode=next(iter(modes)),
        runs=len(run_reports),
        run_ids=run_ids,
        metrics=metrics,
    )
