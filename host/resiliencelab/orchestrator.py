"""Single-run orchestration, comparison queue and replay for ResilienceLab.

The orchestrator owns one experiment at a time on the single QNX VM.  A run
moves through the frozen v1 state sequence ``QUEUED -> CONNECTING -> RUNNING
-> COLLECTING -> VERIFYING -> COMPLETED``; a cancel or execution failure ends
in ``ABORTED`` or ``ERROR``.  The verdict is a separate field and is never
derived from the lifecycle: a run that collected a complete window can be
``COMPLETED`` with ``FAIL``, and a cancelled run is never ``PASS``.

A :class:`TargetBackend` supplies the transport.  The live backend connects
through the pinned SSH forward to ``rl-gateway``; a replay or test backend
must clearly report ``data_mode = "replay"`` and never claim live QNX data.

Raw evidence lives below ``artifacts/runs/<uuid>/``.  Run ids are validated
canonical UUIDs and every path is derived from that id, so no caller-supplied
path can escape the run root.  SQLite (``RunStore``) is a query cache over the
same NDJSON, never the source of truth.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid as uuid_module
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Mapping, Protocol

from . import contracts as c
from . import evidence as evidence_module
from . import gateway, report as report_module
from .metrics import decimal_text
from .store import RunStore

__all__ = [
    "COMPARISONS_ROOT",
    "ComparisonJob",
    "ComparisonResult",
    "DEFAULT_DB_PATH",
    "InvalidRequest",
    "ResolvedExperiment",
    "RunBusy",
    "RunManager",
    "RunNotFound",
    "RunPaths",
    "RunSession",
    "RUNS_ROOT",
    "Scenario",
    "ScenarioRepository",
    "TargetBackend",
    "TargetBlocked",
    "TargetUnavailable",
    "replay_run",
]

RUNS_ROOT = Path("artifacts/runs")
COMPARISONS_ROOT = Path("artifacts/comparisons")
DEFAULT_DB_PATH = Path("artifacts/resiliencelab.sqlite3")
MAX_CONFIG_BYTES = 65_536
MAX_ROUNDS = 10
DEFAULT_RUN_MARGIN_S = 30.0
STOP_GRACE_S = 15.0
POLL_INTERVAL_S = 0.15

SCENARIO_FILES: Mapping[str, str] = {
    "baseline": "baseline.yaml",
    "fusion-crash": "fusion-crash.yaml",
    "fusion-delay": "fusion-delay.yaml",
    # P1 bounded fault scenarios (additive; default experiment set unchanged).
    "cpu-load": "cpu-load.yaml",
    "sensor-fault": "sensor-fault.yaml",
}


# ---------------------------------------------------------------------------
# Errors


class OrchestratorError(RuntimeError):
    """Base class for structured orchestration failures."""

    code = "ORCHESTRATOR_ERROR"
    status_code = 500
    retryable = False

    def as_error(self) -> dict[str, Any]:
        """Return the frozen REST error body."""
        return {
            "error": {
                "code": self.code,
                "message": str(self),
                "retryable": self.retryable,
            }
        }


class InvalidRequest(OrchestratorError):
    """The caller supplied an unknown scenario, mode, size or run id."""

    code = "INVALID_REQUEST"
    status_code = 400


class RunNotFound(OrchestratorError):
    """No stored run directory or metadata exists for the supplied id."""

    code = "NOT_FOUND"
    status_code = 404


class RunBusy(OrchestratorError):
    """A run or comparison already owns the single VM."""

    code = "RUN_ACTIVE"
    status_code = 409
    retryable = True


class TargetUnavailable(OrchestratorError):
    """The configured target could not be reached or lost mid-run."""

    code = "TARGET_UNAVAILABLE"
    status_code = 503
    retryable = True


class TargetBlocked(OrchestratorError):
    """A preflight check (for example guest free space) blocks the run."""

    code = "TARGET_BLOCKED"
    status_code = 503
    retryable = False


class _StopRequested(RuntimeError):
    """Internal marker: the run was cancelled before a workload started."""


class _AdoptionError(RuntimeError):
    """A persisted live run could not be proven active after a host restart."""


#: Non-terminal states that can be resumed without replaying ``START_RUN``.
_ADOPTABLE_STATES = frozenset({c.RunState.CONNECTING, c.RunState.RUNNING})


# ---------------------------------------------------------------------------
# Small helpers


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_atomic(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def _write_json(path: Path, value: Any) -> None:
    _write_atomic(
        path,
        (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode(
            "utf-8"
        ),
    )


def validate_run_id(value: str) -> str:
    """Return a canonical lowercase UUID or raise :class:`InvalidRequest`."""
    if not isinstance(value, str) or re.fullmatch(c.UUID_RE, value) is None:
        raise InvalidRequest("run id must be a canonical lowercase UUID")
    try:
        parsed = uuid_module.UUID(value)
    except ValueError as exc:  # pragma: no cover - the regex already guards this
        raise InvalidRequest("run id must be a canonical lowercase UUID") from exc
    if str(parsed) != value:
        raise InvalidRequest("run id must be a canonical lowercase UUID")
    return value


@dataclass(frozen=True)
class RunPaths:
    """Fixed file layout for exactly one validated run id."""

    root: Path
    run_id: str

    @classmethod
    def create(cls, root: Path, run_id: str) -> RunPaths:
        """Create the run directory, refusing an existing or unsafe id."""
        identifier = validate_run_id(run_id)
        directory = root / identifier
        directory.mkdir(parents=True, exist_ok=False)
        return cls(root=directory, run_id=identifier)

    @classmethod
    def existing(cls, root: Path, run_id: str) -> RunPaths:
        """Open an existing validated run directory."""
        identifier = validate_run_id(run_id)
        directory = root / identifier
        if not directory.is_dir():
            raise RunNotFound(f"run {identifier} was not found")
        return cls(root=directory, run_id=identifier)

    @property
    def directory(self) -> Path:
        return self.root

    def file(self, name: str) -> Path:
        """Return a fixed file inside the run directory."""
        if "/" in name or "\\" in name or name in {"", ".", ".."}:
            raise InvalidRequest("unsafe run file name")
        return self.root / name


# ---------------------------------------------------------------------------
# Scenario allowlist


@dataclass(frozen=True)
class Scenario:
    """One validated allowlisted experiment and its canonical bytes."""

    scenario_id: str
    experiment: c.Experiment
    source_path: str
    raw_config: bytes

    @property
    def config_hash(self) -> str:
        return c.config_hash(self.experiment)

    def with_mode(self, mode: c.Mode) -> c.Experiment:
        """Apply the frozen unprotected transform when requested."""
        if mode is self.experiment.run.mode:
            return self.experiment
        if mode is c.Mode.UNPROTECTED and self.experiment.run.mode is c.Mode.PROTECTED:
            return c.unprotected_comparison(self.experiment)
        raise InvalidRequest(
            f"scenario {self.scenario_id} cannot run in mode {mode.value}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "name": self.experiment.name,
            "schema_version": self.experiment.schema_version,
            "mode": self.experiment.run.mode.value,
            "config_hash": self.config_hash,
            "source": self.source_path,
        }


@dataclass(frozen=True)
class ResolvedExperiment:
    """An experiment selected from the allowlist, optionally mode-transformed."""

    scenario: Scenario
    experiment: c.Experiment
    mode: c.Mode


class ScenarioRepository:
    """Load, validate and hash the fixed experiments under ``experiments/``."""

    def __init__(
        self,
        root: Path,
        scenarios: Mapping[str, Scenario] | None = None,
    ) -> None:
        """Load the frozen scenario files unless explicit scenarios are given."""
        self.root = Path(root).resolve()
        self._scenarios: dict[str, Scenario] = {}
        if scenarios is None:
            for scenario_id, filename in SCENARIO_FILES.items():
                path = (self.root / "experiments" / filename).resolve()
                if path.parent != (self.root / "experiments").resolve():
                    raise InvalidRequest("scenario path escapes experiments/")
                data = path.read_bytes()
                if len(data) > MAX_CONFIG_BYTES:
                    raise InvalidRequest("scenario YAML exceeds 65536 bytes")
                experiment = c.load_experiment_yaml(data)
                if experiment.name != scenario_id:
                    raise InvalidRequest(
                        f"scenario {scenario_id} declares name {experiment.name}"
                    )
                self._scenarios[scenario_id] = Scenario(
                    scenario_id=scenario_id,
                    experiment=experiment,
                    source_path=path.relative_to(self.root).as_posix(),
                    raw_config=data,
                )
        else:
            for scenario_id, scenario in scenarios.items():
                self._scenarios[scenario_id] = scenario
        self._allowed_hashes: dict[str, tuple[str, c.Mode]] = {}
        for scenario in self._scenarios.values():
            self._allowed_hashes[scenario.config_hash] = (
                scenario.scenario_id,
                scenario.experiment.run.mode,
            )
            if scenario.experiment.run.mode is c.Mode.PROTECTED:
                transformed = c.unprotected_comparison(scenario.experiment)
                self._allowed_hashes[c.config_hash(transformed)] = (
                    scenario.scenario_id,
                    c.Mode.UNPROTECTED,
                )

    def list(self) -> list[Scenario]:
        """Return the fixed scenario order."""
        return [self._scenarios[key] for key in SCENARIO_FILES if key in self._scenarios]

    def get(self, scenario_id: str) -> Scenario:
        """Return one scenario by exact allowlisted id."""
        scenario = self._scenarios.get(scenario_id)
        if scenario is None:
            raise InvalidRequest(f"unknown scenario {scenario_id!r}")
        return scenario

    def resolve(self, scenario_id: str, mode: c.Mode | None) -> ResolvedExperiment:
        """Select a scenario and apply an optional protected/unprotected mode."""
        scenario = self.get(scenario_id)
        selected = scenario.experiment.run.mode if mode is None else mode
        return ResolvedExperiment(
            scenario=scenario,
            experiment=scenario.with_mode(selected),
            mode=selected,
        )

    def resolve_config(
        self, value: str | Mapping[str, Any], mode: c.Mode | None
    ) -> ResolvedExperiment:
        """Resolve validated YAML/JSON text against the frozen scenario hashes."""
        if isinstance(value, str):
            data = value.encode("utf-8")
        elif isinstance(value, Mapping):
            try:
                data = _canonical_json(dict(value))
            except (TypeError, ValueError) as exc:
                raise InvalidRequest(f"config is not valid JSON: {exc}") from None
        else:
            raise InvalidRequest("config must be YAML/JSON text or an object")
        if len(data) > MAX_CONFIG_BYTES:
            raise InvalidRequest("config exceeds 65536 bytes")
        try:
            experiment = (
                c.load_experiment_yaml(data)
                if isinstance(value, str)
                else c.load_experiment_json(data)
            )
        except (c.ContractError, ValueError) as exc:
            raise InvalidRequest(f"invalid experiment config: {exc}") from None
        key = c.config_hash(experiment)
        allowed = self._allowed_hashes.get(key)
        if allowed is None:
            raise InvalidRequest("config is not one of the frozen allowlisted presets")
        scenario_id, frozen_mode = allowed
        if mode is not None and mode is not frozen_mode:
            raise InvalidRequest(
                f"config hash belongs to {frozen_mode.value}, not {mode.value}"
            )
        return ResolvedExperiment(
            scenario=self.get(scenario_id),
            experiment=experiment,
            mode=frozen_mode,
        )


# ---------------------------------------------------------------------------
# Backend protocol


class TargetConnection(Protocol):
    """One live or replay connection to a target run."""

    client: Any

    def close(self) -> None:
        """Close the transport and any owned child processes."""

    def reconnect(self) -> None:
        """Reconnect and update :attr:`client`, or raise."""

    def fetch_raw(self, run_id: str, destination: Path) -> Path | None:
        """Download the authoritative raw NDJSON when the backend supports it."""

    def diagnostics(self) -> str:
        """Return bounded, token-free transport diagnostics."""


class TargetBackend(Protocol):
    """Transport provider used by :class:`RunManager`."""

    data_mode: str
    transport: str

    def preflight(self) -> None:
        """Run cheap, bounded checks that may raise 503 before a run starts."""

    def open(self, run_id: str) -> TargetConnection:
        """Open a connection and run backend preflight checks."""

    def health(self) -> dict[str, Any]:
        """Return a bounded target connection snapshot."""


# ---------------------------------------------------------------------------
# Run session


class RunSession:
    """Mutable state for exactly one run, guarded by the manager lock."""

    def __init__(
        self,
        manager: RunManager,
        paths: RunPaths,
        resolved: ResolvedExperiment,
        *,
        data_mode: str,
        timeout_s: float,
        config_source: str,
    ) -> None:
        self._manager = manager
        self.paths = paths
        self.run_id = paths.run_id
        self.resolved = resolved
        self.experiment = resolved.experiment
        self.scenario_id = resolved.scenario.scenario_id
        self.mode = resolved.mode
        self.data_mode = data_mode
        self.timeout_s = timeout_s
        self.config_source = config_source
        self.state = c.RunState.QUEUED
        self.verdict = c.Verdict.NOT_EVALUATED
        self.stop_requested = False
        self.stop_sent = False
        self.created_at = _utc_now()
        self.started_at: str | None = None
        self.finished_at: str | None = None
        self.updated_at = self.created_at
        self.reasons: list[str] = []
        self.error_code: str | None = None
        self.events: list[c.Event] = []
        self._event_ids: set[str] = set()
        self._event_index: dict[str, c.Event] = {}
        self.gateway_cursor = 0
        self.report: c.Report | None = None
        self.events_sha256: str | None = None
        self.events_bytes = 0
        self.raw_sha256: str | None = None
        self.report_sha256: str | None = None
        self.html_sha256: str | None = None
        self._connection: TargetConnection | None = None
        self._lock = threading.Lock()
        self._done = threading.Event()

    # -- lifecycle --------------------------------------------------------

    @property
    def terminal(self) -> bool:
        return self.state in c.TERMINAL_STATES

    def transition(self, state: c.RunState) -> None:
        """Record one legal lifecycle transition."""
        if state == self.state:
            return
        if self.state in c.TERMINAL_STATES:
            raise RuntimeError(f"run {self.run_id} is already {self.state.value}")
        if c.LINEAR_TRANSITIONS.get(self.state) is not state and state not in c.FAILURE_STATES:
            raise RuntimeError(
                f"illegal transition {self.state.value} -> {state.value}"
            )
        self.state = state
        self.updated_at = _utc_now()
        self._manager._persist(self)

    def fail(self, state: c.RunState, code: str, message: str) -> None:
        """Enter a terminal failure state with a sanitized reason."""
        if state not in c.FAILURE_STATES:
            raise ValueError("fail() requires ABORTED or ERROR")
        self.error_code = code
        self.add_reason(f"{code}: {message}" if message else code)
        self.verdict = c.Verdict.NOT_EVALUATED if state is c.RunState.ABORTED else c.Verdict.INVALID
        self.state = state
        self.finished_at = _utc_now()
        self.updated_at = self.finished_at
        self._manager._persist(self)
        self._done.set()

    def add_reason(self, reason: str) -> None:
        """Append a unique, bounded reason without control characters."""
        cleaned = "".join(
            character if 0x20 <= ord(character) != 0x7F else " "
            for character in reason
        ).strip()[:256]
        if cleaned and cleaned not in self.reasons:
            if len(self.reasons) >= 64:
                del self.reasons[0]
            self.reasons.append(cleaned)

    def add_event(self, event: c.Event) -> None:
        """Append one unique gateway event; duplicates must be identical."""
        with self._lock:
            if event.event_id in self._event_ids:
                existing = self._event_index[event.event_id]
                if _event_document(existing) != _event_document(event):
                    raise gateway.GatewayProtocolError(
                        "gateway replayed a different event with the same id"
                    )
                return
            self._event_ids.add(event.event_id)
            self._event_index[event.event_id] = event
            self.events.append(event)
            line = _event_line(event)
            try:
                with self.paths.file("events.live.ndjson").open("ab") as handle:
                    handle.write(line)
            except OSError:
                pass

    def restore_events(self, events: Iterable[c.Event]) -> None:
        """Load durable events without appending or rewriting the live log."""
        with self._lock:
            for event in events:
                if event.run_id != self.run_id:
                    raise ValueError("durable event belongs to a different run")
                if event.event_id in self._event_ids:
                    existing = self._event_index[event.event_id]
                    if _event_document(existing) != _event_document(event):
                        raise ValueError("durable events disagree on one event id")
                    continue
                self._event_ids.add(event.event_id)
                self._event_index[event.event_id] = event
                self.events.append(event)

    def stop(self) -> dict[str, Any]:
        """Request idempotent cancellation; never blocks on the worker."""
        with self._lock:
            self.stop_requested = True
            self.updated_at = _utc_now()
        self._manager._persist(self)
        return {
            "run_id": self.run_id,
            "state": self.state.value,
            "stop_requested": True,
        }

    def join(self, timeout: float | None = None) -> bool:
        """Wait for the worker to reach a terminal state."""
        return self._done.wait(timeout)

    # -- views ------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Return the public run view; never includes a token or host path."""
        report_info: dict[str, Any] = {"available": False}
        if self.report is not None:
            report_info = {
                "available": True,
                "verdict": self.report.verdict.value,
                "metrics": _report_metrics(self.report),
                "json": "report.json",
                "html": "report.html",
                "sha256": self.report_sha256,
            }
        return {
            "run_id": self.run_id,
            "state": self.state.value,
            "verdict": self.verdict.value,
            "mode": self.mode.value,
            "data_mode": self.data_mode,
            "scenario_id": self.scenario_id,
            "config_hash": c.config_hash(self.experiment),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "reasons": list(self.reasons),
            "stop_requested": self.stop_requested,
            "target": self._manager.backend_health(),
            "events": {
                "count": len(self.events),
                "bytes": self.events_bytes,
                "sha256": self.events_sha256,
                "raw_sha256": self.raw_sha256,
                "path": "events.ndjson",
            },
            "report": report_info,
        }

    def metadata(self) -> dict[str, Any]:
        """Return the durable run metadata written to ``run.json``."""
        return {
            "schema_version": 1,
            "run_id": self.run_id,
            "data_mode": self.data_mode,
            "state": self.state.value,
            "verdict": self.verdict.value,
            "mode": self.mode.value,
            "scenario_id": self.scenario_id,
            "config_source": self.config_source,
            "config_hash": c.config_hash(self.experiment),
            "timeout_s": self.timeout_s,
            "gateway_cursor": self.gateway_cursor,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "reasons": list(self.reasons),
            "stop_requested": self.stop_requested,
            "stop_sent": self.stop_sent,
            "error_code": self.error_code,
            "events": {
                "count": len(self.events),
                "bytes": self.events_bytes,
                "sha256": self.events_sha256,
                "raw_sha256": self.raw_sha256,
            },
            "report": (
                None
                if self.report is None
                else {
                    "json": "report.json",
                    "html": "report.html",
                    "sha256": self.report_sha256,
                    "html_sha256": self.html_sha256,
                    "verdict": self.report.verdict.value,
                }
            ),
        }


