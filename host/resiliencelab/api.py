"""FastAPI REST/SSE surface for ResilienceLab (frozen v1 §4.4).

The API is a thin view over :class:`orchestrator.RunManager`: it never
computes a verdict, never accepts a target URL/path/command/PID, and binds to
localhost only.  Every error response uses the frozen body
``{"error": {"code", "message", "retryable"}}``.
"""

from __future__ import annotations

import asyncio
import json
import uuid as uuid_module
from pathlib import Path
from typing import Any, AsyncIterator, Literal

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, orchestrator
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
    raw = request.headers.get("last-event-id")
    if raw is None:
        raw = request.query_params.get("last_event_id")
    if raw is None or raw == "":
        return 0
    try:
        value = int(raw)
    except ValueError:
        raise InvalidRequest("Last-Event-ID must be a non-negative integer") from None
    if value < 0:
        raise InvalidRequest("Last-Event-ID must be a non-negative integer")
    return value


def create_app(
    root: Path | None = None,
    *,
    backend: Any | None = None,
    manager: RunManager | None = None,
    scenarios: orchestrator.ScenarioRepository | None = None,
) -> FastAPI:
    """Create the FastAPI app around one orchestrator manager.

    ``backend`` is injected by host tests with a replay/fixture link.  With
    neither argument, the live pinned SSH backend is loaded lazily.
    """
    base = Path(root or Path(__file__).resolve().parents[2]).resolve()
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
                events, next_cursor, has_more = manager.events_slice(
                    run_id, cursor=position, limit=500
                )
                for item in events:
                    yield (
                        f"id: {item['cursor']}\n"
                        "event: run_event\n"
                        f"data: {_sse(item['event'])}\n\n"
                    ).encode("utf-8")
                    position = item["cursor"] + 1
                view = manager.get_run(run_id)
                state = str(view.get("state"))
                if state != last_state:
                    yield (
                        "event: state\n"
                        f"data: {_sse({'run_id': run_id, 'state': state, 'verdict': view.get('verdict')})}\n\n"
                    ).encode("utf-8")
                    last_state = state
                if view.get("stop_requested") and state in orchestrator.c.TERMINAL_STATES:
                    yield (
                        "event: end\n"
                        f"data: {_sse({'run_id': run_id, 'state': state, 'verdict': view.get('verdict')})}\n\n"
                    ).encode("utf-8")
                    return
                if state in orchestrator.c.TERMINAL_STATES and not has_more:
                    yield (
                        "event: end\n"
                        f"data: {_sse({'run_id': run_id, 'state': state, 'verdict': view.get('verdict')})}\n\n"
                    ).encode("utf-8")
                    return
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