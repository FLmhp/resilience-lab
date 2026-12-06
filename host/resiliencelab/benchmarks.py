"""Read-only view of the accepted P1 observability overhead benchmark receipt.

The dashboard never recomputes a benchmark result.  This module reads the
fixed P1-07 receipt, validates its shape and returns the recorded summary so
the browser can display medians, bootstrap intervals and the receipt's own
"not distinguishable" wording verbatim.

No path or identifier from a request is used to locate the file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["BenchmarkError", "BENCHMARK_ID", "RECEIPT_PATH", "load_overhead_summary"]

BENCHMARK_ID = "p1-07-overhead"
RECEIPT_PATH = Path("artifacts/baseline/p0-g3/p1-07-overhead.json")

_METRIC_ORDER = (
    "control.latency_p50_us",
    "control.latency_p95_us",
    "control.latency_p99_us",
    "control.jitter_abs_p99_us",
    "control.deadline_miss_rate",
    "control.completed_cycles",
)

_SAMPLE_FIELDS = ("n", "median", "p95", "min", "max")


class BenchmarkError(Exception):
    """The fixed receipt is missing or does not have the expected shape."""


def _require_mapping(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise BenchmarkError(f"receipt field {field!r} is not an object")
    return value


def _sample(sample: Any, field: str) -> dict[str, Any]:
    if not isinstance(sample, dict):
        raise BenchmarkError(f"receipt aggregate {field!r} is not an object")
    return {name: sample.get(name) for name in _SAMPLE_FIELDS}


def _metrics(aggregate: Any, field: str) -> dict[str, dict[str, Any]]:
    metrics = _require_mapping(aggregate, field).get("metrics")
    metrics = _require_mapping(metrics, f"{field}.metrics")
    return {name: _sample(value, f"{field}.{name}") for name, value in metrics.items()}


def _median(
    configurations: dict[str, dict[str, dict[str, Any]]],
    config_id: str,
    metric: str,
) -> Any:
    metrics = configurations.get(config_id)
    if metrics is None:
        raise BenchmarkError(f"receipt has no aggregate for {config_id!r}")
    sample = metrics.get(metric)
    if sample is None:
        raise BenchmarkError(f"receipt has no {metric!r} aggregate for {config_id!r}")
    return sample.get("median")


def load_overhead_summary(root: Path) -> dict[str, Any]:
    """Return the P1-07 receipt summary without modifying or extrapolating it."""
    base = Path(root).resolve()
    path = (base / RECEIPT_PATH).resolve()
    if base not in path.parents:
        raise BenchmarkError("benchmark receipt path escapes the project root")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BenchmarkError(
            "the P1-07 benchmark receipt is not stored on this host"
        ) from None
    except (OSError, ValueError) as exc:
        raise BenchmarkError(f"the P1-07 benchmark receipt is unreadable: {exc}") from None

    if not isinstance(document, dict):
        raise BenchmarkError("the P1-07 benchmark receipt is not an object")
    if document.get("case") != BENCHMARK_ID:
        raise BenchmarkError("the stored receipt is not the P1-07 benchmark")

    protocol = _require_mapping(document.get("protocol"), "protocol")
    aggregates = _require_mapping(document.get("aggregates"), "aggregates")
    comparisons = _require_mapping(document.get("comparisons"), "comparisons")
    limitations = document.get("limitations")
    if not isinstance(limitations, list) or not all(
        isinstance(item, str) for item in limitations
    ):
        raise BenchmarkError("receipt field 'limitations' is not a list of strings")

    config_ids = protocol.get("configs")
    if not isinstance(config_ids, list) or not all(
        isinstance(item, str) for item in config_ids
    ):
        raise BenchmarkError("receipt field 'protocol.configs' is not a list of strings")

    configuration_metrics: dict[str, dict[str, dict[str, Any]]] = {}
    configurations: list[dict[str, Any]] = []
    for config_id in config_ids:
        aggregate = _require_mapping(aggregates.get(config_id), f"aggregates.{config_id}")
        metrics = _metrics(aggregate, f"aggregates.{config_id}")
        configuration_metrics[config_id] = metrics
        configurations.append(
            {
                "id": config_id,
                "runs_recorded": aggregate.get("runs_recorded"),
                "runs_passed": aggregate.get("runs_passed"),
                "samples": metrics,
            }
        )

    comparison_groups: list[dict[str, Any]] = []
    for key, raw_group in comparisons.items():
        group = _require_mapping(raw_group, f"comparisons.{key}")
        baseline_config = group.get("baseline_config")
        treatment_config = group.get("treatment_config")
        metric_values = _require_mapping(group.get("metrics"), f"comparisons.{key}.metrics")
        names = [name for name in _METRIC_ORDER if name in metric_values]
        names.extend(sorted(name for name in metric_values if name not in _METRIC_ORDER))
        entries: list[dict[str, Any]] = []
        for name in names:
            value = _require_mapping(metric_values[name], f"comparisons.{key}.{name}")
            note = value.get("note")
            if not isinstance(note, str):
                raise BenchmarkError(
                    f"receipt comparison {key}.{name} has no recorded note"
                )
            entries.append(
                {
                    "metric": name,
                    "n_baseline": value.get("n_baseline"),
                    "n_treatment": value.get("n_treatment"),
                    "baseline_median": _median(
                        configuration_metrics, str(baseline_config), name
                    ),
                    "treatment_median": _median(
                        configuration_metrics, str(treatment_config), name
                    ),
                    "median_difference": value.get("median_difference"),
                    "ci95_low": value.get("ci95_low"),
                    "ci95_high": value.get("ci95_high"),
                    "distinguishable": value.get("distinguishable"),
                    "note": note,
                }
            )
        comparison_groups.append(
            {
                "id": key,
                "baseline_config": baseline_config,
                "treatment_config": treatment_config,
                "baseline_runs": group.get("baseline_runs"),
                "treatment_runs": group.get("treatment_runs"),
                "metrics": entries,
            }
        )

    statistics = protocol.get("statistics")
    return {
        "schema_version": 1,
        "kind": "p1-benchmark-comparison",
        "benchmark_id": BENCHMARK_ID,
        "receipt": RECEIPT_PATH.as_posix(),
        "case": document.get("case"),
        "classification": document.get("classification"),
        "result": document.get("result"),
        "session": document.get("session"),
        "build_id": document.get("build_id"),
        "source_revision": document.get("source_revision"),
        "started_utc": document.get("started_utc"),
        "finished_utc": document.get("finished_utc"),
        "protocol": {
            "rounds": protocol.get("rounds"),
            "configs": config_ids,
            "statistics": statistics if isinstance(statistics, dict) else {},
            "workload": protocol.get("workload")
            if isinstance(protocol.get("workload"), dict)
            else {},
        },
        "configurations": configurations,
        "comparisons": comparison_groups,
        "limitations": limitations,
        "checks": document.get("checks") if isinstance(document.get("checks"), dict) else {},
    }
