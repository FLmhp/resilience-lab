"""NDJSON raw-log plus SQLite query cache for v1 runs.

The raw ``events.ndjson`` file stays the recomputable source of truth; SQLite
is only a bounded, queryable cache (plan §4.5).  Imports are idempotent by
``event_id`` so replaying the same log inserts nothing new, and
:meth:`RunStore.recompute_metrics` rebuilds metrics from the cached events
with the same engine used for live reports.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import contracts as c
from .metrics import Metrics, MetricsError, compute_metrics
from .report import build_report

__all__ = [
    "ImportResult",
    "MAX_EVENTS_PER_RUN",
    "MAX_RAW_BYTES",
    "RunStore",
]

MAX_RAW_BYTES = 50 * 1024 * 1024
MAX_EVENTS_PER_RUN = 200_000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    config_json TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    mode TEXT NOT NULL,
    state TEXT NOT NULL,
    verdict TEXT NOT NULL,
    environment_id TEXT NOT NULL,
    boot_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    raw_path TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    run_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    source TEXT NOT NULL,
    generation INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    mono_us INTEGER NOT NULL,
    kind TEXT NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY (run_id, event_id)
);

CREATE INDEX IF NOT EXISTS events_run_mono ON events (run_id, mono_us);

CREATE TABLE IF NOT EXISTS reports (
    run_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    metrics_json TEXT NOT NULL,
    assertions_json TEXT NOT NULL,
    evidence_path TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS comparisons (
    id TEXT PRIMARY KEY,
    members_json TEXT NOT NULL,
    comparison_hash TEXT NOT NULL,
    summary_json TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class ImportResult:
    """Counts from one idempotent NDJSON import."""

    run_id: str
    inserted: int
    duplicates: int
    total: int
    events_sha256: str
    raw_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "inserted": self.inserted,
            "duplicates": self.duplicates,
            "total": self.total,
            "events_sha256": self.events_sha256,
            "raw_bytes": self.raw_bytes,
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _compact(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def _parse_ndjson(raw: bytes, run_id: str) -> tuple[list[c.Event], str]:
    if len(raw) > MAX_RAW_BYTES:
        raise MetricsError(f"{len(raw)} bytes exceeds the 50 MiB evidence limit")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MetricsError(f"events are not UTF-8: {exc}") from exc
    if "\r" in text:
        raise MetricsError("raw CR bytes are not allowed")
    if not text.endswith("\n"):
        raise MetricsError("events stream has no trailing LF (truncated?)")
    events: list[c.Event] = []
    for number, line in enumerate(text[:-1].split("\n"), start=1):
        if not line:
            raise MetricsError(f"line {number} is empty")
        if len(line.encode("utf-8")) > c.MAX_FRAME_BYTES:
            raise MetricsError(f"line {number} exceeds the 64 KiB frame limit")
        if len(events) >= MAX_EVENTS_PER_RUN:
            raise MetricsError(f"run exceeds the bound of {MAX_EVENTS_PER_RUN} events")
        event = c.parse_event(line.encode("utf-8"))
        if event.run_id != run_id:
            raise MetricsError(
                f"line {number} run_id {event.run_id} does not match {run_id}"
            )
        events.append(event)
    if not events:
        raise MetricsError("events stream is empty")
    return events, hashlib.sha256(raw).hexdigest()


class RunStore:
    """SQLite-backed catalog for raw run logs, reports and comparisons."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        with self._conn:
            self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> RunStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- ingestion -------------------------------------------------------

    def import_run(
        self,
        run_id: str,
        raw: str | bytes,
        experiment: c.Experiment,
        *,
        state: c.RunState | str = c.RunState.COMPLETED,
        verdict: c.Verdict | str = c.Verdict.NOT_EVALUATED,
        raw_path: str = "",
    ) -> ImportResult:
        """Import one NDJSON run; duplicate ``event_id`` rows are ignored."""
        if re.fullmatch(c.UUID_RE, run_id) is None:
            raise MetricsError(f"run_id is not a canonical UUID: {run_id!r}")
        data = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
        events, digest = _parse_ndjson(data, run_id)
        events.sort(key=lambda event: (event.mono_us, event.source_id.value, event.generation, event.seq))
        try:
            run_state = c.RunState(state)
            run_verdict = c.Verdict(verdict)
        except ValueError as exc:
            raise MetricsError(f"unknown state/verdict: {exc}") from exc
        boot_id = next(iter({event.target_boot_id for event in events}))
        runs = [event for event in events if event.kind == "RUN_START"]
        environment_id = runs[0].data.environment_id if runs else "unknown"
        inserted = 0
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO runs (
                    id, config_json, config_hash, mode, state, verdict,
                    environment_id, boot_id, created_at, raw_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    state=excluded.state,
                    verdict=excluded.verdict,
                    raw_path=excluded.raw_path
                """,
                (
                    run_id,
                    c.canonical_config(experiment).decode("utf-8"),
                    c.config_hash(experiment),
                    experiment.run.mode.value,
                    run_state.value,
                    run_verdict.value,
                    environment_id,
                    boot_id,
                    _utc_now(),
                    raw_path,
                ),
            )
            for event in events:
                document = event.model_dump(mode="json", by_alias=True)
                cursor = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO events (
                        run_id, event_id, source, generation, seq, mono_us, kind, data_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        event.event_id,
                        event.source_id.value,
                        event.generation,
                        event.seq,
                        event.mono_us,
                        event.kind,
                        _compact(document),
                    ),
                )
                inserted += max(cursor.rowcount, 0)
        total = self.count_events(run_id)
        return ImportResult(
            run_id=run_id,
            inserted=inserted,
            duplicates=len(events) - inserted,
            total=total,
            events_sha256=digest,
            raw_bytes=len(data),
        )

    def import_run_file(
        self,
        run_id: str,
        path: str | Path,
        experiment: c.Experiment,
        **kwargs: Any,
    ) -> ImportResult:
        """Read a bounded ``events.ndjson`` file and import it."""
        source = Path(path)
        size = source.stat().st_size
        if size > MAX_RAW_BYTES:
            raise MetricsError(f"{size} bytes exceeds the 50 MiB evidence limit")
        return self.import_run(
            run_id,
            source.read_bytes(),
            experiment,
            raw_path=str(source),
            **kwargs,
        )

    # -- queries ---------------------------------------------------------

    def count_events(self, run_id: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM events WHERE run_id = ?", (run_id,)
        ).fetchone()
        return int(row[0])

    def load_events(self, run_id: str) -> list[c.Event]:
        """Return cached events in monotonic order, revalidated by the contract."""
        limit = MAX_EVENTS_PER_RUN + 1
        rows = self._conn.execute(
            """
            SELECT data_json FROM events
            WHERE run_id = ?
            ORDER BY mono_us, source, generation, seq
            LIMIT ?
            """,
            (run_id, limit),
        ).fetchall()
        if len(rows) > MAX_EVENTS_PER_RUN:
            raise MetricsError(f"stored run exceeds the bound of {MAX_EVENTS_PER_RUN}")
        return [c.parse_event(row["data_json"].encode("utf-8")) for row in rows]

    def load_run(self, run_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def load_experiment(self, run_id: str) -> c.Experiment:
        row = self._conn.execute(
            "SELECT config_json FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        if row is None:
            raise MetricsError(f"unknown run {run_id!r}")
        return c.load_experiment_json(row["config_json"].encode("utf-8"))

    def recompute_metrics(self, run_id: str) -> Metrics:
        """Recompute metrics from the cached events and stored config."""
        events = self.load_events(run_id)
        if not events:
            raise MetricsError(f"run {run_id!r} has no cached events")
        return compute_metrics(events, self.load_experiment(run_id))

    # -- reports and comparisons ----------------------------------------

    def build_and_save_report(
        self,
        run_id: str,
        *,
        state: c.RunState | str = c.RunState.COMPLETED,
        evidence: Any = (),
    ) -> c.Report:
        """Build a report from cached events, persist its metrics, return it."""
        experiment = self.load_experiment(run_id)
        events = self.load_events(run_id)
        if not events:
            raise MetricsError(f"run {run_id!r} has no cached events")
        report = build_report(events, experiment, state=state, evidence=evidence)
        self.save_report(report)
        return report

    def save_report(self, report: c.Report) -> None:
        metrics_json = _compact(report.metrics.model_dump(mode="json", by_alias=True))
        assertions_json = _compact(
            [
                assertion.model_dump(mode="json", by_alias=True)
                for assertion in report.assertions
            ]
        )
        evidence_path = report.evidence[0].path if report.evidence else ""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO reports (
                    run_id, version, metrics_json, assertions_json, evidence_path
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    version=excluded.version,
                    metrics_json=excluded.metrics_json,
                    assertions_json=excluded.assertions_json,
                    evidence_path=excluded.evidence_path
                """,
                (report.run_id, 1, metrics_json, assertions_json, evidence_path),
            )
            self._conn.execute(
                "UPDATE runs SET state = ?, verdict = ? WHERE id = ?",
                (report.state.value, report.verdict.value, report.run_id),
            )

    def load_report_row(self, run_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM reports WHERE run_id = ?", (run_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def save_comparison(self, comparison: Any) -> None:
        summary = comparison.to_dict()
        members = summary["members"]
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO comparisons (id, members_json, comparison_hash, summary_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    members_json=excluded.members_json,
                    comparison_hash=excluded.comparison_hash,
                    summary_json=excluded.summary_json
                """,
                (
                    comparison.comparison_id,
                    _compact(members),
                    comparison.comparison_hash,
                    _compact(summary),
                ),
            )

    def load_comparison(self, comparison_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM comparisons WHERE id = ?", (comparison_id,)
        ).fetchone()
        if row is None:
            return None
        summary = json.loads(row["summary_json"])
        summary["comparison_hash"] = row["comparison_hash"]
        return summary

