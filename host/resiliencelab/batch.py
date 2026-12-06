"""Serial, versioned regression batches over frozen ResilienceLab suites.

A suite is a strict YAML document listing allowlisted experiments, the mode
and round count for each entry, optional experiment-schema parameter
overrides, per-entry report thresholds and an expectation class.  Entries run
strictly one at a time through a single :class:`orchestrator.RunManager`; a
cancellation event or ``KeyboardInterrupt`` asks the active run to stop and
records every remaining entry as ``CANCELLED`` instead of dropping it.

Results are written as stable, atomic JSON documents that retain PASS, FAIL,
INVALID, BLOCKED and CANCELLED outcomes, per-metric aggregates
(n/mean/median/p95/min/max), threshold evaluations and optional baseline
deltas.  Host-only backends label their documents ``HOST_ONLY``; only a
backend whose ``data_mode`` is exactly ``"live"`` may claim ``LIVE_QNX``.

Exit codes: ``0`` all required entries pass, ``2`` a required entry failed or
was invalid, ``3`` a required entry was blocked, ``130`` the batch was
cancelled and ``64`` the suite or arguments are invalid.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

import yaml

from . import __version__
from . import contracts as c
from . import orchestrator
from .metrics import decimal_text

__all__ = [
    "BatchError",
    "SuiteEntry",
    "Suite",
    "EntryThreshold",
    "load_suite",
    "load_suite_file",
    "load_batch_result",
    "run_suite",
    "run_suite_file",
    "compare_batch_results",
    "compare_batch_files",
    "write_document",
    "output_path",
    "SCHEMA_VERSION",
]

SCHEMA_VERSION = 1
SUITE_SCHEMA_VERSION = 1
_RESULT_KIND = "batch-result"
_COMPARISON_KIND = "batch-comparison"
_EXPECTATIONS = ("required", "advisory", "expected_negative")
_BLOCKED_CODES = frozenset({"TARGET_BLOCKED", "TARGET_UNAVAILABLE", "RUN_ACTIVE"})
_STOP_WAIT_S = orchestrator.STOP_GRACE_S + 5.0
_POLL_S = 0.05
_TOP_KEYS = frozenset(
    {"schema_version", "name", "description", "baseline", "entries"}
)
_ENTRY_KEYS = frozenset(
    {
        "id",
        "scenario_id",
        "experiment",
        "mode",
        "rounds",
        "overrides",
        "thresholds",
        "expect",
    }
)
_THRESHOLD_KEYS = frozenset({"min", "max"})
_THRESHOLD_ALIASES: dict[str, tuple[c.Metric, str]] = {
    "max_recovery_ms": (c.Metric.RECOVERY_DURATION_MS, "max"),
    "min_recovery_ms": (c.Metric.RECOVERY_DURATION_MS, "min"),
    "max_deadline_miss_rate": (c.Metric.DEADLINE_MISS_RATE, "max"),
    "min_deadline_miss_rate": (c.Metric.DEADLINE_MISS_RATE, "min"),
    "max_valid_output_rate": (c.Metric.VALID_OUTPUT_RATE, "max"),
    "min_valid_output_rate": (c.Metric.VALID_OUTPUT_RATE, "min"),
    "max_required_dropped": (c.Metric.TELEMETRY_REQUIRED_DROPPED, "max"),
    "min_required_dropped": (c.Metric.TELEMETRY_REQUIRED_DROPPED, "min"),
}
_FORBIDDEN_OVERRIDES = {
    ("schema_version",): "schema_version",
    ("name",): "name",
    ("run", "mode"): "run.mode",
}

_METRIC_ATTR = {
    c.Metric.DEADLINE_MISS_RATE: "deadline_miss_rate",
    c.Metric.VALID_OUTPUT_RATE: "valid_output_rate",
    c.Metric.RECOVERY_DURATION_MS: "recovery_duration_ms",
    c.Metric.TELEMETRY_REQUIRED_DROPPED: "required_dropped",
}
_METRIC_ORDER = tuple(_METRIC_ATTR)


class BatchError(orchestrator.InvalidRequest):
    """A suite, batch result or output request cannot be used."""

    code = "INVALID_REQUEST"


# ---------------------------------------------------------------------------
# Suite model and loading


@dataclass(frozen=True)
class EntryThreshold:
    """One report-metric bound attached to a suite entry."""

    metric: c.Metric
    minimum: Decimal | None
    maximum: Decimal | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric.value,
            "min": decimal_text(self.minimum),
            "max": decimal_text(self.maximum),
        }


@dataclass(frozen=True)
class SuiteEntry:
    """One serial batch entry: experiment, mode, rounds, gates and class."""

    entry_id: str
    scenario_id: str | None
    experiment_path: str | None
    mode: c.Mode | None
    rounds: int
    overrides: Mapping[str, Any]
    thresholds: tuple[EntryThreshold, ...]
    expect: str

    @property
    def source(self) -> str:
        return self.scenario_id if self.scenario_id is not None else str(
            self.experiment_path
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.entry_id,
            "scenario_id": self.scenario_id,
            "experiment": self.experiment_path,
            "mode": None if self.mode is None else self.mode.value,
            "rounds": self.rounds,
            "overrides": _plain(self.overrides),
            "thresholds": [item.to_dict() for item in self.thresholds],
            "expect": self.expect,
        }


@dataclass(frozen=True)
class Suite:
    """A validated, versioned serial regression suite."""

    schema_version: int
    name: str
    entries: tuple[SuiteEntry, ...]
    baseline: str | None = None
    description: str | None = None
    source_path: str | None = None
    raw_bytes: bytes = field(default=b"", repr=False, compare=False)

    @property
    def sha256(self) -> str:
        return sha256(self.raw_bytes).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "name": self.name,
            "description": self.description,
            "baseline": self.baseline,
            "source": self.source_path,
            "sha256": self.sha256,
            "entries": [entry.to_dict() for entry in self.entries],
        }


def _plain(value: Any) -> Any:
    """Return a JSON-friendly copy of a loaded YAML value."""
    if isinstance(value, Decimal):
        return decimal_text(value)
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _sha256_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


def _relative(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def _unique_mapping_constructor(
    loader: yaml.SafeLoader, node: yaml.Node, deep: bool = False
) -> dict[Any, Any]:
    result: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str):
            raise BatchError("suite keys must be strings")
        if key in result:
            raise BatchError(f"duplicate suite key {key!r}")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


class _SuiteLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys."""


_SuiteLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _unique_mapping_constructor,
)


def _yaml_document(raw: bytes) -> Mapping[str, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BatchError(f"suite is not valid UTF-8: {exc}") from None
    if text.startswith("\ufeff"):
        raise BatchError("suite must not start with a UTF-8 BOM")
    try:
        documents = list(yaml.load_all(text, Loader=_SuiteLoader))
    except BatchError:
        raise
    except yaml.YAMLError as exc:
        raise BatchError(f"suite is not valid YAML: {exc}") from None
    if len(documents) != 1:
        raise BatchError("suite must contain exactly one YAML document")
    document = documents[0]
    if not isinstance(document, Mapping):
        raise BatchError("suite must be a mapping")
    return document


def _check_keys(
    value: Mapping[str, Any], allowed: frozenset[str], where: str
) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise BatchError(f"{where} has unknown keys: {', '.join(unknown)}")


def _string(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BatchError(f"{where} must be a non-empty string")
    return value.strip()


def _decimal(value: Any, where: str) -> Decimal:
    if isinstance(value, bool):
        raise BatchError(f"{where} must be a finite number, not a boolean")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        result = Decimal(str(value))
    elif isinstance(value, str):
        try:
            result = Decimal(value.strip())
        except InvalidOperation:
            raise BatchError(f"{where} is not a number") from None
    else:
        raise BatchError(f"{where} must be a finite number")
    if not result.is_finite():
        raise BatchError(f"{where} must be finite")
    return result


def _thresholds(value: Any, where: str) -> tuple[EntryThreshold, ...]:
    if value is None:
        return ()
    if not isinstance(value, Mapping):
        raise BatchError(f"{where} must be a mapping of report metrics")
    bounds_by_metric: dict[c.Metric, dict[str, Decimal]] = {}
    for metric_name, bounds in value.items():
        if not isinstance(metric_name, str):
            raise BatchError(f"{where} metric names must be strings")
        alias = _THRESHOLD_ALIASES.get(metric_name)
        if alias is not None:
            metric, bound = alias
            if bound in bounds_by_metric.get(metric, {}):
                raise BatchError(f"{where} repeats {metric_name!r}")
            bounds_by_metric.setdefault(metric, {})[bound] = _decimal(
                bounds, f"{where}.{metric_name}"
            )
            continue
        try:
            metric = c.Metric(metric_name)
        except ValueError:
            raise BatchError(
                f"{where} has unknown metric {metric_name!r}; expected one of "
                + ", ".join(item.value for item in c.Metric)
                + " or a max_/min_ shorthand"
            ) from None
        if not isinstance(bounds, Mapping):
            raise BatchError(f"{where}.{metric_name} must be a mapping")
        _check_keys(bounds, _THRESHOLD_KEYS, f"{where}.{metric_name}")
        if not bounds:
            raise BatchError(f"{where}.{metric_name} needs min and/or max")
        target = bounds_by_metric.setdefault(metric, {})
        for bound in ("min", "max"):
            if bound not in bounds:
                continue
            if bound in target:
                raise BatchError(f"{where}.{metric_name} repeats {bound}")
            target[bound] = _decimal(bounds[bound], f"{where}.{metric_name}.{bound}")
    parsed: list[EntryThreshold] = []
    for metric in c.Metric:
        bounds = bounds_by_metric.get(metric)
        if bounds is None:
            continue
        minimum = bounds.get("min")
        maximum = bounds.get("max")
        if minimum is not None and maximum is not None and minimum > maximum:
            raise BatchError(f"{where}.{metric.value} min exceeds max")
        parsed.append(
            EntryThreshold(metric=metric, minimum=minimum, maximum=maximum)
        )
    return tuple(parsed)


def _coerce_override_scalars(value: Any) -> Any:
    """Convert YAML floats to Decimal so the strict experiment model accepts them."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, Mapping):
        return {key: _coerce_override_scalars(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_coerce_override_scalars(item) for item in value]
    return value


def _check_override_paths(
    value: Mapping[str, Any], trail: tuple[str, ...], where: str
) -> None:
    forbidden = _FORBIDDEN_OVERRIDES.get(trail)
    if forbidden is not None:
        raise BatchError(f"{where} may not override {forbidden}; use the entry fields")
    for key, item in value.items():
        if not isinstance(key, str):
            raise BatchError(f"{where} keys must be strings")
        path = trail + (key,)
        forbidden = _FORBIDDEN_OVERRIDES.get(path)
        if forbidden is not None:
            raise BatchError(
                f"{where} may not override {forbidden}; use the entry fields"
            )
        if isinstance(item, Mapping):
            _check_override_paths(item, path, where)


def _merge_override(
    base: Any, override: Any, trail: tuple[str, ...], where: str
) -> Any:
    if not isinstance(override, Mapping):
        return override
    if base is not None and not isinstance(base, Mapping):
        raise BatchError(
            f"{where}.{'.'.join(trail)} cannot be replaced by a mapping"
        )
    merged = dict(base or {})
    for key, item in override.items():
        merged[key] = _merge_override(
            merged.get(key), item, trail + (key,), where
        )
    return merged


def _entry(value: Any, index: int) -> SuiteEntry:
    where = f"entries[{index}]"
    if not isinstance(value, Mapping):
        raise BatchError(f"{where} must be a mapping")
    _check_keys(value, _ENTRY_KEYS, where)
    has_scenario = "scenario_id" in value
    has_experiment = "experiment" in value
    if has_scenario == has_experiment:
        raise BatchError(f"{where} needs exactly one of scenario_id or experiment")
    scenario_id = _string(value["scenario_id"], f"{where}.scenario_id") if has_scenario else None
    experiment_path = (
        _string(value["experiment"], f"{where}.experiment") if has_experiment else None
    )
    entry_id = (
        _string(value["id"], f"{where}.id")
        if "id" in value
        else f"entry-{index + 1}"
    )
    mode: c.Mode | None = None
    if "mode" in value:
        if value["mode"] not in ("protected", "unprotected"):
            raise BatchError(f"{where}.mode must be protected or unprotected")
        mode = c.Mode(value["mode"])
    rounds = value.get("rounds", 1)
    if isinstance(rounds, bool) or not isinstance(rounds, int):
        raise BatchError(f"{where}.rounds must be an integer")
    if not 1 <= rounds <= orchestrator.MAX_ROUNDS:
        raise BatchError(
            f"{where}.rounds must be between 1 and {orchestrator.MAX_ROUNDS}"
        )
    expect = value.get("expect", "required")
    if expect not in _EXPECTATIONS:
        raise BatchError(
            f"{where}.expect must be one of {', '.join(_EXPECTATIONS)}"
        )
    overrides = value.get("overrides", {})
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, Mapping):
        raise BatchError(f"{where}.overrides must be a mapping")
    _check_override_paths(overrides, (), f"{where}.overrides")
    return SuiteEntry(
        entry_id=entry_id,
        scenario_id=scenario_id,
        experiment_path=experiment_path,
        mode=mode,
        rounds=rounds,
        overrides=_coerce_override_scalars(dict(overrides)),
        thresholds=_thresholds(value.get("thresholds"), f"{where}.thresholds"),
        expect=expect,
    )


def load_suite(data: bytes | str, *, source_path: str | None = None) -> Suite:
    """Parse and validate one strict suite YAML document."""
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    document = _yaml_document(raw)
    _check_keys(document, _TOP_KEYS, "suite")
    version = document.get("schema_version")
    if isinstance(version, bool) or version != SUITE_SCHEMA_VERSION:
        raise BatchError(
            f"suite.schema_version must be {SUITE_SCHEMA_VERSION}"
        )
    name = _string(document.get("name"), "suite.name")
    description = None
    if "description" in document:
        description = _string(document["description"], "suite.description")
    baseline = None
    if "baseline" in document:
        baseline = _string(document["baseline"], "suite.baseline")
    raw_entries = document.get("entries")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise BatchError("suite.entries must be a non-empty list")
    entries = tuple(_entry(item, index) for index, item in enumerate(raw_entries))
    seen: set[str] = set()
    for entry in entries:
        if entry.entry_id in seen:
            raise BatchError(f"suite repeats entry id {entry.entry_id!r}")
        seen.add(entry.entry_id)
    return Suite(
        schema_version=SUITE_SCHEMA_VERSION,
        name=name,
        entries=entries,
        baseline=baseline,
        description=description,
        source_path=source_path,
        raw_bytes=raw,
    )


def load_suite_file(path: str | Path) -> Suite:
    """Read and validate a suite YAML file."""
    suite_path = Path(path)
    try:
        raw = suite_path.read_bytes()
    except OSError as exc:
        raise BatchError(f"cannot read suite {suite_path}: {exc}") from None
    return load_suite(raw, source_path=str(suite_path))


# ---------------------------------------------------------------------------
# Planning: resolve allowlisted experiments and validated overrides


@dataclass(frozen=True)
class _PlannedEntry:
    entry: SuiteEntry
    scenario: orchestrator.Scenario
    experiment: c.Experiment


def _scenario_for_source(
    repository: orchestrator.ScenarioRepository,
    scenario_id: str | None,
    experiment_path: str | None,
) -> orchestrator.Scenario:
    if scenario_id is not None:
        return repository.get(scenario_id)
    normalized = str(experiment_path).replace("\\", "/")
    path = Path(normalized)
    if path.is_absolute() or ".." in path.parts:
        raise BatchError("experiment path must stay under experiments/")
    if len(path.parts) != 2 or path.parts[0] != "experiments":
        raise BatchError("experiment path must be experiments/<allowlisted>.yaml")
    for known_id, filename in orchestrator.SCENARIO_FILES.items():
        if filename == path.parts[1]:
            return repository.get(known_id)
    raise BatchError("experiment path is not an allowlisted experiment")


def _plan_entry(
    repository: orchestrator.ScenarioRepository, entry: SuiteEntry
) -> _PlannedEntry:
    scenario = _scenario_for_source(
        repository, entry.scenario_id, entry.experiment_path
    )
    experiment = scenario.experiment
    if entry.mode is not None and entry.mode is not experiment.run.mode:
        experiment = scenario.with_mode(entry.mode)
    if entry.overrides:
        document = experiment.model_dump(mode="python")
        merged = _merge_override(
            document, entry.overrides, (), f"entry {entry.entry_id}.overrides"
        )
        try:
            experiment = c.Experiment.model_validate(merged)
        except Exception as exc:  # noqa: BLE001 - surface a bounded suite error
            raise BatchError(
                f"entry {entry.entry_id}.overrides is not a valid experiment: {exc}"
            ) from None
    if entry.mode is not None and experiment.run.mode is not entry.mode:
        raise BatchError(
            f"entry {entry.entry_id} requested mode {entry.mode.value} but the "
            f"override produced {experiment.run.mode.value}"
        )
    return _PlannedEntry(entry=entry, scenario=scenario, experiment=experiment)


# ---------------------------------------------------------------------------
# Result documents


def output_path(directory: str | Path, name: str = "batch.json") -> Path:
    """Return a safe result path inside *directory*."""
    if not name or "/" in name or "\\" in name or ".." in Path(name).parts:
        raise BatchError("result file name must be a plain file name")
    base = Path(directory)
    path = base / name
    if path.suffix != ".json":
        path = path.with_suffix(path.suffix + ".json" if path.suffix else ".json")
    return path


def write_document(path: str | Path, document: Mapping[str, Any]) -> Path:
    """Write stable, indented JSON atomically and return the final path."""
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        data = (
            json.dumps(
                document,
                sort_keys=True,
                indent=2,
                ensure_ascii=False,
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")
        handle, temporary = tempfile.mkstemp(
            dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    except OSError as exc:
        raise BatchError(f"cannot write batch result {target}: {exc}") from None
    return target


def load_batch_result(path: str | Path) -> dict[str, Any]:
    """Load and validate one previous batch result document."""
    result_path = Path(path)
    try:
        document = json.loads(result_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise BatchError(f"cannot read batch result {result_path}: {exc}") from None
    except ValueError as exc:
        raise BatchError(f"batch result is not valid JSON: {exc}") from None
    if not isinstance(document, Mapping):
        raise BatchError("batch result must be a mapping")
    if document.get("kind") != _RESULT_KIND:
        raise BatchError("document is not a batch result")
    version = document.get("schema_version")
    if isinstance(version, bool) or version != SCHEMA_VERSION:
        raise BatchError(
            f"batch result schema_version must be {SCHEMA_VERSION}"
        )
    if not isinstance(document.get("entries"), list):
        raise BatchError("batch result has no entries list")
    if not isinstance(document.get("data_mode"), str):
        raise BatchError("batch result has no data_mode")
    return dict(document)


# ---------------------------------------------------------------------------
# Metrics, thresholds and aggregates


def _report_metric(report: c.Report, metric: c.Metric) -> Decimal | None:
    attribute = _METRIC_ATTR[metric]
    value = getattr(report.metrics, attribute)
    if value is None:
        return None
    return value if isinstance(value, Decimal) else Decimal(value)


def _threshold_evaluation(
    threshold: EntryThreshold, report: c.Report | None
) -> dict[str, Any]:
    record: dict[str, Any] = {
        **threshold.to_dict(),
        "actual": None,
        "status": c.AssertionStatus.INVALID.value,
        "reason": None,
    }
    if report is None:
        record["reason"] = "no report is available for threshold evaluation"
        return record
    actual = _report_metric(report, threshold.metric)
    record["actual"] = decimal_text(actual)
    if actual is None:
        record["reason"] = f"{threshold.metric.value} has no computable value"
        return record
    if threshold.minimum is not None and actual < threshold.minimum:
        record.update(
            status=c.AssertionStatus.FAIL.value,
            reason=(
                f"{threshold.metric.value} {decimal_text(actual)} is below "
                f"min {decimal_text(threshold.minimum)}"
            ),
        )
    elif threshold.maximum is not None and actual > threshold.maximum:
        record.update(
            status=c.AssertionStatus.FAIL.value,
            reason=(
                f"{threshold.metric.value} {decimal_text(actual)} exceeds "
                f"max {decimal_text(threshold.maximum)}"
            ),
        )
    else:
        record["status"] = c.AssertionStatus.PASS.value
    return record


def _decimal_or_none(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _percentile(ordered: Sequence[Decimal], percentile: int) -> Decimal:
    rank = max(1, math.ceil(percentile * len(ordered) / 100))
    return ordered[rank - 1]


def _statistics(values: Iterable[Decimal]) -> dict[str, Any]:
    ordered = sorted(values)
    count = len(ordered)
    if not count:
        return {
            "n": 0,
            "mean": None,
            "median": None,
            "p95": None,
            "min": None,
            "max": None,
        }
    total = sum(ordered, Decimal(0))
    middle = count // 2
    median = (
        ordered[middle]
        if count % 2
        else (ordered[middle - 1] + ordered[middle]) / Decimal(2)
    )
    return {
        "n": count,
        "mean": decimal_text(total / Decimal(count)),
        "median": decimal_text(median),
        "p95": decimal_text(_percentile(ordered, 95)),
        "min": decimal_text(ordered[0]),
        "max": decimal_text(ordered[-1]),
    }


def _aggregate_rounds(
    rounds: Sequence[Mapping[str, Any]], total_rounds: int
) -> dict[str, Any]:
    metrics: dict[str, Any] = {}
    for metric in _METRIC_ORDER:
        values = [
            value
            for item in rounds
            if (value := _decimal_or_none((item.get("metrics") or {}).get(metric.value)))
            is not None
        ]
        stats = _statistics(values)
        stats["missing"] = total_rounds - stats["n"]
        metrics[metric.value] = stats
    return {
        "rounds": total_rounds,
        "recorded": len(rounds),
        "metrics": metrics,
    }


# ---------------------------------------------------------------------------
# Execution


def _scope(data_mode: str) -> str:
    return "LIVE_QNX" if data_mode == "live" else "HOST_ONLY"


def _base_record(
    plan: _PlannedEntry, round_index: int, data_mode: str
) -> dict[str, Any]:
    entry = plan.entry
    return {
        "entry_id": entry.entry_id,
        "round": round_index,
        "rounds": entry.rounds,
        "scenario_id": plan.scenario.scenario_id,
        "experiment": plan.scenario.source_path,
        "mode": plan.experiment.run.mode.value,
        "config_hash": c.config_hash(plan.experiment),
        "expect": entry.expect,
        "data_mode": data_mode,
        "verification_scope": _scope(data_mode),
        "run_id": None,
        "state": None,
        "run_verdict": c.Verdict.NOT_EVALUATED.value,
        "verdict": "INVALID",
        "thresholds": [],
        "metrics": {metric.value: None for metric in _METRIC_ORDER},
        "report": None,
        "events": None,
        "reasons": [],
        "error_code": None,
        "expectation_met": None,
        "gating": entry.expect == "required",
        "cancelled_by_batch": False,
        "duration_ms": 0,
    }


def _cancelled_record(
    plan: _PlannedEntry, round_index: int, data_mode: str, reason: str
) -> dict[str, Any]:
    record = _base_record(plan, round_index, data_mode)
    record.update(verdict="CANCELLED", state="CANCELLED", reasons=[reason])
    return record


def _blocked_record(
    plan: _PlannedEntry,
    round_index: int,
    data_mode: str,
    code: str,
    message: str,
) -> dict[str, Any]:
    record = _base_record(plan, round_index, data_mode)
    record.update(verdict="BLOCKED", state="BLOCKED", error_code=code)
    record["reasons"] = [f"{code}: {message}" if message else code]
    return record


def _wait_for_session(
    manager: orchestrator.RunManager,
    session: orchestrator.RunSession,
    cancel_event: Any,
) -> bool:
    """Wait for *session*, asking it to stop when *cancel_event* is set.

    Returns ``True`` when the batch cancellation path was taken.
    """
    while not session.terminal:
        if cancel_event is not None and cancel_event.is_set():
            manager.request_stop(session.run_id)
            session.join(_STOP_WAIT_S)
            return True
        session.join(_POLL_S)
    return False


def _evaluate_session(
    manager: orchestrator.RunManager,
    plan: _PlannedEntry,
    round_index: int,
    session: orchestrator.RunSession,
    cancelled_by_batch: bool,
    started: float,
) -> dict[str, Any]:
    record = _base_record(plan, round_index, session.data_mode)
    record.update(
        run_id=session.run_id,
        state=session.state.value,
        run_verdict=session.verdict.value,
        reasons=list(session.reasons),
        error_code=session.error_code,
        duration_ms=max(0, int(round((_monotonic() - started) * 1000))),
    )
    report = session.report
    if report is not None:
        record["metrics"] = {
            metric.value: decimal_text(_report_metric(report, metric))
            for metric in _METRIC_ORDER
        }
        record["report"] = {
            "json": _relative(manager.root, session.paths.file("report.json")),
            "html": _relative(manager.root, session.paths.file("report.html")),
            "sha256": session.report_sha256,
            "html_sha256": session.html_sha256,
        }
        record["events"] = {
            "count": len(session.events),
            "sha256": session.events_sha256,
            "path": _relative(manager.root, session.paths.file("events.ndjson")),
        }
    if cancelled_by_batch and session.state is c.RunState.ABORTED:
        record.update(verdict="CANCELLED", cancelled_by_batch=True)
        if not record["reasons"]:
            record["reasons"] = ["CANCELLED: batch cancellation stopped the run"]
        return record
    record["thresholds"] = [
        _threshold_evaluation(threshold, report)
        for threshold in plan.entry.thresholds
    ]
    if session.state is c.RunState.ERROR and session.error_code in _BLOCKED_CODES:
        record["verdict"] = "BLOCKED"
        return record
    if session.state is not c.RunState.COMPLETED:
        record["verdict"] = "INVALID"
        return record
    statuses = {item["status"] for item in record["thresholds"]}
    if c.AssertionStatus.FAIL.value in statuses:
        record["verdict"] = "FAIL"
    elif session.verdict is c.Verdict.FAIL:
        record["verdict"] = "FAIL"
    elif c.AssertionStatus.INVALID.value in statuses:
        record["verdict"] = "INVALID"
    elif session.verdict is not c.Verdict.PASS:
        record["verdict"] = "INVALID"
    else:
        record["verdict"] = "PASS"
    if plan.entry.expect == "expected_negative":
        record["expectation_met"] = record["verdict"] in {"FAIL", "INVALID"}
    elif record["verdict"] == "CANCELLED":
        record["expectation_met"] = None
    else:
        record["expectation_met"] = record["verdict"] == "PASS"
    return record


def _monotonic() -> float:
    return time.monotonic()


def _execute_round(
    manager: orchestrator.RunManager,
    plan: _PlannedEntry,
    round_index: int,
    cancel_event: Any,
) -> dict[str, Any]:
    """Run exactly one round and always release the single target slot."""
    data_mode = str(getattr(manager.backend, "data_mode", "unknown"))
    started = _monotonic()
    resolved = orchestrator.ResolvedExperiment(
        scenario=plan.scenario,
        experiment=plan.experiment,
        mode=plan.experiment.run.mode,
    )
    session: orchestrator.RunSession | None = None
    try:
        try:
            session = manager.start_run(resolved, async_run=True)
        except (
            orchestrator.TargetBlocked,
            orchestrator.TargetUnavailable,
            orchestrator.RunBusy,
        ) as exc:
            return _blocked_record(
                plan, round_index, data_mode, exc.code, str(exc)
            )
        cancelled = _wait_for_session(manager, session, cancel_event)
        return _evaluate_session(
            manager, plan, round_index, session, cancelled, started
        )
    finally:
        # Release only this round's session; never touch an unrelated run.
        if session is not None and not session.terminal:
            try:
                manager.request_stop(session.run_id)
            finally:
                session.join(_STOP_WAIT_S)


def _rollup_entry(
    planned: _PlannedEntry, rounds: list[dict[str, Any]]
) -> dict[str, Any]:
    entry = planned.entry
    verdicts = [item["verdict"] for item in rounds]
    ordered = ("FAIL", "INVALID", "BLOCKED", "CANCELLED")
    verdict = next((name for name in ordered if name in verdicts), "PASS")
    if entry.expect == "expected_negative":
        met: bool | None = verdict in {"FAIL", "INVALID"}
    elif verdict == "CANCELLED":
        met = None
    else:
        met = verdict == "PASS"
    return {
        "entry_id": entry.entry_id,
        "scenario_id": planned.scenario.scenario_id,
        "experiment": planned.scenario.source_path,
        "mode": planned.experiment.run.mode.value,
        "config_hash": c.config_hash(planned.experiment),
        "expect": entry.expect,
        "gating": entry.expect == "required",
        "rounds": entry.rounds,
        "verdict": verdict,
        "expectation_met": met,
        "thresholds": [item.to_dict() for item in entry.thresholds],
        "verdicts": {
            name: verdicts.count(name)
            for name in ("PASS", "FAIL", "INVALID", "BLOCKED", "CANCELLED")
        },
        "run_verdicts": {
            name: [item["run_verdict"] for item in rounds].count(name)
            for name in (
                c.Verdict.PASS.value,
                c.Verdict.FAIL.value,
                c.Verdict.INVALID.value,
                c.Verdict.NOT_EVALUATED.value,
            )
        },
        "aggregate": _aggregate_rounds(rounds, entry.rounds),
        "runs": rounds,
    }


def _exit_code(entries: Sequence[Mapping[str, Any]], cancelled: bool) -> int:
    if cancelled:
        return 130
    required = [item for item in entries if item["expect"] == "required"]
    if any(item["verdict"] in {"FAIL", "INVALID"} for item in required):
        return 2
    if any(item["verdict"] == "BLOCKED" for item in required):
        return 3
    if any(item["verdict"] == "CANCELLED" for item in required):
        return 130
    return 0


# ---------------------------------------------------------------------------
# Comparison


def _comparison_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    aggregate = entry.get("aggregate") or {}
    return {
        "verdict": entry.get("verdict"),
        "expect": entry.get("expect"),
        "metrics": aggregate.get("metrics") or {},
    }


def _metric_deltas(
    baseline: Mapping[str, Any], current: Mapping[str, Any]
) -> dict[str, Any]:
    deltas: dict[str, Any] = {}
    names = set(baseline) | set(current)
    for name in sorted(names):
        left = baseline.get(name) or {}
        right = current.get(name) or {}
        entry: dict[str, Any] = {
            "baseline": {
                key: left.get(key)
                for key in ("n", "mean", "median", "p95", "min", "max")
            },
            "current": {
                key: right.get(key)
                for key in ("n", "mean", "median", "p95", "min", "max")
            },
            "delta": {},
        }
        for stat in ("mean", "median", "p95", "min", "max"):
            before = _decimal_or_none(left.get(stat))
            after = _decimal_or_none(right.get(stat))
            entry["delta"][stat] = (
                None
                if before is None or after is None
                else decimal_text(after - before)
            )
        entry["delta"]["n"] = (
            None
            if left.get("n") is None or right.get("n") is None
            else int(right.get("n", 0)) - int(left.get("n", 0))
        )
        deltas[str(name)] = entry
    return deltas


def compare_batch_results(
    baseline: Mapping[str, Any], current: Mapping[str, Any]
) -> dict[str, Any]:
    """Compare two validated batch results without conflating data modes."""
    for label, document in (("baseline", baseline), ("current", current)):
        if document.get("kind") != _RESULT_KIND:
            raise BatchError(f"{label} document is not a batch result")
        version = document.get("schema_version")
        if isinstance(version, bool) or version != SCHEMA_VERSION:
            raise BatchError(f"{label} document has an unsupported schema_version")
        if not isinstance(document.get("entries"), list):
            raise BatchError(f"{label} document has no entries list")
        if not isinstance(document.get("data_mode"), str):
            raise BatchError(f"{label} document has no data_mode")
    baseline_mode = baseline["data_mode"]
    current_mode = current["data_mode"]
    comparable = baseline_mode == current_mode
    reason = None if comparable else "DATA_MODE_MISMATCH"
    baseline_entries = {
        str(item.get("entry_id")): item for item in baseline.get("entries", [])
    }
    current_entries = {
        str(item.get("entry_id")): item for item in current.get("entries", [])
    }
    entries: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []
    if comparable:
        for entry_id in sorted(set(baseline_entries) | set(current_entries)):
            before = baseline_entries.get(entry_id)
            after = current_entries.get(entry_id)
            entry: dict[str, Any] = {"entry_id": entry_id}
            if before is None:
                entry.update(added=True, verdict=None)
                entry["current"] = _comparison_entry(after or {})
            elif after is None:
                entry.update(added=False, removed=True)
                entry["baseline"] = _comparison_entry(before)
            else:
                entry["baseline"] = _comparison_entry(before)
                entry["current"] = _comparison_entry(after)
                entry["metrics"] = _metric_deltas(
                    entry["baseline"]["metrics"], entry["current"]["metrics"]
                )
                if entry["baseline"]["verdict"] != entry["current"]["verdict"]:
                    changes.append(
                        {
                            "entry_id": entry_id,
                            "from": entry["baseline"]["verdict"],
                            "to": entry["current"]["verdict"],
                        }
                    )
            entries.append(entry)
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": _COMPARISON_KIND,
        "generated_at": _utc_now(),
        "comparable": comparable,
        "reason": reason,
        "data_mode": {"baseline": baseline_mode, "current": current_mode},
        "identity": {
            "baseline": {
                "batch_id": baseline.get("batch_id"),
                "suite": baseline.get("suite"),
                "build_id": (baseline.get("backend") or {}).get("build_id"),
                "source_revision": (baseline.get("backend") or {}).get(
                    "source_revision"
                ),
            },
            "current": {
                "batch_id": current.get("batch_id"),
                "suite": current.get("suite"),
                "build_id": (current.get("backend") or {}).get("build_id"),
                "source_revision": (current.get("backend") or {}).get(
                    "source_revision"
                ),
            },
        },
        "entries": entries,
        "summary": {
            "entries": len(entries),
            "verdict_changes": changes,
            "added": (
                sorted(set(current_entries) - set(baseline_entries))
                if comparable
                else []
            ),
            "removed": (
                sorted(set(baseline_entries) - set(current_entries))
                if comparable
                else []
            ),
        },
        "exit_code": 0 if comparable else 2,
    }


def compare_batch_files(
    baseline_path: str | Path, current_path: str | Path
) -> dict[str, Any]:
    """Load two batch result files and compare them in a stable order."""
    return compare_batch_results(
        load_batch_result(baseline_path), load_batch_result(current_path)
    )


# ---------------------------------------------------------------------------
# Suite execution


def _resolve_baseline(
    manager: orchestrator.RunManager,
    suite: Suite,
    baseline: str | Path | Mapping[str, Any] | None,
) -> tuple[dict[str, Any] | None, str | None]:
    if isinstance(baseline, Mapping):
        document = dict(baseline)
        if document.get("kind") != _RESULT_KIND:
            raise BatchError("baseline document is not a batch result")
        version = document.get("schema_version")
        if isinstance(version, bool) or version != SCHEMA_VERSION:
            raise BatchError("baseline document has an unsupported schema_version")
        return document, None
    value = baseline if baseline is not None else suite.baseline
    if value is None:
        return None, None
    path = Path(value)
    if not path.is_absolute():
        candidate = manager.root / path
        path = candidate if candidate.is_file() else path
    return load_batch_result(path), _relative(manager.root, path)


def run_suite(
    manager: orchestrator.RunManager,
    suite: Suite,
    *,
    output_dir: str | Path,
    filename: str = "batch.json",
    baseline: str | Path | Mapping[str, Any] | None = None,
    cancel_event: Any | None = None,
    on_round: Callable[[Mapping[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run *suite* strictly serially and write one atomic result document."""
    planned = [_plan_entry(manager.scenarios, entry) for entry in suite.entries]
    baseline_document, baseline_path = _resolve_baseline(manager, suite, baseline)
    target = output_path(output_dir, filename)
    started_at = _utc_now()
    data_mode = str(getattr(manager.backend, "data_mode", "unknown"))
    records: dict[str, list[dict[str, Any]]] = {
        plan.entry.entry_id: [] for plan in planned
    }
    cancelled = False
    cancel_reason: str | None = None
    interrupted = False

    def record(item: dict[str, Any]) -> None:
        records[item["entry_id"]].append(item)
        if on_round is not None:
            on_round(item)

    for plan in planned:
        entry = plan.entry
        for round_index in range(1, entry.rounds + 1):
            if interrupted or cancelled or (
                cancel_event is not None and cancel_event.is_set()
            ):
                cancelled = True
                cancel_reason = cancel_reason or "cancellation requested"
                record(
                    _cancelled_record(
                        plan,
                        round_index,
                        data_mode,
                        "CANCELLED: batch cancelled before the run started",
                    )
                )
                continue
            try:
                item = _execute_round(
                    manager, plan, round_index, cancel_event
                )
            except KeyboardInterrupt:
                interrupted = True
                cancelled = True
                cancel_reason = "KeyboardInterrupt"
                record(
                    _cancelled_record(
                        plan,
                        round_index,
                        data_mode,
                        "CANCELLED: batch interrupted by the operator",
                    )
                )
                continue
            record(item)
            if item["cancelled_by_batch"] or (
                cancel_event is not None and cancel_event.is_set()
            ):
                cancelled = True
                cancel_reason = cancel_reason or "cancellation requested"

    entries = [
        _rollup_entry(plan, records[plan.entry.entry_id]) for plan in planned
    ]
    verdict_counts = {
        name: sum(1 for item in entries if item["verdict"] == name)
        for name in ("PASS", "FAIL", "INVALID", "BLOCKED", "CANCELLED")
    }
    run_verdict_counts = {
        name: sum(
            1
            for entry in entries
            for item in entry["runs"]
            if item["run_verdict"] == name
        )
        for name in (
            c.Verdict.PASS.value,
            c.Verdict.FAIL.value,
            c.Verdict.INVALID.value,
            c.Verdict.NOT_EVALUATED.value,
        )
    }
    suite_document = suite.to_dict()
    if suite.source_path is not None:
        suite_document["source"] = _relative(manager.root, Path(suite.source_path))
    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": _RESULT_KIND,
        "batch_id": _batch_id(),
        "started_at": started_at,
        "finished_at": _utc_now(),
        "suite": suite_document,
        "backend": {
            "data_mode": data_mode,
            "transport": getattr(manager.backend, "transport", "unknown"),
            "build_id": manager.build_id(),
            "source_revision": manager.source_revision(),
        },
        "data_mode": data_mode,
        "verification_scope": _scope(data_mode),
        "host_only": data_mode != "live",
        "verifier": {
            "report_schema_version": 1,
            "report_builder": "resiliencelab.report.build_report",
            "host_version": __version__,
        },
        "cancelled": cancelled,
        "cancel_reason": cancel_reason,
        "entries": entries,
        "summary": {
            "entries": len(entries),
            "rounds": sum(entry["rounds"] for entry in entries),
            "required": sum(1 for entry in entries if entry["expect"] == "required"),
            "advisory": sum(1 for entry in entries if entry["expect"] == "advisory"),
            "expected_negative": sum(
                1 for entry in entries if entry["expect"] == "expected_negative"
            ),
            "verdicts": verdict_counts,
            "run_verdicts": run_verdict_counts,
        },
        "baseline": None,
        "exit_code": _exit_code(entries, cancelled),
    }
    if baseline_document is not None:
        comparison = compare_batch_results(baseline_document, result)
        result["baseline"] = {
            "path": baseline_path,
            "loaded": True,
            **comparison,
        }
    result["output"] = {
        "directory": _relative(manager.root, target.parent),
        "file": target.name,
    }
    write_document(target, result)
    return result


def _batch_id() -> str:
    return str(uuid.uuid4())


def run_suite_file(
    manager: orchestrator.RunManager,
    suite_path: str | Path,
    **kwargs: Any,
) -> dict[str, Any]:
    """Load a suite file and run it."""
    return run_suite(manager, load_suite_file(suite_path), **kwargs)
