"""FastAPI REST/SSE surface for ResilienceLab (frozen v1 §4.4).

The API is a thin view over :class:`orchestrator.RunManager`: it never
computes a verdict, never accepts a target URL/path/command/PID, and binds to
localhost only.  Every error response uses the frozen body
``{"error": {"code", "message", "retryable"}}``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
import uuid as uuid_module
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, AsyncIterator, Literal

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import (
    __version__,
    batch,
    benchmarks,
    causality,
    contracts as c,
    diagnostics,
    ham,
    llm_diagnostics as llm_diag,
    orchestrator,
    report as report_module,
)
from .live import UnavailableBackend
from .orchestrator import InvalidRequest, OrchestratorError, RunManager

__all__ = [
    "ComparisonRequest",
    "RunRequest",
    "create_app",
    "openapi_text",
]

_ERROR_CODES = {
    400: "INVALID_REQUEST",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "RUN_ACTIVE",
    422: "INVALID_REQUEST",
    500: "INTERNAL_ERROR",
    503: "TARGET_UNAVAILABLE",
}


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class RunRequest(_StrictModel):
    scenario_id: str | None = Field(default=None, min_length=1, max_length=64)
    config: dict[str, Any] | str | None = None
    mode: Literal["protected", "unprotected"] | None = None


class ComparisonRequest(_StrictModel):
    scenario_id: str | None = Field(default=None, min_length=1, max_length=64)
    config: dict[str, Any] | str | None = None
    run_ids: list[str] | None = None
    rounds: int = Field(default=1, ge=1, le=10)


def _error_response(status: int, code: str, message: str, retryable: bool) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": code,
                "message": message[:512],
                "retryable": retryable,
            }
        },
    )


def _resolve(
    repo: orchestrator.ScenarioRepository,
    scenario_id: str | None,
    config: dict[str, Any] | str | None,
    mode: str | None,
) -> orchestrator.ResolvedExperiment:
    if (scenario_id is None) == (config is None):
        raise InvalidRequest("exactly one of scenario_id or config is required")
    requested = orchestrator.c.Mode(mode) if mode is not None else None
    if scenario_id is not None:
        return repo.resolve(scenario_id, requested)
    assert config is not None
    return repo.resolve_config(config, requested)


def _json(data: Any) -> JSONResponse:
    return JSONResponse(content=data)


def _sse(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _event_id(request: Request) -> int:
    last_id = request.headers.get("last-event-id")
    raw = last_id if last_id is not None else request.query_params.get("last_event_id")
    if raw is None or raw == "":
        return 0
    try:
        value = int(raw)
    except ValueError:
        raise InvalidRequest("Last-Event-ID must be a non-negative integer") from None
    if value < 0:
        raise InvalidRequest("Last-Event-ID must be a non-negative integer")
    # A native EventSource reports the last received ID. The dashboard's
    # query parameter is the existing inclusive paging/resume cursor.
    return value + 1 if last_id is not None else value


_BATCHES_ENV = "RESILIENCELAB_BATCHES_DIR"
_MAX_EVENT_FILE_BYTES = 50 * 1024 * 1024
_TERMINAL_STATES = {state.value for state in c.TERMINAL_STATES}


class _EvidenceInvalid(OrchestratorError):
    code = "EVIDENCE_INVALID"
    status_code = 422
    retryable = False


class _AnalysisNotReady(OrchestratorError):
    code = "ANALYSIS_NOT_READY"
    status_code = 409
    retryable = True


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _relative(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"cannot serialise {type(value).__name__}")


def _canonical_json_bytes(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
            default=_json_default,
        )
        + "\n"
    ).encode("utf-8")


def _provenance(view: dict[str, Any]) -> dict[str, Any]:
    data_mode = view.get("data_mode") if view.get("data_mode") in {"live", "replay"} else "replay"
    return {
        "run_id": view.get("run_id"),
        "data_mode": data_mode,
        "live": data_mode == "live",
        "verification_scope": "LIVE_QNX" if data_mode == "live" else "REPLAY",
        "labels": ["LIVE_QNX"] if data_mode == "live" else ["REPLAY"],
        "host_version": __version__,
    }


def _run_view(manager: RunManager, run_id: str) -> dict[str, Any]:
    return manager.get_run(orchestrator.validate_run_id(run_id))


def _parse_stored_events(
    manager: RunManager, run_id: str
) -> tuple[list[c.Event], bytes, list[dict[str, Any]]]:
    """Read the authoritative NDJSON and return validated events plus errors."""
    paths = orchestrator.RunPaths.existing(manager.runs_root, run_id)
    path = paths.file("events.ndjson")
    try:
        raw = path.read_bytes()
    except OSError:
        return [], b"", [{"line": None, "error": "EVENTS_FILE_MISSING"}]
    if len(raw) > _MAX_EVENT_FILE_BYTES:
        return [], raw, [{"line": None, "error": "EVENTS_FILE_TOO_LARGE"}]
    events: list[c.Event] = []
    errors: list[dict[str, Any]] = []
    for number, line in enumerate(raw.splitlines(), start=1):
        if not line:
            errors.append({"line": number, "error": "EMPTY_EVENT_LINE"})
            continue
        try:
            events.append(c.parse_event(line))
        except (c.ContractError, ValueError) as exc:
            errors.append({"line": number, "error": str(exc)[:240]})
    return events, raw, errors


def _require_events(
    manager: RunManager, run_id: str
) -> tuple[list[c.Event], bytes, dict[str, Any]]:
    events, raw, errors = _parse_stored_events(manager, run_id)
    if errors:
        raise _EvidenceInvalid(
            f"run {run_id} has {len(errors)} unparsable event line(s)"
        )
    if not events:
        raise _AnalysisNotReady(f"run {run_id} has no stored events")
    return events, raw, {"count": len(events), "bytes": len(raw)}


def _load_report(
    manager: RunManager, run_id: str
) -> tuple[c.Report | None, str | None]:
    paths = orchestrator.RunPaths.existing(manager.runs_root, run_id)
    path = paths.file("report.json")
    if not path.is_file():
        return None, None
    try:
        raw = path.read_bytes()
        document = json.loads(raw.decode("utf-8"), parse_float=Decimal)
        return c.Report.model_validate(document), hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError, c.ContractError) as exc:
        raise _EvidenceInvalid(
            f"run {run_id} has an unreadable report: {type(exc).__name__}"
        ) from None


def _report_document(report: c.Report) -> dict[str, Any]:
    return json.loads(report_module.report_json(report))


def _analysis_context(
    manager: RunManager, run_id: str
) -> tuple[dict[str, Any], list[c.Event], bytes, c.Report, str | None]:
    view = _run_view(manager, run_id)
    report, report_sha = _load_report(manager, run_id)
    if report is None:
        raise _ReportNotReady("report is not available for this run")
    events, raw, _ = _require_events(manager, run_id)
    return view, events, raw, report, report_sha


def _graph_document(
    view: dict[str, Any], events: list[c.Event], report: c.Report
) -> dict[str, Any]:
    try:
        graph = causality.build_graph(events, report, run_id=str(view["run_id"]))
    except causality.CausalGraphError as exc:
        raise _EvidenceInvalid(str(exc)) from None
    return graph.to_dict()


def _event_mappings(events: list[c.Event]) -> list[dict[str, Any]]:
    return [event.model_dump(mode="python", by_alias=True) for event in events]


def _diagnosis_document(
    view: dict[str, Any],
    app: FastAPI,
    run_id: str,
    *,
    report: c.Report,
    events: list[c.Event],
    graph: dict[str, Any],
    include_llm: bool = True,
) -> dict[str, Any]:
    provider = getattr(app.state, "diagnosis_provider", None)
    external = bool(
        provider is not None
        and getattr(app.state, "allow_external_diagnosis", False)
    )
    data_mode = str(view.get("data_mode") or "replay")
    limitations = [
        "Advisory host diagnosis only; it cannot change the stored verdict.",
        "Evidence is limited to the stored v1 event stream and report.",
        (
            "REPLAY evidence; this is not a live QNX observation."
            if data_mode != "live"
            else "LIVE_QNX evidence supplied by the host target link."
        ),
        (
            "An explicitly enabled external provider may be used."
            if external
            else "No external provider is enabled; diagnosis stays rule_based."
        ),
    ]
    diagnosis = diagnostics.diagnose(
        report,
        _event_mappings(events),
        report.assertions,
        report.metrics,
        limitations,
        graph=graph,
        provider=provider,
        allow_external=external,
    )
    document = {
        "schema_version": 1,
        "kind": "run-diagnosis",
        "generated_at": _utc_now(),
        "run_id": run_id,
        "data_mode": data_mode,
        "provider": {
            "configured": provider is not None,
            "external_enabled": external,
            "provenance": diagnosis.provenance,
        },
        "diagnosis": diagnosis.to_dict(),
    }
    if include_llm:
        document["llm_diagnosis"] = _llm_diagnosis_view(
            app,
            run_id,
            report=report,
            events=events,
            graph=graph,
            limitations=limitations,
        )
    return document


def _llm_diagnosis_view(
    app: FastAPI,
    run_id: str,
    *,
    report: c.Report,
    events: list[c.Event],
    graph: dict[str, Any],
    limitations: list[str],
) -> dict[str, Any]:
    """Return the optional DeepSeek envelope; the rule-based result is separate.

    The LLM is read-only and opt-in.  A stored artifact is reused while its
    recorded event hash matches the current run; otherwise exactly one bounded
    analysis is attempted and stored next to the run.  Failures degrade to
    ``llm_unavailable`` and never raise or alter the rule-based diagnosis.
    """
    state = getattr(app.state, "llm_diagnostics", None)
    if state is None or not state.enabled:
        return llm_diag.disabled_view(
            None if state is None else state.reason
        )
    manager: RunManager = app.state.manager
    try:
        paths = orchestrator.RunPaths.existing(manager.runs_root, run_id)
    except OrchestratorError:
        return llm_diag.disabled_view("the run directory is not available")
    artifact_path = paths.file(llm_diag.ARTIFACT_NAME)
    try:
        current_sha = str((manager.get_run(run_id).get("events") or {}).get("sha256") or "")
    except OrchestratorError:
        current_sha = ""
    lock = getattr(app.state, "llm_lock", None)
    if lock is None:  # pragma: no cover - create_app always installs one
        lock = threading.Lock()
    with lock:
        stored = llm_diag.load_artifact(artifact_path, run_id=run_id)
        if stored is not None:
            stored_sha = str(stored.get("events_sha256") or "")
            if not current_sha or not stored_sha or stored_sha == current_sha:
                return llm_diag.public_view(
                    stored,
                    artifact_sha256=llm_diag.artifact_sha256(artifact_path),
                )
        try:
            artifact = llm_diag.analyse_run(
                _report_document(report),
                _event_mappings(events),
                graph=graph,
                limitations=limitations,
                client=state.client,
                root=app.state.root,
                events_sha256=current_sha or None,
            )
        except llm_diag.LlmDiagnosisError as exc:
            return llm_diag.failure_view(exc)
        except Exception as exc:  # noqa: BLE001 - never escalate a provider fault
            return llm_diag.failure_view(
                llm_diag.LlmDiagnosisError(
                    "internal_error", f"{type(exc).__name__}: {exc}"
                )
            )
        digest = llm_diag.store_artifact(paths.directory, artifact)
        return llm_diag.public_view(artifact, artifact_sha256=digest)


def _integrity_document(
    manager: RunManager, run_id: str, view: dict[str, Any]
) -> dict[str, Any]:
    events, raw, parse_errors = _parse_stored_events(manager, run_id)
    report, report_sha = _load_report(manager, run_id)
    recorded = dict(view.get("events") or {})
    raw_sha = hashlib.sha256(raw).hexdigest() if raw else None
    recorded_sha = recorded.get("sha256")
    hash_matches = (
        None
        if not recorded_sha or raw_sha is None
        else str(recorded_sha) == raw_sha
    )
    state = str(view.get("state") or "")
    terminal = state in _TERMINAL_STATES

    grouped: dict[tuple[str, int], list[int]] = defaultdict(list)
    for event in events:
        grouped[(event.source_id.value, int(event.generation))].append(int(event.seq))
    gaps: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    missing_total = 0
    duplicate_total = 0
    for (source, generation), seqs in sorted(grouped.items()):
        unique = sorted(set(seqs))
        ranges: list[dict[str, int]] = []
        if unique and unique[0] > 1:
            ranges.append({"start": 1, "end": unique[0] - 1, "count": unique[0] - 1})
        for before, after in zip(unique, unique[1:]):
            if after > before + 1:
                ranges.append(
                    {"start": before + 1, "end": after - 1, "count": after - before - 1}
                )
        if ranges:
            count = sum(item["count"] for item in ranges)
            missing_total += count
            gaps.append(
                {
                    "source_id": source,
                    "generation": generation,
                    "missing_ranges": ranges[:50],
                    "missing_count": count,
                    "truncated_ranges": len(ranges) > 50,
                }
            )
        seen: set[int] = set()
        repeated: list[int] = []
        for seq in seqs:
            if seq in seen and seq not in repeated:
                repeated.append(seq)
            seen.add(seq)
        if repeated:
            duplicate_total += len(seqs) - len(unique)
            duplicates.append(
                {
                    "source_id": source,
                    "generation": generation,
                    "seqs": repeated[:50],
                    "duplicate_count": len(seqs) - len(unique),
                    "truncated_list": len(repeated) > 50,
                }
            )
        sources.append(
            {
                "source_id": source,
                "generation": generation,
                "count": len(seqs),
                "first_seq": unique[0] if unique else None,
                "last_seq": unique[-1] if unique else None,
            }
        )

    notifications: list[dict[str, Any]] = []
    summary_total = 0
    end_status: str | None = None
    run_start_count = 0
    run_end_count = 0
    boot_ids: set[str] = set()
    for event in events:
        boot_ids.add(event.target_boot_id)
        if event.kind == "RUN_START":
            run_start_count += 1
        elif event.kind == "RUN_END":
            run_end_count += 1
            end_status = event.data.status.value
            for summary in event.data.source_summaries:
                summary_total += int(summary.dropped)
        elif event.kind == "TELEMETRY_DROPPED":
            notifications.append(
                {
                    "event_id": event.event_id,
                    "source_id": event.data.source.value,
                    "count": int(event.data.count),
                    "reason": event.data.reason,
                }
            )
    notification_total = sum(item["count"] for item in notifications)
    dropped_total = max(notification_total, summary_total)
    by_source: dict[str, int] = defaultdict(int)
    for item in notifications:
        by_source[item["source_id"]] += item["count"]
    dropped_sources = [
        {"source_id": source, "count": count}
        for source, count in sorted(by_source.items())
    ]

    warnings: list[dict[str, str]] = []
    if parse_errors:
        warnings.append(
            {
                "code": "EVENT_PARSE_ERROR",
                "message": f"{len(parse_errors)} event line(s) could not be parsed",
            }
        )
    if not events and not parse_errors:
        warnings.append(
            {"code": "EVENTS_MISSING", "message": "no stored events are available"}
        )
    if run_start_count == 0:
        warnings.append(
            {"code": "MISSING_RUN_START", "message": "no RUN_START event"}
        )
    if run_start_count > 1:
        warnings.append(
            {"code": "DUPLICATE_RUN_START", "message": "more than one RUN_START event"}
        )
    if run_end_count == 0:
        warnings.append({"code": "MISSING_RUN_END", "message": "no RUN_END event"})
    if run_end_count > 1:
        warnings.append(
            {"code": "DUPLICATE_RUN_END", "message": "more than one RUN_END event"}
        )
    if end_status is not None and end_status != "COMPLETED":
        warnings.append(
            {
                "code": "RUN_NOT_COMPLETED",
                "message": f"RUN_END.status is {end_status}",
            }
        )
    if len(boot_ids) > 1:
        warnings.append(
            {
                "code": "MIXED_BOOT_ID",
                "message": "events reference more than one target boot id",
            }
        )
    if gaps:
        warnings.append(
            {
                "code": "SEQ_GAP",
                "message": f"{missing_total} missing sequence number(s)",
            }
        )
    if duplicates:
        warnings.append(
            {
                "code": "SEQ_DUPLICATE",
                "message": f"{duplicate_total} duplicate sequence number(s)",
            }
        )
    if dropped_total:
        warnings.append(
            {
                "code": "DROPPED_RECORDS",
                "message": f"{dropped_total} telemetry record(s) reported dropped",
            }
        )
    if hash_matches is False:
        warnings.append(
            {
                "code": "EVENT_HASH_MISMATCH",
                "message": "events.ndjson SHA-256 differs from run metadata",
            }
        )
    if not terminal:
        warnings.append(
            {
                "code": "RUN_NOT_TERMINAL",
                "message": f"run state is {state or 'UNKNOWN'}",
            }
        )
    if report is not None and report.verdict is c.Verdict.INVALID:
        warnings.append(
            {"code": "REPORT_INVALID", "message": "host report verdict is INVALID"}
        )
    if report is None and terminal:
        warnings.append(
            {
                "code": "REPORT_UNAVAILABLE",
                "message": "the host report is not available",
            }
        )
    report_sha_matches = None
    if report_sha is not None:
        recorded_report_sha = (view.get("report") or {}).get("sha256")
        if recorded_report_sha:
            report_sha_matches = str(recorded_report_sha) == report_sha

    truncated = (
        bool(parse_errors)
        or run_end_count == 0
        or (end_status is not None and end_status != "COMPLETED")
        or bool(raw and not raw.endswith(b"\n"))
    )
    incomplete = bool(
        parse_errors
        or not events
        or truncated
        or gaps
        or duplicates
        or dropped_total
        or len(boot_ids) > 1
        or hash_matches is False
        or not terminal
        or (report is not None and report.verdict is c.Verdict.INVALID)
    )
    data_mode = str(view.get("data_mode") or "replay")
    return {
        "schema_version": 1,
        "kind": "run-integrity",
        "generated_at": _utc_now(),
        "run_id": run_id,
        "data_mode": data_mode,
        "live": data_mode == "live",
        "verification_scope": "LIVE_QNX" if data_mode == "live" else "REPLAY",
        "status": "INCOMPLETE" if incomplete else "COMPLETE",
        "complete": not incomplete,
        "verifier": {
            "name": "resiliencelab.evidence",
            "host_version": __version__,
            "report_schema_version": 1,
            "event_schema_version": 1,
        },
        "run": {
            "state": state,
            "verdict": view.get("verdict"),
            "terminal": terminal,
            "finished_at": view.get("finished_at"),
        },
        "events": {
            "count": len(events),
            "recorded_count": recorded.get("count"),
            "bytes": len(raw),
            "recorded_bytes": recorded.get("bytes"),
            "sha256": raw_sha,
            "recorded_sha256": recorded_sha,
            "sha256_matches": hash_matches,
            "path": "events.ndjson",
        },
        "sequence": {
            "gaps": gaps,
            "gap_count": len(gaps),
            "missing_total": missing_total,
            "duplicates": duplicates,
            "duplicate_total": duplicate_total,
            "sources": sources,
        },
        "dropped_records": {
            "total": dropped_total,
            "notification_total": notification_total,
            "source_summary_total": summary_total,
            "notifications": notifications,
            "sources": dropped_sources,
        },
        "truncated": truncated,
        "incomplete": incomplete,
        "warnings": warnings,
        "parse_errors": parse_errors[:20],
        "report": {
            "available": report is not None,
            "state": report.state.value if report is not None else None,
            "verdict": report.verdict.value if report is not None else None,
            "sha256": report_sha,
            "sha256_matches": report_sha_matches,
        },
    }


def _capabilities(
    manager: RunManager,
    root: Path,
    *,
    provider: Any | None,
    external_enabled: bool,
    llm: llm_diag.LlmState | None = None,
) -> dict[str, Any]:
    loaded = list(manager.scenarios.list())
    data_mode = str(getattr(manager.backend, "data_mode", "unknown"))

    def optional_experiment(
        capability_id: str,
        label: str,
        fault_type: c.FaultType,
    ) -> dict[str, Any]:
        matches = [
            item
            for item in loaded
            if item.experiment.fault is not None
            and item.experiment.fault.type == fault_type
        ]
        present = [
            item.source_path
            for item in matches
            if (root / item.source_path).is_file()
        ]
        if not matches:
            return {
                "id": capability_id,
                "label": label,
                "status": "disabled",
                "reason": (
                    f"no scenario with a {fault_type.value} fault is in the "
                    "orchestrator allowlist; the experiment file is absent or "
                    "not registered"
                ),
                "experiments": [],
                "scenario_ids": [],
            }
        if not present:
            return {
                "id": capability_id,
                "label": label,
                "status": "disabled",
                "reason": (
                    "the orchestrator allowlist references this experiment but "
                    "its file is missing under experiments/"
                ),
                "experiments": [],
                "scenario_ids": [item.scenario_id for item in matches],
            }
        return {
            "id": capability_id,
            "label": label,
            "status": "enabled",
            "reason": (
                "the allowlisted experiment file is present and uses the "
                f"{fault_type.value} fault"
            ),
            "experiments": present,
            "scenario_ids": sorted(item.scenario_id for item in matches),
        }

    llm_enabled = bool(llm is not None and llm.enabled)
    ai_status = (
        "enabled"
        if (provider is not None and external_enabled) or llm_enabled
        else "disabled"
    )
    if llm_enabled:
        ai_reason = (
            "opt-in DeepSeek LLM diagnostics are enabled; output is advisory, "
            "citations are validated and the rule-based diagnosis remains "
            "authoritative"
        )
    elif provider is not None and external_enabled:
        ai_reason = (
            "an explicit external diagnosis provider is enabled for this host process"
        )
    else:
        ai_reason = (
            "no external diagnosis provider is configured; diagnoses are rule_based "
            "and never call out"
        )
    llm_status = {
        "enabled": llm_enabled,
        "provider": "deepseek",
        "reason": (
            "RL_LLM_DIAGNOSTICS is enabled and RL_DEEPSEEK_API_KEY is present"
            if llm_enabled
            else (
                llm.reason
                if llm is not None and llm.reason
                else "LLM diagnostics are opt-in and off by default"
            )
        ),
    }
    ham_reason = ham.capability_reason()
    feature_entries = [
        {
            "id": "kernel_trace",
            "label": "Kernel trace",
            "status": "supported",
            "reason": (
                "optional kernel tracing is supported with an operator-granted "
                "PROCMGR_AID_TRACE launch; it requires an operator-granted ability "
                "and is not part of the default matrix. Live evidence: "
                "artifacts/baseline/p0-g3/20261206T172625Z-e86f15ec/"
                "p1-03-trace-live.json"
            ),
            "detail": (
                "A bounded 75 s tracelogger capture was taken during a protected "
                "C02 run by a uid-1000 child launched with only PROCMGR_AID_TRACE; "
                "the runner account alone is denied. Application event logs are "
                "not kernel traces."
            ),
        },
        {
            "id": "ham",
            "label": "HAM recovery backend",
            "status": "supported",
            "reason": ham_reason,
        },
        optional_experiment(
            "cpu_load", "CPU load experiment", c.FaultType.CPU_LOAD
        ),
        optional_experiment(
            "sensor_fault", "Sensor fault experiment", c.FaultType.SENSOR_FAULT
        ),
        {
            "id": "ai_llm",
            "label": "AI/LLM diagnosis",
            "status": ai_status,
            "reason": ai_reason,
        },
        {
            "id": "resource_manager",
            "label": "Resource manager device (P2-02)",
            "status": "supported",
            "reason": (
                "optional native resource manager is supported with an "
                "operator-granted PROCMGR_AID_PATHSPACE launch; it requires an "
                "operator-granted ability and is not part of the default matrix. "
                "Live evidence: artifacts/baseline/p0-g3/"
                "20261206T172625Z-e86f15ec/p2-02-resmgr-live.json"
            ),
            "detail": (
                "A real /dev/resiliencelab/sensor0 character-device node and a "
                "600-mode control node were attached and verified by an ordinary "
                "client with read, devctl query and self-expiring faults; the "
                "program is not in the default build, release or frozen v1 stream."
            ),
        },
        {
            "id": "multi_target",
            "label": "Multi-target execution",
            "status": "disabled",
            "reason": (
                "the orchestrator owns one target and one experiment at a time; "
                "multi-VM targets are not implemented"
            ),
        },
    ]
    return {
        "schema_version": 1,
        "generated_at": _utc_now(),
        "data_mode": data_mode,
        "live": data_mode == "live",
        "capabilities": feature_entries,
        "recovery": {
            "active": ham.default_backend(),
            "backends": [
                {
                    "id": "supervisor",
                    "label": "Supervisor",
                    "status": "enabled",
                    "active": True,
                    "reason": "the active local recovery backend for registered experiments",
                },
                {
                    "id": "ham",
                    "label": "HAM",
                    "status": "supported",
                    "active": False,
                    "reason": ham_reason,
                },
            ],
        },
        "diagnosis": {
            "provider": (
                "external"
                if provider is not None and external_enabled
                else "rule_based"
            ),
            "external_enabled": bool(provider is not None and external_enabled),
            "llm": llm_status,
        },
    }


def _batch_directory(root: Path, configured: Path | None) -> Path:
    value = configured or Path(os.environ.get(_BATCHES_ENV, "artifacts/batches"))
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def _batch_documents(directory: Path) -> tuple[list[tuple[Path, dict[str, Any]]], list[dict[str, str]]]:
    valid: list[tuple[Path, dict[str, Any]]] = []
    invalid: list[dict[str, str]] = []
    if not directory.is_dir():
        return valid, invalid
    for path in sorted(directory.iterdir(), key=lambda item: item.name):
        if not path.is_file() or path.suffix.lower() != ".json":
            continue
        try:
            document = batch.load_batch_result(path)
        except batch.BatchError as exc:
            invalid.append({"file": path.name, "reason": str(exc)[:240]})
            continue
        valid.append((path, document))
    return valid, invalid


def _batch_summary(path: Path, document: dict[str, Any]) -> dict[str, Any]:
    baseline = document.get("baseline")
    return {
        "batch_id": document.get("batch_id"),
        "file": path.name,
        "kind": document.get("kind"),
        "schema_version": document.get("schema_version"),
        "suite": (document.get("suite") or {}).get("name"),
        "started_at": document.get("started_at"),
        "finished_at": document.get("finished_at"),
        "data_mode": document.get("data_mode"),
        "verification_scope": document.get("verification_scope"),
        "host_only": document.get("host_only"),
        "cancelled": document.get("cancelled"),
        "exit_code": document.get("exit_code"),
        "summary": document.get("summary"),
        "baseline": (
            {
                "comparable": baseline.get("comparable"),
                "reason": baseline.get("reason"),
            }
            if isinstance(baseline, dict)
            else None
        ),
    }


def _validate_batch_id(value: str) -> str:
    try:
        parsed = uuid_module.UUID(value)
    except ValueError:
        raise InvalidRequest("batch id must be a UUID") from None
    if str(parsed) != value:
        raise InvalidRequest("batch id must be a canonical UUID")
    return value


def _md(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value).replace("\r", " ").replace("\n", " ")
    return text.replace("|", "\\|")


def _export_markdown(document: dict[str, Any]) -> str:
    provenance = document["provenance"]
    report = document["report"]
    integrity = document["integrity"]
    diagnosis = document["diagnosis"]["diagnosis"]
    graph = document["causality"]["graph"]
    lines = [
        "# ResilienceLab experiment report",
        "",
        f"- Run: `{document['run_id']}`",
        f"- Provenance: **{', '.join(provenance['labels'])}** "
        f"(data_mode={provenance['data_mode']}, "
        f"scope={provenance['verification_scope']})",
        f"- Generated: {document['generated_at']}",
        f"- Verdict: **{report['verdict']}**; state {report['state']}; "
        f"mode {report['mode']}",
        f"- Config hash: `{report['config_hash']}`",
        "",
        "## Metrics",
        "",
        "| metric | value |",
        "| --- | --- |",
    ]
    for name, value in report["metrics"].items():
        lines.append(f"| {_md(name)} | {_md(value)} |")
    lines.extend(["", "## Assertions", "", "| metric | op | expected | actual | status |", "| --- | --- | --- | --- | --- |"])
    for item in report["assertions"]:
        lines.append(
            f"| {_md(item['metric'])} | {_md(item['op'])} | "
            f"{_md(item['expected'])} | {_md(item['actual'])} | {_md(item['status'])} |"
        )
    lines.extend(
        [
            "",
            "## Data integrity",
            "",
            f"- Status: **{integrity['status']}**",
            f"- Data mode: {integrity['data_mode']}",
            f"- Verifier: {integrity['verifier']['name']} "
            f"host {integrity['verifier']['host_version']} "
            f"(report schema {integrity['verifier']['report_schema_version']})",
            f"- Events: {integrity['events']['count']} "
            f"(recorded {integrity['events']['recorded_count']}); "
            f"truncated={str(integrity['truncated']).lower()}",
            f"- Sequence gaps: {integrity['sequence']['missing_total']} missing, "
            f"{integrity['sequence']['duplicate_total']} duplicate",
            f"- Dropped records: {integrity['dropped_records']['total']}",
        ]
    )
    if integrity["warnings"]:
        lines.append("")
        lines.extend(f"- WARNING {item['code']}: {item['message']}" for item in integrity["warnings"])
    lines.extend(
        [
            "",
            "## Fault dependency graph",
            "",
            f"- Integrity: {graph['integrity']}; nodes {graph['summary']['node_count']}; "
            f"edges {graph['summary']['edge_count']}; warnings {graph['summary']['warning_count']}",
            "",
            "| source | target | relation | basis | confidence | evidence |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    )
    for edge in graph["edges"]:
        evidence = ", ".join(item["event_id"] for item in edge["evidence"]) or "—"
        lines.append(
            f"| {_md(edge['source'])} | {_md(edge['target'])} | "
            f"{_md(edge['relation'])} | {_md(edge['basis'])} | "
            f"{_md(edge['confidence'])} | {_md(evidence)} |"
        )
    lines.extend(
        [
            "",
            "## Diagnosis",
            "",
            f"- Provenance: **{diagnosis['provenance']}**",
            f"- Confidence: {diagnosis['confidence']['level']} "
            f"({diagnosis['confidence']['score']})",
            f"- Probable root cause: {diagnosis['probable_root_cause']}",
            f"- Recovery: {diagnosis['recovery_explanation']}",
        ]
    )
    if diagnosis["supporting_evidence"]:
        lines.append("")
        lines.extend(
            f"- evidence `{item.get('event_id')}` ({item.get('kind')})"
            for item in diagnosis["supporting_evidence"]
        )
    if diagnosis["uncertainty"]:
        lines.append("")
        lines.extend(f"- uncertainty: {item}" for item in diagnosis["uncertainty"])
    if diagnosis["recommended_actions"]:
        lines.append("")
        lines.extend(f"- action: {item}" for item in diagnosis["recommended_actions"])
    lines.extend(
        [
            "",
            "---",
            "Generated by ResilienceLab from the stored host report, integrity "
            "check, event graph and advisory diagnosis. The browser does not "
            "compute a verdict.",
            "",
        ]
    )
    return "\n".join(lines)


def create_app(
    root: Path | None = None,
    *,
    backend: Any | None = None,
    manager: RunManager | None = None,
    scenarios: orchestrator.ScenarioRepository | None = None,
    batches_dir: Path | None = None,
    diagnosis_provider: Any | None = None,
    allow_external_diagnosis: bool = False,
    llm_diagnostics: bool | None = None,
    llm_client: Any | None = None,
) -> FastAPI:
    """Create the FastAPI app around one orchestrator manager.

    ``backend`` is injected by host tests with a replay/fixture link.  With
    neither argument, the live pinned SSH backend is loaded lazily.
    """
    base = (
        Path(root).resolve()
        if root is not None
        else (
            manager.root
            if manager is not None
            else Path(__file__).resolve().parents[2].resolve()
        )
    )
    if manager is None:
        if backend is None:
            from .live import default_backend

            backend = default_backend(base)
        manager = RunManager(base, backend, scenarios=scenarios)

    app = FastAPI(
        title="ResilienceLab host API",
        version=__version__,
        description=(
            "Local-only orchestration API for live QNX resilience runs. "
            "Verdicts are computed on the host from validated v1 events; "
            "the browser never owns a verdict."
        ),
    )
    app.state.manager = manager
    app.state.root = base
    app.state.batches_dir = _batch_directory(base, batches_dir)
    app.state.diagnosis_provider = diagnosis_provider
    app.state.allow_external_diagnosis = bool(allow_external_diagnosis)
    app.state.llm_diagnostics = llm_diag.resolve_state(
        base, enabled=llm_diagnostics, client=llm_client
    )
    app.state.llm_lock = threading.Lock()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Last-Event-ID"],
    )

    @app.exception_handler(OrchestratorError)
    async def _orchestrator_error(_request: Request, exc: OrchestratorError) -> JSONResponse:
        return _error_response(
            exc.status_code, exc.code, str(exc), exc.retryable
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return _error_response(400, "INVALID_REQUEST", "request validation failed", False)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _ERROR_CODES.get(exc.status_code, "HTTP_ERROR")
        return _error_response(
            exc.status_code,
            code,
            str(exc.detail) if exc.detail else code,
            exc.status_code in {409, 503},
        )

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, _exc: Exception) -> JSONResponse:
        return _error_response(
            500, "INTERNAL_ERROR", "internal host error", False
        )

    @app.get("/api/v1/health")
    def health() -> JSONResponse:
        """Host, target and data-mode status; never returns credentials."""
        target = manager.probe_target()
        return _json(
            {
                "host": "resiliencelab",
                "version": __version__,
                "data_mode": manager.backend.data_mode,
                "target": target,
                "capabilities": [
                    "events",
                    "single_run",
                    "token_auth",
                    "comparisons",
                    "replay",
                    "sse",
                ],
                "scenarios": len(manager.scenarios.list()),
            }
        )

    @app.get("/api/v1/scenarios")
    def scenarios() -> JSONResponse:
        """Return the fixed allowlisted scenarios and schema version."""
        return _json(
            {
                "schema_version": 1,
                "scenarios": [item.to_dict() for item in manager.scenarios.list()],
            }
        )

    @app.post("/api/v1/runs", status_code=202)
    def create_run(request: RunRequest) -> JSONResponse:
        """Queue one run; 400 invalid, 409 busy, 503 target unavailable."""
        resolved = _resolve(
            manager.scenarios, request.scenario_id, request.config, request.mode
        )
        session = manager.start_run(resolved)
        return JSONResponse(
            status_code=202,
            content={
                "run_id": session.run_id,
                "state": session.state.value,
                "data_mode": session.data_mode,
                "scenario_id": session.scenario_id,
                "config_hash": orchestrator.c.config_hash(session.experiment),
                "links": {
                    "self": f"/api/v1/runs/{session.run_id}",
                    "events": f"/api/v1/runs/{session.run_id}/events",
                    "stream": f"/api/v1/runs/{session.run_id}/stream",
                    "report": f"/api/v1/runs/{session.run_id}/report",
                },
            },
        )

    @app.get("/api/v1/runs")
    def list_runs(
        limit: int = Query(default=50, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
    ) -> JSONResponse:
        """List stored runs newest first."""
        rows = manager.list_runs(limit=limit, offset=offset)
        return _json({"runs": rows, "limit": limit, "offset": offset})

    @app.get("/api/v1/runs/{run_id}")
    def get_run(run_id: str) -> JSONResponse:
        """Return one run with state, verdict and data mode."""
        return _json(manager.get_run(run_id))

    @app.post("/api/v1/runs/{run_id}/stop")
    def stop_run(run_id: str) -> JSONResponse:
        """Request cancellation; repeated calls are idempotent."""
        return _json(manager.request_stop(run_id))

    @app.get("/api/v1/runs/{run_id}/events")
    def get_events(
        run_id: str,
        cursor: int = Query(default=0, ge=0),
        limit: int = Query(default=200, ge=1, le=500),
    ) -> JSONResponse:
        """Return a cursor slice of real events and the next cursor."""
        events, next_cursor, has_more = manager.events_slice(
            run_id, cursor=cursor, limit=limit
        )
        return _json(
            {
                "run_id": run_id,
                "events": events,
                "next_cursor": next_cursor,
                "has_more": has_more,
            }
        )

    @app.get("/api/v1/runs/{run_id}/stream")
    def stream_run(run_id: str, request: Request) -> StreamingResponse:
        """Server-Sent Events with Last-Event-ID resume over real events."""
        orchestrator.validate_run_id(run_id)
        cursor = _event_id(request)
        manager.get_run(run_id)  # validate existence before the stream starts

        async def generate() -> AsyncIterator[bytes]:
            position = cursor
            last_state: str | None = None
            while True:
                view = manager.get_run(run_id)
                state = str(view.get("state"))
                events, next_cursor, has_more = manager.events_slice(
                    run_id, cursor=position, limit=500
                )
                for item in events:
                    yield (
                        f"id: {item['cursor']}\n"
                        "event: run_event\n"
                        f"data: {_sse(item['event'])}\n\n"
                    ).encode("utf-8")
                position = next_cursor
                if state != last_state:
                    yield (
                        "event: state\n"
                        f"data: {_sse({'run_id': run_id, 'state': state, 'verdict': view.get('verdict')})}\n\n"
                    ).encode("utf-8")
                    last_state = state
                if state in orchestrator.c.TERMINAL_STATES and not has_more:
                    yield (
                        "event: end\n"
                        f"data: {_sse({'run_id': run_id, 'state': state, 'verdict': view.get('verdict')})}\n\n"
                    ).encode("utf-8")
                    return
                if has_more:
                    continue
                await asyncio.sleep(0.15)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/v1/runs/{run_id}/report")
    def get_report(
        run_id: str,
        format_name: Literal["json", "html"] = Query(default="json", alias="format"),
    ) -> Response:
        """Serve the host-computed report; the browser cannot recompute it."""
        view = manager.get_run(run_id)
        if not view.get("report", {}).get("available"):
            raise _ReportNotReady("report is not available for this run")
        path, media = manager.report_file(run_id, format_name)
        return Response(
            content=path.read_bytes(),
            media_type=media,
            headers={
                "Content-Disposition": (
                    f'attachment; filename="report-{run_id}.{format_name}"'
                )
            },
        )

    @app.get("/api/v1/capabilities")
    def get_capabilities() -> JSONResponse:
        """List optional features with an honest status and reason."""
        return _json(
            _capabilities(
                manager,
                manager.root,
                provider=getattr(app.state, "diagnosis_provider", None),
                external_enabled=bool(
                    getattr(app.state, "diagnosis_provider", None) is not None
                    and getattr(app.state, "allow_external_diagnosis", False)
                ),
                llm=getattr(app.state, "llm_diagnostics", None),
            )
        )

    @app.get("/api/v1/benchmarks/p1-07-overhead")
    def get_overhead_benchmark() -> JSONResponse:
        """Serve the recorded P1-07 summary; the receipt path is fixed."""
        try:
            return _json(benchmarks.load_overhead_summary(manager.root))
        except benchmarks.BenchmarkError as exc:
            raise _BenchmarkUnavailable(str(exc)) from None

    @app.get("/api/v1/runs/{run_id}/causality")
    def get_causality(run_id: str) -> JSONResponse:
        """Build the deterministic dependency graph from stored evidence."""
        view = _run_view(manager, run_id)
        events, raw, _ = _require_events(manager, run_id)
        report, report_sha = _load_report(manager, run_id)
        graph = _graph_document(view, events, report) if report else None
        if graph is None:
            try:
                graph = causality.build_graph(
                    events, None, run_id=view["run_id"]
                ).to_dict()
            except causality.CausalGraphError as exc:
                raise _EvidenceInvalid(str(exc)) from None
        return _json(
            {
                "schema_version": 1,
                "kind": "run-causality",
                "generated_at": _utc_now(),
                "run_id": run_id,
                "data_mode": view.get("data_mode"),
                "provenance": _provenance(view),
                "report": {
                    "available": report is not None,
                    "sha256": report_sha,
                },
                "events": {"count": len(events), "bytes": len(raw)},
                "graph": graph,
            }
        )

    @app.get("/api/v1/runs/{run_id}/diagnosis")
    def get_diagnosis(run_id: str) -> JSONResponse:
        """Return one advisory diagnosis; rule_based unless explicitly enabled."""
        view, events, _, report, report_sha = _analysis_context(manager, run_id)
        graph = _graph_document(view, events, report)
        document = _diagnosis_document(
            view, app, run_id, report=report, events=events, graph=graph
        )
        document["report"] = {"available": True, "sha256": report_sha}
        return _json(document)

    @app.get("/api/v1/runs/{run_id}/integrity")
    def get_integrity(run_id: str) -> JSONResponse:
        """Report sequence gaps, drops, truncation and verifier identity."""
        view = _run_view(manager, run_id)
        return _json(_integrity_document(manager, run_id, view))

    @app.get("/api/v1/runs/{run_id}/report/export")
    def export_report(
        run_id: str,
        format_name: Literal["json", "markdown"] = Query(
            default="json", alias="format"
        ),
    ) -> Response:
        """Download a provenance-labelled report bundle built from stored data."""
        view, events, _, report, report_sha = _analysis_context(manager, run_id)
        graph = _graph_document(view, events, report)
        diagnosis = _diagnosis_document(
            view,
            app,
            run_id,
            report=report,
            events=events,
            graph=graph,
            include_llm=False,
        )
        integrity = _integrity_document(manager, run_id, view)
        document = {
            "schema_version": 1,
            "kind": "resilience-experiment-report",
            "generated_at": _utc_now(),
            "run_id": run_id,
            "provenance": {
                **_provenance(view),
                "report_sha256": report_sha,
                "graph_schema_version": 1,
                "integrity_schema_version": 1,
                "diagnosis_schema_version": 1,
            },
            "report": _report_document(report),
            "integrity": integrity,
            "causality": {
                "schema_version": 1,
                "run_id": run_id,
                "data_mode": view.get("data_mode"),
                "graph": graph,
            },
            "diagnosis": diagnosis,
        }
        if format_name == "json":
            content = _canonical_json_bytes(document)
            media = "application/json"
            extension = "json"
        else:
            content = _export_markdown(document).encode("utf-8")
            media = "text/markdown"
            extension = "md"
        return Response(
            content=content,
            media_type=media,
            headers={
                "Content-Disposition": (
                    f'attachment; filename="experiment-report-{run_id}.{extension}"'
                )
            },
        )

    @app.get("/api/v1/batches")
    def list_batches() -> JSONResponse:
        """List validated batch result documents from the configured directory."""
        directory: Path = app.state.batches_dir
        valid, invalid = _batch_documents(directory)
        rows = [_batch_summary(path, document) for path, document in valid]
        rows.sort(
            key=lambda item: (str(item.get("started_at") or ""), str(item.get("batch_id") or "")),
            reverse=True,
        )
        return _json(
            {
                "schema_version": 1,
                "directory": _relative(manager.root, directory),
                "count": len(rows),
                "batches": rows,
                "invalid": invalid,
            }
        )

    @app.get("/api/v1/batches/{batch_id}")
    def get_batch(batch_id: str) -> JSONResponse:
        """Return one batch result document by its batch id."""
        identifier = _validate_batch_id(batch_id)
        directory: Path = app.state.batches_dir
        valid, _ = _batch_documents(directory)
        for path, document in valid:
            if str(document.get("batch_id")) == identifier:
                payload = dict(document)
                payload["file"] = path.name
                return _json(payload)
        raise orchestrator.RunNotFound(f"batch {identifier} was not found")

    @app.post("/api/v1/comparisons", status_code=202)
    def create_comparison(request: ComparisonRequest) -> JSONResponse:
        """Queue a protected/unprotected comparison on the single VM."""
        if request.run_ids is not None:
            if request.scenario_id is not None or request.config is not None:
                raise InvalidRequest(
                    "run_ids cannot be combined with scenario_id or config"
                )
            if request.rounds != 1:
                raise InvalidRequest("stored-run comparisons require rounds=1")
            job = manager.start_comparison_existing(request.run_ids)
            return JSONResponse(
                status_code=202,
                content={
                    "comparison_id": job.comparison_id,
                    "state": job.state,
                    "rounds": job.rounds,
                    "run_ids": list(job.run_ids),
                },
            )
        resolved = _resolve(
            manager.scenarios, request.scenario_id, request.config, None
        )
        job = manager.start_comparison(resolved, rounds=request.rounds)
        return JSONResponse(
            status_code=202,
            content={
                "comparison_id": job.comparison_id,
                "state": job.state,
                "rounds": job.rounds,
                "scenario_id": job.resolved.scenario.scenario_id,
            },
        )

    @app.get("/api/v1/comparisons/{comparison_id}")
    def get_comparison(comparison_id: str) -> JSONResponse:
        """Return comparison progress, per-round raw values and medians."""
        try:
            uuid_module.UUID(comparison_id)
        except ValueError:
            raise InvalidRequest("comparison id must be a UUID") from None
        return _json(manager.get_comparison(comparison_id))

    return app


class _ReportNotReady(OrchestratorError):
    code = "REPORT_NOT_READY"
    status_code = 409
    retryable = True


class _BenchmarkUnavailable(OrchestratorError):
    code = "BENCHMARK_UNAVAILABLE"
    status_code = 404
    retryable = False


def _schema_app() -> FastAPI:
    root = Path(__file__).resolve().parents[2]
    manager = RunManager(
        root,
        UnavailableBackend("openapi-schema"),
        db_path=":memory:",
    )
    return create_app(manager=manager)


def openapi_text() -> str:
    """Return the canonical OpenAPI document committed as ``docs/openapi.json``."""
    return (
        json.dumps(
            _schema_app().openapi(),
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n"
    )