def _event_document(event: c.Event) -> dict[str, Any]:
    document = event.model_dump(mode="json", by_alias=True)
    if event.kind == "CPU_LOAD":
        data = document.get("data")
        measured = data.get("measured_percent") if isinstance(data, dict) else None
        if isinstance(measured, str):
            value = Decimal(measured)
            data["measured_percent"] = (
                int(value) if value == value.to_integral_value() else float(value)
            )
    return document


def _event_line(event: c.Event) -> bytes:
    return (
        json.dumps(
            _event_document(event),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        + b"\n"
    )


def _events_bytes(events: Iterable[c.Event]) -> bytes:
    return b"".join(_event_line(event) for event in events)


def _event_sequence_gap(events: Iterable[c.Event]) -> str | None:
    """Return the first per-source sequence gap, if any."""
    expected: dict[tuple[str, int], int] = {}
    for event in events:
        key = (event.source_id.value, event.generation)
        wanted = expected.get(key, 1)
        if event.seq != wanted:
            return (
                f"sequence gap for {key[0]} generation {key[1]}: "
                f"expected {wanted}, got {event.seq}"
            )
        expected[key] = wanted + 1
    return None


def _report_metrics(report: c.Report) -> dict[str, Any]:
    metrics = {
        "control.deadline_miss_rate": decimal_text(report.metrics.deadline_miss_rate),
        "control.valid_output_rate": decimal_text(report.metrics.valid_output_rate),
        "recovery.duration_ms": decimal_text(report.metrics.recovery_duration_ms),
        "telemetry.required_dropped": report.metrics.required_dropped,
    }
    # P1 additive: expose the asserted latency/jitter/degraded/load actuals
    # without changing the frozen Report.metrics model.
    for name in (
        "control.latency_p95_us",
        "control.jitter_p99_us",
        "control.degraded_rate",
        "load.measured_percent",
    ):
        for assertion in report.assertions:
            if assertion.metric.value == name and assertion.actual is not None:
                metrics[name] = decimal_text(assertion.actual)
                break
    return metrics


# ---------------------------------------------------------------------------
# Manager


class RunManager:
    """Own the single VM slot, run lifecycle, comparison queue and replay."""

    def __init__(
        self,
        root: Path,
        backend: TargetBackend,
        *,
        scenarios: ScenarioRepository | None = None,
        db_path: Path | None = None,
    ) -> None:
        """Create the run directories and open the SQLite query cache."""
        self.root = Path(root).resolve()
        self.backend = backend
        self.scenarios = scenarios or ScenarioRepository(self.root)
        self.runs_root = self.root / RUNS_ROOT
        self.comparisons_root = self.root / COMPARISONS_ROOT
        self.runs_root.mkdir(parents=True, exist_ok=True)
        self.comparisons_root.mkdir(parents=True, exist_ok=True)
        self.store = RunStore(db_path or (self.root / DEFAULT_DB_PATH))
        self._state_lock = threading.RLock()
        self._submit_lock = threading.Lock()
        self._active: RunSession | None = None
        self._sessions: dict[str, RunSession] = {}
        self._comparison_queue: list[ComparisonJob] = []
        self._comparison_pending = 0
        self._comparison_current: ComparisonJob | None = None
        self._comparison_worker: threading.Thread | None = None
        self._comparisons: dict[str, ComparisonJob] = {}
        self._target: dict[str, Any] = {
            "configured": True,
            "state": "UNKNOWN",
            "transport": getattr(backend, "transport", "unknown"),
            "last_error": None,
        }
        self._recover_history()

    def close(self) -> None:
        """Close the SQLite cache, tolerating repeated calls."""
        self.store.close()

    # -- history ------------------------------------------------------------

    def _recover_history(self) -> None:
        """Adopt one provably active live run, then interrupt the remaining ones.

        A run is adopted only when the persisted config, hash, mode and event
        stream agree and ``GET_STATUS`` on the fresh transport reports the same
        run id as ``RUNNING``.  ``START_RUN`` is never replayed.  A run whose
        target reports a terminal state may be recovered separately from its
        verified authoritative raw NDJSON.  Every other non-terminal run is
        marked ``HOST_RESTART`` with ``NOT_EVALUATED`` so an interrupted
        experiment can never look like a completed live result.
        """
        candidates: list[tuple[str, Path, dict[str, Any]]] = []
        for directory in sorted(self.runs_root.iterdir()):
            if not directory.is_dir():
                continue
            try:
                validate_run_id(directory.name)
            except InvalidRequest:
                continue
            metadata_path = directory / "run.json"
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if metadata.get("data_mode") not in {"live", "replay"}:
                metadata["data_mode"] = "replay"
            if metadata.get("state") not in {state.value for state in c.TERMINAL_STATES}:
                candidates.append((directory.name, directory, metadata))
        candidates.sort(
            key=lambda item: str(item[2].get("created_at") or ""), reverse=True
        )
        adopted = False
        for run_id, directory, metadata in candidates:
            if not adopted and self._can_attempt_adoption(metadata):
                try:
                    recovered = self._adopt_live_run(directory, run_id, metadata)
                except _AdoptionError as exc:
                    self._interrupt_run(directory, metadata, str(exc))
                except Exception as exc:  # noqa: BLE001 - startup must not fail
                    self._interrupt_run(directory, metadata, type(exc).__name__)
                else:
                    if not recovered.terminal:
                        adopted = True
                continue
            if adopted:
                detail = "another run already owns the single target slot"
            elif metadata.get("data_mode") == "live" and metadata.get("state") in {
                state.value for state in _ADOPTABLE_STATES
            }:
                detail = "the host backend cannot attach to a live target"
            else:
                detail = "run was not active in this host process"
            self._interrupt_run(directory, metadata, detail)

    def _can_attempt_adoption(self, metadata: Mapping[str, Any]) -> bool:
        """Return whether adoption is possible for this metadata and backend."""
        return (
            getattr(self.backend, "data_mode", None) == "live"
            and metadata.get("data_mode") == "live"
            and metadata.get("state") in {state.value for state in _ADOPTABLE_STATES}
        )

    def _adopt_live_run(
        self, directory: Path, run_id: str, metadata: Mapping[str, Any]
    ) -> RunSession:
        """Prove a live run still active and resume it without ``START_RUN``."""
        if metadata.get("schema_version") != 1:
            raise _AdoptionError("metadata schema version is unsupported")
        if metadata.get("run_id") != run_id:
            raise _AdoptionError("metadata run id does not match the directory")
        if metadata.get("verdict") not in {None, c.Verdict.NOT_EVALUATED.value}:
            raise _AdoptionError("metadata verdict is not NOT_EVALUATED")
        if metadata.get("error_code") not in {None, ""}:
            raise _AdoptionError("metadata already carries an error code")
        if metadata.get("finished_at") not in {None, ""}:
            raise _AdoptionError("metadata already has a finish time")
        try:
            state = c.RunState(metadata.get("state"))
        except (TypeError, ValueError):
            raise _AdoptionError("metadata state is invalid") from None
        if state not in _ADOPTABLE_STATES:
            raise _AdoptionError(f"state {state.value} cannot be resumed")
        try:
            mode = c.Mode(metadata.get("mode"))
        except (TypeError, ValueError):
            raise _AdoptionError("metadata mode is invalid") from None

        def require_text(name: str) -> str:
            value = metadata.get(name)
            if not isinstance(value, str) or not value:
                raise _AdoptionError(f"metadata {name} is missing")
            return value

        config_hash = require_text("config_hash")
        if re.fullmatch(c.SHA256_RE, config_hash) is None:
            raise _AdoptionError("metadata config hash is invalid")
        scenario_id = require_text("scenario_id")
        config_source = require_text("config_source")
        created_at = require_text("created_at")
        started_at = require_text("started_at")
        updated_at = metadata.get("updated_at")
        if updated_at is not None and not isinstance(updated_at, str):
            raise _AdoptionError("metadata update time is invalid")
        cursor_value = metadata.get("gateway_cursor", 0)
        if type(cursor_value) is not int or cursor_value < 0:
            raise _AdoptionError("persisted gateway cursor is invalid")
        cursor = cursor_value
        raw_stop_requested = metadata.get("stop_requested")
        raw_stop_sent = metadata.get("stop_sent")
        if raw_stop_requested is not None and not isinstance(
            raw_stop_requested, bool
        ):
            raise _AdoptionError("persisted stop flag is invalid")
        if raw_stop_sent is not None and not isinstance(raw_stop_sent, bool):
            raise _AdoptionError("persisted stop-sent flag is invalid")
        stop_requested = raw_stop_requested is True
        stop_sent = raw_stop_sent is True
        stop_state_unknown = stop_requested and raw_stop_sent is None
        if stop_state_unknown:
            # A pre-fix metadata file did not record whether STOP_RUN was sent.
            # Never risk a second cancellation; the run still cannot PASS.
            stop_sent = True
        if stop_sent and not stop_requested:
            raise _AdoptionError("persisted stop flags are inconsistent")

        paths = RunPaths(root=directory, run_id=run_id)
        for name in (
            "events.ndjson",
            "events.raw.ndjson",
            "report.json",
            "report.html",
            "verification.json",
        ):
            if paths.file(name).exists():
                raise _AdoptionError(f"finalized evidence already exists: {name}")
        try:
            config_raw = paths.file("config.json").read_bytes()
        except OSError:
            raise _AdoptionError("config snapshot is missing") from None
        try:
            experiment = c.load_experiment_json(config_raw)
        except (c.ContractError, ValueError):
            raise _AdoptionError("config snapshot is invalid") from None
        if c.config_hash(experiment) != config_hash:
            raise _AdoptionError("config snapshot does not match the stored hash")
        if experiment.run.mode is not mode:
            raise _AdoptionError("config mode does not match the stored mode")
        try:
            resolved = self.scenarios.resolve(scenario_id, mode)
        except (InvalidRequest, ValueError):
            raise _AdoptionError("scenario is not allowlisted in this checkout") from None
        if c.config_hash(resolved.experiment) != config_hash:
            raise _AdoptionError("scenario does not match the stored config hash")
        timeout_value = metadata.get("timeout_s")
        if (
            type(timeout_value) in (int, float)
            and 1.0 <= float(timeout_value) <= 600.0
        ):
            timeout_s = float(timeout_value)
        else:
            timeout_s = experiment.run.duration_ms / 1000.0 + DEFAULT_RUN_MARGIN_S

        events_path = paths.file("events.live.ndjson")
        if events_path.exists():
            try:
                durable_raw = events_path.read_bytes()
            except OSError:
                raise _AdoptionError("durable event log is unreadable") from None
        else:
            durable_raw = b""
        partial = False
        original_durable_raw = durable_raw
        if durable_raw and not durable_raw.endswith(b"\n"):
            partial = True
            last_newline = durable_raw.rfind(b"\n")
            durable_raw = durable_raw[: last_newline + 1] if last_newline >= 0 else b""
        events: list[c.Event] = []
        for line in durable_raw.splitlines():
            if not line:
                raise _AdoptionError("durable event log has an empty line")
            try:
                event = c.parse_event(line)
            except (c.ContractError, ValueError):
                raise _AdoptionError("durable event log is invalid") from None
            if event.run_id != run_id:
                raise _AdoptionError("durable event log belongs to a different run")
            events.append(event)
        if partial:
            cursor = 0
        cursor_rebuilt = False
        if cursor and not events:
            # The guest can replay from the file head; empty dedup is safe and
            # the authoritative raw download still has to match at the end.
            cursor = 0
            cursor_rebuilt = True

        session = RunSession(
            self,
            paths,
            resolved,
            data_mode="live",
            timeout_s=timeout_s,
            config_source=config_source,
        )
        session.created_at = created_at
        session.updated_at = updated_at or created_at
        session.started_at = started_at
        session.state = c.RunState.RUNNING
        session.verdict = c.Verdict.NOT_EVALUATED
        session.stop_requested = stop_requested
        session.stop_sent = stop_sent
        session.gateway_cursor = cursor
        persisted_reasons = metadata.get("reasons")
        if isinstance(persisted_reasons, list):
            for reason in persisted_reasons:
                if isinstance(reason, str):
                    session.add_reason(reason)
        try:
            session.restore_events(events)
        except ValueError as exc:
            raise _AdoptionError(str(exc)) from None
        if cursor_rebuilt:
            session.add_reason(
                "HOST_RESTART_CURSOR_RESET: durable events were unavailable; "
                "re-reading the guest stream from the head"
            )
        if stop_state_unknown:
            session.add_reason(
                "HOST_RESTART_STOP_UNKNOWN: stop completion was not recorded; "
                "STOP_RUN was not resent"
            )

        connection: TargetConnection | None = None
        try:
            attach = getattr(self.backend, "attach", None)
            if callable(attach):
                connection = attach(run_id)
            else:
                connection = self.backend.open(run_id)
            try:
                status = connection.client.get_status(run_id, retry=False)
            except gateway.GatewayRemoteError as exc:
                raise _AdoptionError(f"target rejected adoption: {exc.code}") from None
            except Exception as exc:  # noqa: BLE001 - no transport, no adoption
                raise _AdoptionError(
                    f"target status is unavailable: {type(exc).__name__}"
                ) from None
            if status.run_id != run_id:
                raise _AdoptionError("target status belongs to a different run")
            if status.status is c.RunState.RUNNING:
                pass
            elif status.status in c.TERMINAL_STATES:
                if partial:
                    session.add_reason(
                        "HOST_RESTART_EVIDENCE_PARTIAL: ignored an incomplete final NDJSON line"
                    )
                self._recover_terminal_live(session, connection, status.status)
                return session
            else:
                raise _AdoptionError(
                    f"target run is {status.status.value}, not RUNNING"
                )
        except (TargetUnavailable, TargetBlocked) as exc:
            if connection is not None:
                try:
                    connection.close()
                except Exception:  # noqa: BLE001 - cleanup must not mask the failure
                    pass
            raise _AdoptionError(exc.code) from None
        except Exception:
            if connection is not None:
                try:
                    connection.close()
                except Exception:  # noqa: BLE001 - cleanup must not mask the failure
                    pass
            raise

        session.add_reason("HOST_RESTART_ADOPTED: resumed live run from durable state")
        if partial:
            preserved = self._preserve_torn_live_log(
                paths, original_durable_raw, durable_raw
            )
            session.add_reason(
                "HOST_RESTART_EVIDENCE_PARTIAL: preserved an incomplete final NDJSON line"
            )
            session.add_reason(
                f"HOST_RESTART_EVIDENCE_REPAIRED: torn stream preserved as {preserved}"
            )
        with self._state_lock:
            self._sessions[run_id] = session
            self._active = session
            self._persist(session)
        self._note_target("CONNECTED", None)
        thread = threading.Thread(
            target=self._resume_adopted,
            args=(session, connection),
            name=f"rl-resume-{run_id[:8]}",
            daemon=True,
        )
        try:
            thread.start()
        except Exception:
            with self._state_lock:
                if self._sessions.get(run_id) is session:
                    del self._sessions[run_id]
                if self._active is session:
                    self._active = None
            try:
                connection.close()
            except Exception:  # noqa: BLE001 - cleanup must not mask the failure
                pass
            raise
        return session

    def _preserve_torn_live_log(
        self, paths: RunPaths, original: bytes, confirmed: bytes
    ) -> str:
        """Keep the exact torn live log, then atomically install its prefix.

        ``events.live.ndjson`` is an append-only host stream.  Resuming after a
        torn final write is only safe when the original bytes are preserved and
        the file once again ends at a complete newline before ``add_event``
        appends anything.
        """
        name = ""
        for index in range(1, 1000):
            candidate_name = f"events.live.torn.{index}.ndjson"
            if not paths.file(candidate_name).exists():
                name = candidate_name
                break
        if not name:
            raise _AdoptionError("no free name for the preserved torn live stream")
        try:
            _write_atomic(paths.file(name), original)
        except OSError:
            raise _AdoptionError("torn live stream could not be preserved") from None
        try:
            _write_atomic(paths.file("events.live.ndjson"), confirmed)
        except OSError:
            raise _AdoptionError("live stream could not be repaired") from None
        return name

    def _recover_terminal_live(
        self,
        session: RunSession,
        connection: TargetConnection,
        terminal_state: c.RunState,
    ) -> None:
        """Recover a run that ended while the host was down, using raw bytes.

        This is deliberately separate from active adoption: the guest's
        authoritative NDJSON must contain a matching ``RUN_END``, must extend
        the durable stream as an exact prefix, and must pass the same report
        and verifier path as a normal live completion before any PASS is kept.
        """
        raw_path = session.paths.file("events.raw.ndjson")
        temporary = session.paths.file("events.raw.ndjson.adopting")
        if temporary.exists():
            raise _AdoptionError("temporary raw evidence path already exists")
        try:
            fetched = connection.fetch_raw(session.run_id, temporary)
        except Exception as exc:  # noqa: BLE001 - no raw bytes, no recovery
            try:
                temporary.unlink()
            except OSError:
                pass
            raise _AdoptionError(
                f"authoritative raw evidence is unavailable: {type(exc).__name__}"
            ) from None
        if fetched is None:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise _AdoptionError("authoritative raw evidence is missing")
        try:
            raw_data = fetched.read_bytes()
        except OSError:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise _AdoptionError("authoritative raw evidence is unreadable") from None
        try:
            if not raw_data.endswith(b"\n"):
                raise _AdoptionError("authoritative raw evidence has no final newline")
            raw_events = [c.parse_event(line) for line in raw_data.splitlines()]
            if not raw_events:
                raise _AdoptionError("authoritative raw evidence is empty")
            if any(event.run_id != session.run_id for event in raw_events):
                raise _AdoptionError(
                    "authoritative raw evidence belongs to a different run"
                )
            if len({event.event_id for event in raw_events}) != len(raw_events):
                raise _AdoptionError("authoritative raw evidence repeats an event")
            if _event_sequence_gap(raw_events) is not None:
                raise _AdoptionError("authoritative raw evidence has a sequence gap")
            if sum(1 for event in raw_events if event.kind == "RUN_END") != 1:
                raise _AdoptionError(
                    "authoritative raw evidence does not have exactly one RUN_END"
                )
            end = raw_events[-1]
            if end.kind != "RUN_END":
                raise _AdoptionError("authoritative raw evidence has no RUN_END")
            if getattr(end.data, "status", None) is not terminal_state:
                raise _AdoptionError(
                    "authoritative raw evidence contradicts the target status"
                )
            if len(session.events) > len(raw_events):
                raise _AdoptionError(
                    "durable stream is longer than authoritative raw evidence"
                )
            for index, event in enumerate(session.events):
                if _event_document(raw_events[index]) != _event_document(event):
                    raise _AdoptionError(
                        "durable stream is not a prefix of authoritative raw evidence"
                    )
            session.restore_events(raw_events)
        except _AdoptionError:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise
        except (c.ContractError, ValueError):
            try:
                temporary.unlink()
            except OSError:
                pass
            raise _AdoptionError("authoritative raw evidence is invalid") from None
        try:
            os.replace(temporary, raw_path)
        except OSError:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise _AdoptionError(
                "authoritative raw evidence could not be stored"
            ) from None
        session.raw_sha256 = _sha256_bytes(raw_data)
        session.add_reason(
            "HOST_RESTART_RECOVERED: terminal run verified from authoritative raw evidence"
        )
        try:
            connection.close()
        except Exception:  # noqa: BLE001 - verified evidence outweighs cleanup
            pass
        session.state = c.RunState.RUNNING
        session.transition(c.RunState.COLLECTING)
        session.transition(c.RunState.VERIFYING)
        self._finalize(session, terminal_state, live_evidence_complete=True)
        with self._state_lock:
            self._sessions[session.run_id] = session

    def _interrupt_run(
        self, directory: Path, metadata: dict[str, Any], detail: str
    ) -> None:
        """Mark an unadoptable persisted run as an explicit host-restart loss."""
        metadata["state"] = c.RunState.ABORTED.value
        metadata["verdict"] = c.Verdict.NOT_EVALUATED.value
        raw_reasons = metadata.get("reasons")
        reasons = [item for item in raw_reasons if isinstance(item, str)] if isinstance(
            raw_reasons, list
        ) else []
        reason = "".join(
            character if 0x20 <= ord(character) != 0x7F else " "
            for character in f"HOST_RESTART: {detail}"
        ).strip()[:256]
        if reason and reason not in reasons:
            reasons.append(reason)
        metadata["reasons"] = reasons[-64:]
        metadata["finished_at"] = _utc_now()
        metadata["updated_at"] = metadata["finished_at"]
        try:
            _write_json(directory / "run.json", metadata)
        except OSError:
            pass

    def backend_health(self) -> dict[str, Any]:
        """Return the last known target connection state."""
        with self._state_lock:
            return dict(self._target)

    def probe_target(self) -> dict[str, Any]:
        """Refresh the bounded target health snapshot when possible."""
        try:
            health = self.backend.health()
        except Exception as exc:  # noqa: BLE001 - health must never crash the API
            health = {
                "configured": True,
                "state": "DISCONNECTED",
                "transport": getattr(self.backend, "transport", "unknown"),
                "last_error": type(exc).__name__,
            }
        with self._state_lock:
            self._target = {
                "configured": bool(health.get("configured", True)),
                "state": str(health.get("state", "UNKNOWN")),
                "transport": str(
                    health.get("transport", getattr(self.backend, "transport", "unknown"))
                ),
                "last_error": health.get("last_error"),
            }
            return dict(self._target)

    # -- submission ---------------------------------------------------------

    def start_run(
        self,
        resolved: ResolvedExperiment,
        *,
        data_mode: str | None = None,
        timeout_s: float | None = None,
        config_source: str | None = None,
        async_run: bool = True,
        allow_during_comparison: bool = False,
    ) -> RunSession:
        """Create and start one run; reject a second active run with 409."""
        mode = data_mode or self.backend.data_mode
        duration = resolved.experiment.run.duration_ms / 1000.0
        effective_timeout = (
            duration + DEFAULT_RUN_MARGIN_S if timeout_s is None else float(timeout_s)
        )
        if not 1.0 <= effective_timeout <= 600.0:
            raise InvalidRequest("timeout must be between 1 and 600 seconds")
        with self._submit_lock:
            with self._state_lock:
                if self._active is not None or (
                    self._comparison_pending and not allow_during_comparison
                ):
                    raise RunBusy("another run or comparison owns the target")
            preflight = getattr(self.backend, "preflight", None)
            if preflight is not None:
                preflight()
            with self._state_lock:
                run_id = str(uuid_module.uuid4())
                paths = RunPaths.create(self.runs_root, run_id)
                session = RunSession(
                    self,
                    paths,
                    resolved,
                    data_mode=mode,
                    timeout_s=effective_timeout,
                    config_source=config_source
                    or resolved.scenario.source_path
                    or "inline",
                )
                self._sessions[run_id] = session
                self._active = session
                self._persist(session)
                _write_atomic(paths.file("config.json"), c.canonical_config(session.experiment) + b"\n")
        if async_run:
            thread = threading.Thread(
                target=self._execute,
                args=(session,),
                name=f"rl-run-{run_id[:8]}",
                daemon=True,
            )
            thread.start()
        else:
            self._execute(session)
        return session

    def _persist(self, session: RunSession) -> None:
        try:
            _write_json(session.paths.file("run.json"), session.metadata())
        except OSError:
            pass

    def _execute(self, session: RunSession) -> None:
        """Run the live/replay state machine for one new session."""
        connection: TargetConnection | None = None
        try:
            if session.stop_requested:
                raise _StopRequested()
            session.started_at = _utc_now()
            session.transition(c.RunState.CONNECTING)
            try:
                connection = self.backend.open(session.run_id)
            except (TargetUnavailable, TargetBlocked) as exc:
                session.fail(c.RunState.ERROR, exc.code, str(exc))
                return
            session._connection = connection
            if session.stop_requested:
                raise _StopRequested()
            ack = connection.client.start_run(session.run_id, session.experiment)
            if ack.status in c.TERMINAL_STATES:
                raise TargetUnavailable("target ended the run during START_RUN")
            session.transition(c.RunState.RUNNING)
            stream = gateway.GatewayEventStream(
                connection.client,
                session.run_id,
                limit=200,
                on_event=session.add_event,
            )
            terminal_state, stream = self._poll_run(session, connection, stream)
            self._collect_and_finalize(session, connection, terminal_state, stream)
            connection = None
        except _StopRequested:
            session.add_reason("CANCELLED: stop requested before the workload started")
            session.fail(c.RunState.ABORTED, "CANCELLED", "cancelled before start")
        except (TargetUnavailable, TargetBlocked) as exc:
            session.error_code = exc.code
            session.fail(c.RunState.ERROR, exc.code, str(exc))
        except gateway.GatewayError as exc:
            session.error_code = "GATEWAY_ERROR"
            session.fail(
                c.RunState.ERROR,
                "GATEWAY_ERROR",
                f"{type(exc).__name__}: {exc}",
            )
        except Exception as exc:  # noqa: BLE001 - terminal state must always be set
            session.error_code = "RUN_ERROR"
            session.fail(c.RunState.ERROR, "RUN_ERROR", type(exc).__name__)
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:  # noqa: BLE001
                    pass
            with self._state_lock:
                if self._active is session:
                    self._active = None
                session._done.set()
            self._persist(session)

    def _resume_adopted(
        self, session: RunSession, connection: TargetConnection
    ) -> None:
        """Continue a proven live run after restart without replaying START_RUN."""
        try:
            session._connection = connection
            self._note_target("CONNECTED", None)
            if session.stop_requested and not session.stop_sent:
                self._request_stop(session, connection)
            stream = gateway.GatewayEventStream(
                connection.client,
                session.run_id,
                cursor=session.gateway_cursor,
                limit=200,
                on_event=session.add_event,
            )
            terminal_state, stream = self._poll_run(
                session,
                connection,
                stream,
                reset_cursor_on_invalid=True,
            )
            self._collect_and_finalize(
                session,
                connection,
                terminal_state,
                stream,
                sequence_invalid=_event_sequence_gap(session.events),
            )
            connection = None
        except (TargetUnavailable, TargetBlocked) as exc:
            session.error_code = exc.code
            session.fail(c.RunState.ERROR, exc.code, str(exc))
        except gateway.GatewayError as exc:
            session.error_code = "GATEWAY_ERROR"
            session.fail(
                c.RunState.ERROR,
                "GATEWAY_ERROR",
                f"{type(exc).__name__}: {exc}",
            )
        except Exception as exc:  # noqa: BLE001 - terminal state must always be set
            session.error_code = "RUN_ERROR"
            session.fail(c.RunState.ERROR, "RUN_ERROR", type(exc).__name__)
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:  # noqa: BLE001
                    pass
            with self._state_lock:
                if self._active is session:
                    self._active = None
                session._done.set()
            self._persist(session)

    def _poll_run(
        self,
        session: RunSession,
        connection: TargetConnection,
        stream: gateway.GatewayEventStream,
        *,
        reset_cursor_on_invalid: bool = False,
    ) -> tuple[c.RunState | None, gateway.GatewayEventStream]:
        """Poll one bound stream until the target reports a terminal state."""
        deadline = time.monotonic() + session.timeout_s
        terminal_state: c.RunState | None = None
        reset_used = False
        while True:
            if session.stop_requested and not session.stop_sent:
                self._request_stop(session, connection)
            try:
                batch = stream.poll_once()
            except gateway.GatewayRemoteError as exc:
                if (
                    reset_cursor_on_invalid
                    and not reset_used
                    and exc.code == "INVALID_CURSOR"
                    and session.gateway_cursor != 0
                ):
                    reset_used = True
                    session.gateway_cursor = 0
                    self._persist(session)
                    stream = gateway.GatewayEventStream(
                        connection.client,
                        session.run_id,
                        cursor=0,
                        limit=200,
                        on_event=session.add_event,
                    )
                    continue
                raise
            except (
                gateway.GatewayConnectionLost,
                gateway.GatewayTimeout,
                gateway.GatewayProtocolError,
            ) as exc:
                if time.monotonic() >= deadline + STOP_GRACE_S:
                    raise TargetUnavailable(
                        f"connection lost and reconnect deadline expired: "
                        f"{type(exc).__name__}"
                    ) from None
                try:
                    connection.reconnect()
                except Exception as retry_exc:  # noqa: BLE001
                    raise TargetUnavailable(
                        f"target connection lost: {type(retry_exc).__name__}"
                    ) from None
                stream.rebind(connection.client)
                self._note_target("CONNECTED", None)
                continue
            if stream.cursor != session.gateway_cursor:
                session.gateway_cursor = stream.cursor
                self._persist(session)
            if not batch.has_more:
                status = connection.client.get_status(session.run_id)
                if status.status in c.TERMINAL_STATES:
                    terminal_state = status.status
                    break
            if time.monotonic() >= deadline:
                if not session.stop_sent:
                    session.add_reason("HOST_TIMEOUT: bounded host deadline expired")
                    self._request_stop(session, connection)
                    deadline = time.monotonic() + STOP_GRACE_S
                    continue
                raise TargetUnavailable("STOP_RUN did not reach a terminal state")
            time.sleep(POLL_INTERVAL_S)
        return terminal_state, stream

    def _collect_and_finalize(
        self,
        session: RunSession,
        connection: TargetConnection,
        terminal_state: c.RunState | None,
        stream: gateway.GatewayEventStream,
        *,
        sequence_invalid: str | None = None,
    ) -> None:
        """Download authoritative raw evidence and finalize the run."""
        if stream.invalid:
            session.add_reason(f"EVENT_STREAM_INVALID: {stream.invalid_reason}")
        elif sequence_invalid is not None:
            session.add_reason(f"EVENT_STREAM_INVALID: {sequence_invalid}")
        session.transition(c.RunState.COLLECTING)
        raw_matches_stream = False
        try:
            raw_path = connection.fetch_raw(
                session.run_id, session.paths.file("events.raw.ndjson")
            )
            if raw_path is not None:
                raw_data = raw_path.read_bytes()
                session.raw_sha256 = _sha256_bytes(raw_data)
                if not raw_data.endswith(b"\n"):
                    session.add_reason(
                        "RAW_EVIDENCE_TRUNCATED: guest NDJSON has no final newline"
                    )
                else:
                    raw_events = [c.parse_event(line) for line in raw_data.splitlines()]
                    raw_matches_stream = raw_events == session.events
                    if not raw_matches_stream:
                        session.add_reason(
                            "RAW_EVIDENCE_MISMATCH: downloaded NDJSON differs from "
                            "the gateway event stream"
                        )
            elif session.data_mode == "live":
                session.add_reason("RAW_EVIDENCE_MISSING: guest events were not downloaded")
        except c.ContractError:
            session.add_reason("RAW_EVIDENCE_INVALID: guest NDJSON contains a malformed event")
        except Exception as exc:  # noqa: BLE001 - evidence gap is recorded
            session.add_reason(f"RAW_EVIDENCE_UNAVAILABLE: {type(exc).__name__}")
        connection.close()
        session.transition(c.RunState.VERIFYING)
        self._finalize(
            session,
            terminal_state,
            live_evidence_complete=(
                raw_matches_stream
                and not stream.invalid
                and sequence_invalid is None
            ),
        )

    def _request_stop(
        self, session: RunSession, connection: TargetConnection
    ) -> None:
        if session.stop_sent:
            return
        session.stop_sent = True
        session.add_reason("CANCEL_REQUESTED: stop requested by the host")
        # Persist before sending so a restart can never issue STOP_RUN twice.
        self._persist(session)
        try:
            connection.client.stop_run(session.run_id, retry=False)
        except gateway.GatewayError as exc:
            session.add_reason(f"STOP_RUN_FAILED: {type(exc).__name__}")

    def _note_target(self, state: str, error: str | None) -> None:
        with self._state_lock:
            self._target["state"] = state
            self._target["last_error"] = error

    def _finalize(
        self,
        session: RunSession,
        terminal_state: c.RunState | None,
        *,
        live_evidence_complete: bool,
    ) -> None:
        """Write evidence, compute the independent verdict and report."""
        raw = _events_bytes(session.events)
        _write_atomic(session.paths.file("events.ndjson"), raw)
        session.events_sha256 = _sha256_bytes(raw)
        session.events_bytes = len(raw)

        state = terminal_state or c.RunState.ERROR
        if state is c.RunState.COMPLETED and not session.stop_requested:
            expected_end = any(item.kind == "RUN_END" for item in session.events)
            if not expected_end:
                session.add_reason("MISSING_RUN_END: no RUN_END event was collected")
        report: c.Report | None = None
        try:
            evidence_files = report_module.hash_evidence(
                session.paths.directory, ["events.ndjson", "config.json"]
            )
            report = report_module.build_report(
                session.events,
                session.experiment,
                state=state,
                evidence=evidence_files,
            )
            verification = _verify(session)
            if verification is not None:
                if verification.verdict is not report.verdict:
                    session.add_reason(
                        "VERIFIER_MISMATCH: report verdict "
                        f"{report.verdict.value} != evidence {verification.verdict.value}"
                    )
                if verification.verdict is c.Verdict.INVALID or (
                    verification.verdict is c.Verdict.FAIL and report.verdict is c.Verdict.PASS
                ):
                    for reason in verification.reasons:
                        session.add_reason(f"{reason.code}: {reason.detail}")
                    report = report.model_copy(
                        update={
                            "verdict": verification.verdict,
                            "verdict_reasons": [*report.verdict_reasons, *session.reasons][:64],
                        }
                    )
                _write_json(
                    session.paths.file("verification.json"),
                    verification.to_dict(),
                )
        except (report_module.ReportError, evidence_module.MetricsError, ValueError) as exc:
            session.add_reason(f"REPORT_UNAVAILABLE: {type(exc).__name__}")
            report = None
        if (
            report is not None
            and session.data_mode == "live"
            and not live_evidence_complete
        ):
            report = report.model_copy(
                update={
                    "verdict": c.Verdict.INVALID,
                    "verdict_reasons": list(session.reasons)[:64],
                }
            )
        if report is not None:
            if session.stop_requested or state is not c.RunState.COMPLETED:
                report = report.model_copy(
                    update={
                        "verdict": c.Verdict.NOT_EVALUATED
                        if state is c.RunState.ABORTED
                        else c.Verdict.INVALID,
                        "verdict_reasons": list(session.reasons)[:64]
                        or ["run did not complete"],
                    }
                )
            session.report = report
            json_text = report_module.report_json(report)
            _write_atomic(session.paths.file("report.json"), json_text.encode("utf-8"))
            session.report_sha256 = _sha256_bytes(json_text.encode("utf-8"))
            html = report_module.report_html(
                report,
                data_mode=session.data_mode,
                build_id=session._manager.build_id(),
                source_revision=session._manager.source_revision(),
            )
            _write_atomic(session.paths.file("report.html"), html.encode("utf-8"))
            session.html_sha256 = _sha256_bytes(html.encode("utf-8"))
            session.verdict = report.verdict
            try:
                import_result = self.store.import_run_file(
                    session.run_id,
                    session.paths.file("events.ndjson"),
                    session.experiment,
                    state=session.state.value,
                    verdict=session.verdict.value,
                )
                self.store.save_report(report)
                _write_json(session.paths.file("store.json"), import_result.to_dict())
            except Exception as exc:  # noqa: BLE001 - cache failure must not lose evidence
                session.add_reason(f"STORE_WRITE_FAILED: {type(exc).__name__}")
        if state is c.RunState.COMPLETED:
            session.state = c.RunState.COMPLETED
        else:
            session.state = state
        if session.state is not c.RunState.COMPLETED and session.verdict is c.Verdict.PASS:
            session.verdict = c.Verdict.INVALID
        session.finished_at = _utc_now()
        session.updated_at = session.finished_at
        self._persist(session)

    # -- queries ------------------------------------------------------------

    def get_run(self, run_id: str) -> dict[str, Any]:
        """Return one run view from the active session or stored metadata."""
        identifier = validate_run_id(run_id)
        with self._state_lock:
            session = self._sessions.get(identifier)
            if session is not None:
                return session.snapshot()
        metadata = self._load_metadata(identifier)
        return self._metadata_view(metadata)

    def request_stop(self, run_id: str) -> dict[str, Any]:
        """Request idempotent cancellation for an active or finished run."""
        identifier = validate_run_id(run_id)
        with self._state_lock:
            session = self._sessions.get(identifier)
        if session is not None:
            return session.stop()
        metadata = self.get_run(identifier)
        return {
            "run_id": identifier,
            "state": metadata["state"],
            "stop_requested": True,
        }

    def list_runs(self, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        """Return stored runs newest first with bounded paging."""
        if not 1 <= limit <= 100:
            raise InvalidRequest("limit must be between 1 and 100")
        if offset < 0:
            raise InvalidRequest("offset must be non-negative")
        rows: list[dict[str, Any]] = []
        for directory in self.runs_root.iterdir():
            if not directory.is_dir():
                continue
            try:
                validate_run_id(directory.name)
                metadata = self._load_metadata(directory.name)
            except (InvalidRequest, RunNotFound):
                continue
            rows.append(self._metadata_view(metadata))
        rows.sort(key=lambda item: (item.get("created_at") or "", item["run_id"]), reverse=True)
        return rows[offset : offset + limit]

    def evict(self, run_id: str) -> None:
        """Forget a finished in-memory session after its metadata is durable."""
        identifier = validate_run_id(run_id)
        with self._state_lock:
            session = self._sessions.get(identifier)
            if session is not None and session.terminal and self._active is not session:
                del self._sessions[identifier]

    def _load_metadata(self, run_id: str) -> dict[str, Any]:
        paths = RunPaths.existing(self.runs_root, run_id)
        path = paths.file("run.json")
        try:
            metadata = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise RunNotFound(f"run {run_id} metadata is unavailable") from exc
        except ValueError as exc:
            raise RunNotFound(f"run {run_id} metadata is invalid") from exc
        if metadata.get("run_id") != run_id:
            raise RunNotFound(f"run {run_id} metadata does not match")
        if metadata.get("data_mode") not in {"live", "replay"}:
            metadata["data_mode"] = "replay"
        return metadata

    @staticmethod
    def _metadata_view(metadata: Mapping[str, Any]) -> dict[str, Any]:
        events = dict(metadata.get("events") or {})
        report_info = metadata.get("report")
        report_view: dict[str, Any] = {"available": report_info is not None}
        if report_info:
            report_view.update(report_info)
        return {
            "run_id": metadata.get("run_id"),
            "state": metadata.get("state"),
            "verdict": metadata.get("verdict"),
            "mode": metadata.get("mode"),
            "data_mode": metadata.get("data_mode"),
            "scenario_id": metadata.get("scenario_id"),
            "config_hash": metadata.get("config_hash"),
            "created_at": metadata.get("created_at"),
            "updated_at": metadata.get("updated_at"),
            "finished_at": metadata.get("finished_at"),
            "reasons": list(metadata.get("reasons") or []),
            "stop_requested": bool(metadata.get("stop_requested")),
            "target": {
                "configured": True,
                "state": "UNKNOWN",
                "transport": "recorded",
                "last_error": None,
            },
            "events": {
                "count": events.get("count", 0),
                "bytes": events.get("bytes", 0),
                "sha256": events.get("sha256"),
                "raw_sha256": events.get("raw_sha256"),
                "path": "events.ndjson",
            },
            "report": report_view,
        }

    def events_slice(
        self, run_id: str, *, cursor: int = 0, limit: int = 200
    ) -> tuple[list[dict[str, Any]], int, bool]:
        """Return a bounded cursor slice of real stored events."""
        identifier = validate_run_id(run_id)
        if not isinstance(cursor, int) or isinstance(cursor, bool) or cursor < 0:
            raise InvalidRequest("cursor must be a non-negative integer")
        if not 1 <= limit <= 500:
            raise InvalidRequest("limit must be between 1 and 500")
        with self._state_lock:
            session = self._sessions.get(identifier)
            if session is not None and not session.terminal:
                events = list(session.events)
            elif session is not None and session.report is not None:
                events = list(session.events)
            else:
                events = self._load_events(identifier)
        selected = events[cursor : cursor + limit]
        payload = [
            {"cursor": cursor + index, "event": _event_document(event)}
            for index, event in enumerate(selected)
        ]
        next_cursor = cursor + len(selected)
        has_more = next_cursor < len(events)
        return payload, next_cursor, has_more

    def _load_events(self, run_id: str) -> list[c.Event]:
        paths = RunPaths.existing(self.runs_root, run_id)
        path = paths.file("events.ndjson")
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise RunNotFound(f"run {run_id} has no events") from exc
        events: list[c.Event] = []
        for number, line in enumerate(raw.splitlines(), start=1):
            if not line:
                raise InvalidRequest(f"run {run_id} has an empty event line {number}")
            events.append(c.parse_event(line))
        return events

    def report_file(self, run_id: str, format_name: str) -> tuple[Path, str]:
        """Return one report file and its media type."""
        identifier = validate_run_id(run_id)
        if format_name not in {"json", "html"}:
            raise InvalidRequest("report format must be json or html")
        paths = RunPaths.existing(self.runs_root, identifier)
        path = paths.file(f"report.{format_name}")
        media = "application/json" if format_name == "json" else "text/html"
        if not path.is_file():
            raise RunNotFound("report is not available for this run")
        return path, media

    # -- comparison ---------------------------------------------------------

    def start_comparison(
        self, resolved: ResolvedExperiment, *, rounds: int
    ) -> ComparisonJob:
        """Queue a protected/unprotected comparison on the single VM."""
        if not isinstance(rounds, int) or isinstance(rounds, bool):
            raise InvalidRequest("rounds must be an integer")
        if not 1 <= rounds <= MAX_ROUNDS:
            raise InvalidRequest(f"rounds must be between 1 and {MAX_ROUNDS}")
        if resolved.experiment.run.mode is not c.Mode.PROTECTED:
            raise InvalidRequest("comparison requires a protected experiment")
        job = ComparisonJob(
            comparison_id=str(uuid_module.uuid4()),
            resolved=resolved,
            rounds=rounds,
        )
        with self._state_lock:
            self._comparison_pending += 1
            self._comparison_queue.append(job)
            self._comparisons[job.comparison_id] = job
            if self._comparison_worker is None or not self._comparison_worker.is_alive():
                self._comparison_worker = threading.Thread(
                    target=self._comparison_loop,
                    name="rl-comparisons",
                    daemon=True,
                )
                self._comparison_worker.start()
        return job

    def _comparison_loop(self) -> None:
        while True:
            with self._state_lock:
                if not self._comparison_queue:
                    self._comparison_worker = None
                    return
                job = self._comparison_queue.pop(0)
                self._comparison_current = job
            try:
                job.state = "RUNNING"
                job.started_at = _utc_now()
                self._run_comparison(job)
            except Exception as exc:  # noqa: BLE001
                job.state = "ERROR"
                job.error = f"{type(exc).__name__}: {exc}"
                job.overall_verdict = c.Verdict.INVALID.value
            finally:
                job.finished_at = _utc_now()
                job.done.set()
                with self._state_lock:
                    self._comparison_current = None
                    self._comparison_pending = max(0, self._comparison_pending - 1)

    def _run_comparison(self, job: ComparisonJob) -> None:
        protected_reports: list[c.Report] = []
        unprotected_reports: list[c.Report] = []
        round_rows: list[dict[str, Any]] = []
        for round_number in range(1, job.rounds + 1):
            protected = job.resolved.scenario.with_mode(c.Mode.PROTECTED)
            unprotected = job.resolved.scenario.with_mode(c.Mode.UNPROTECTED)
            pair: dict[str, Any] = {"round": round_number}
            for label, experiment, target_list in (
                ("protected", protected, protected_reports),
                ("unprotected", unprotected, unprotected_reports),
            ):
                session = self._run_comparison_member(
                    job, experiment, label, round_number
                )
                if session.report is not None:
                    target_list.append(session.report)
                pair[label] = {
                    "run_id": session.run_id,
                    "state": session.state.value,
                    "verdict": session.verdict.value,
                    "metrics": (
                        _report_metrics(session.report)
                        if session.report is not None
                        else None
                    ),
                    "reasons": list(session.reasons),
                }
                job.run_ids.append(session.run_id)
            if len(protected_reports) == round_number and len(unprotected_reports) == round_number:
                pair["comparison"] = report_module.compare_reports(
                    protected_reports[-1], unprotected_reports[-1]
                ).to_dict()
            round_rows.append(pair)
        self._finalize_comparison(
            job, protected_reports, unprotected_reports, round_rows
        )

    def start_comparison_existing(self, run_ids: list[str]) -> ComparisonJob:
        """Compare two already-completed stored runs without touching the VM."""
        if len(run_ids) != 2:
            raise InvalidRequest("run_ids comparison requires exactly two runs")
        identifiers = [validate_run_id(item) for item in run_ids]
        with self._submit_lock:
            with self._state_lock:
                if self._active is not None or self._comparison_pending:
                    raise RunBusy("another run or comparison owns the target")
            reports = [self._load_stored_report(item) for item in identifiers]
            protected = next(
                (item for item in reports if item.mode is c.Mode.PROTECTED), None
            )
            unprotected = next(
                (item for item in reports if item.mode is c.Mode.UNPROTECTED), None
            )
            if protected is None or unprotected is None:
                raise InvalidRequest(
                    "run_ids comparison requires one protected and one unprotected report"
                )
            if protected.config_hash != unprotected.config_hash and (
                c.unprotected_comparison(protected.config) != unprotected.config
            ):
                raise InvalidRequest("run_ids comparison reports are not a frozen pair")
            scenario = Scenario(
                scenario_id=protected.config.name,
                experiment=protected.config,
                source_path="stored",
                raw_config=c.canonical_config(protected.config),
            )
            job = ComparisonJob(
                comparison_id=str(uuid_module.uuid4()),
                resolved=ResolvedExperiment(
                    scenario=scenario,
                    experiment=protected.config,
                    mode=c.Mode.PROTECTED,
                ),
                rounds=1,
                state="COMPLETED",
                run_ids=list(identifiers),
            )
            row = {
                "round": 1,
                "protected": {
                    "run_id": protected.run_id,
                    "state": protected.state.value,
                    "verdict": protected.verdict.value,
                    "metrics": _report_metrics(protected),
                    "reasons": list(protected.verdict_reasons),
                },
                "unprotected": {
                    "run_id": unprotected.run_id,
                    "state": unprotected.state.value,
                    "verdict": unprotected.verdict.value,
                    "metrics": _report_metrics(unprotected),
                    "reasons": list(unprotected.verdict_reasons),
                },
                "comparison": report_module.compare_reports(
                    protected, unprotected
                ).to_dict(),
            }
            job.started_at = _utc_now()
            self._finalize_comparison(job, [protected], [unprotected], [row])
            with self._state_lock:
                self._comparisons[job.comparison_id] = job
            job.done.set()
            return job

    def _load_stored_report(self, run_id: str) -> c.Report:
        paths = RunPaths.existing(self.runs_root, run_id)
        metadata = self._load_metadata(run_id)
        try:
            events = [
                c.parse_event(line)
                for line in paths.file("events.ndjson").read_bytes().splitlines()
                if line
            ]
            experiment = c.load_experiment_json(
                paths.file("config.json").read_bytes()
            )
            evidence_files = report_module.hash_evidence(
                paths.directory, ["events.ndjson", "config.json"]
            )
            return report_module.build_report(
                events,
                experiment,
                state=c.RunState(metadata.get("state", "COMPLETED")),
                evidence=evidence_files,
            )
        except (OSError, ValueError, report_module.ReportError) as exc:
            raise InvalidRequest("stored report is unavailable or invalid") from None

    def _finalize_comparison(
        self,
        job: ComparisonJob,
        protected_reports: list[c.Report],
        unprotected_reports: list[c.Report],
        round_rows: list[dict[str, Any]],
    ) -> None:
        """Compute comparison hashes, verdict, storage and the completed state."""
        aggregates = {
            "protected": report_module.aggregate_reports(protected_reports).to_dict()
            if protected_reports
            else None,
            "unprotected": report_module.aggregate_reports(unprotected_reports).to_dict()
            if unprotected_reports
            else None,
        }
        job.result = {
            "comparison_id": job.comparison_id,
            "config_hash": c.config_hash(job.resolved.scenario.experiment),
            "scenario_id": job.resolved.scenario.scenario_id,
            "rounds": job.rounds,
            "round_rows": round_rows,
            "aggregates": aggregates,
        }
        members = {
            "config_hash": c.config_hash(job.resolved.scenario.experiment),
            "protected": [row["protected"]["run_id"] for row in round_rows],
            "unprotected": [row["unprotected"]["run_id"] for row in round_rows],
        }
        comparison_hash = _sha256_bytes(_canonical_json(members))
        job.comparison_hash = comparison_hash
        job.result["comparison_id"] = job.comparison_id
        job.result["comparison_hash"] = comparison_hash
        job.result["members"] = members
        verdicts = [
            row[label]["verdict"]
            for row in round_rows
            for label in ("protected", "unprotected")
        ]
        if "INVALID" in verdicts or "NOT_EVALUATED" in verdicts:
            job.overall_verdict = c.Verdict.INVALID.value
        elif "FAIL" in verdicts:
            job.overall_verdict = c.Verdict.FAIL.value
        else:
            job.overall_verdict = c.Verdict.PASS.value
        job.state = "COMPLETED"
        try:
            directory = self.comparisons_root / job.comparison_id
            directory.mkdir(parents=True, exist_ok=True)
            _write_json(directory / "comparison.json", job.result)
            self.store.save_comparison(
                ComparisonResult(job.comparison_id, comparison_hash, job.result)
            )
        except Exception as exc:  # noqa: BLE001
            job.error = f"COMPARISON_STORE_FAILED: {type(exc).__name__}"

    def _run_comparison_member(
        self,
        job: ComparisonJob,
        experiment: c.Experiment,
        label: str,
        round_number: int,
    ) -> RunSession:
        while True:
            with self._state_lock:
                if self._active is None:
                    break
            time.sleep(0.1)
        resolved = ResolvedExperiment(
            scenario=job.resolved.scenario,
            experiment=experiment,
            mode=experiment.run.mode,
        )
        # The comparison worker owns the queue, so it bypasses the busy guard
        # after claiming an idle target.  start_run's guard sees no active run.
        session = self.start_run(
            resolved,
            timeout_s=experiment.run.duration_ms / 1000.0 + DEFAULT_RUN_MARGIN_S,
            async_run=False,
            allow_during_comparison=True,
        )
        return session

    def get_comparison(self, comparison_id: str) -> dict[str, Any]:
        """Return one comparison, live or from its stored JSON file."""
        if not isinstance(comparison_id, str) or not comparison_id:
            raise InvalidRequest("comparison id is required")
        with self._state_lock:
            job = self._comparisons.get(comparison_id)
            if job is not None:
                return job.snapshot()
        path = self.comparisons_root / comparison_id / "comparison.json"
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise RunNotFound("comparison was not found") from None
        return value

    # -- misc ---------------------------------------------------------------

    def build_id(self) -> str | None:
        return getattr(self.backend, "build_id", None)

    def source_revision(self) -> str | None:
        return getattr(self.backend, "source_revision", None)


# ---------------------------------------------------------------------------
# Comparison jobs


@dataclass
class ComparisonJob:
    """One queued or running protected/unprotected comparison."""

    comparison_id: str
    resolved: ResolvedExperiment
    rounds: int
    state: str = "QUEUED"
    overall_verdict: str = c.Verdict.NOT_EVALUATED.value
    comparison_hash: str | None = None
    run_ids: list[str] = field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    done: threading.Event = field(default_factory=threading.Event)

    def snapshot(self) -> dict[str, Any]:
        view: dict[str, Any] = {
            "comparison_id": self.comparison_id,
            "state": self.state,
            "overall_verdict": self.overall_verdict,
            "scenario_id": self.resolved.scenario.scenario_id,
            "rounds_requested": self.rounds,
            "run_ids": list(self.run_ids),
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }
        if self.result is not None:
            view.update(self.result)
        return view


@dataclass(frozen=True)
class ComparisonResult:
    """Minimal object accepted by :meth:`RunStore.save_comparison`."""

    comparison_id: str
    comparison_hash: str
    summary: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return dict(self.summary)


# ---------------------------------------------------------------------------
# Evidence verification and replay


def _verify(session: RunSession) -> evidence_module.RunEvidence | None:
    if session.experiment.fault is None:
        return None
    try:
        return evidence_module.verify_run(
            _events_bytes(session.events),
            session.experiment,
            session.mode,
        )
    except Exception:  # noqa: BLE001 - verification is advisory to the report
        return None


def replay_run(manager: RunManager, run_id: str) -> dict[str, Any]:
    """Recompute a stored real run as a clearly labelled replay.

    The replay reads only the stored NDJSON and config snapshot.  It never
    contacts the target and never rewrites the original live evidence.
    """
    identifier = validate_run_id(run_id)
    paths = RunPaths.existing(manager.runs_root, identifier)
    metadata = manager._load_metadata(identifier)
    try:
        raw = paths.file("events.ndjson").read_bytes()
    except OSError as exc:
        raise RunNotFound("stored events are unavailable") from exc
    events = [
        c.parse_event(line)
        for line in raw.splitlines()
        if line
    ]
    if not events:
        raise InvalidRequest("stored events are empty")
    experiment = c.load_experiment_json(paths.file("config.json").read_bytes())
    state = c.RunState(metadata.get("state", "COMPLETED"))
    evidence_files = report_module.hash_evidence(
        paths.directory, ["events.ndjson", "config.json"]
    )
    report = report_module.build_report(
        events, experiment, state=state, evidence=evidence_files
    )
    original_hash = metadata.get("report", {}).get("sha256") if metadata.get("report") else None
    json_text = report_module.report_json(report)
    replay_hash = _sha256_bytes(json_text.encode("utf-8"))
    html = report_module.report_html(
        report,
        data_mode="replay",
        build_id=manager.build_id(),
        source_revision=manager.source_revision(),
    )
    _write_atomic(paths.file("replay.json"), json_text.encode("utf-8"))
    _write_atomic(paths.file("replay.html"), html.encode("utf-8"))
    result = {
        "run_id": identifier,
        "data_mode": "replay",
        "state": report.state.value,
        "verdict": report.verdict.value,
        "metrics": _report_metrics(report),
        "report_sha256": replay_hash,
        "original_report_sha256": original_hash,
        "identical": original_hash == replay_hash,
        "events_sha256": _sha256_bytes(raw),
        "paths": {
            "report": "replay.json",
            "html": "replay.html",
            "events": "events.ndjson",
        },
    }
    _write_json(paths.file("replay-meta.json"), result)
    return result


__all__ += ["_verify"]
