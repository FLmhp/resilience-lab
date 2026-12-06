"""Read-only P1 API tests for capabilities, integrity, graph and exports.

All runs in this file are HOST_ONLY fixtures or retained replay artifacts.
Nothing here is live QNX evidence.
"""

from __future__ import annotations

import dataclasses
import json
import time
import uuid
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from resiliencelab import api, contracts as c, orchestrator

from t08_fixtures import FakeBackend, make_repository


def _app(tmp_path: Path, *, repository=None, backend=None, **kwargs):
    repo = repository or make_repository(tmp_path)
    app = api.create_app(
        tmp_path,
        backend=backend or FakeBackend(),
        scenarios=repo,
        **kwargs,
    )
    return app, repo


def _wait(client: TestClient, run_id: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        view = client.get(f"/api/v1/runs/{run_id}").json()
        if view.get("state") in {state.value for state in c.TERMINAL_STATES}:
            return view
        time.sleep(0.02)
    raise AssertionError("run did not become terminal")


def _error(response) -> dict:
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "retryable"}
    return body["error"]


def _completed_run(tmp_path: Path, **app_kwargs) -> tuple[TestClient, str, Path]:
    app, _ = _app(tmp_path, **app_kwargs)
    client = TestClient(app)
    client.__enter__()
    run_id = client.post(
        "/api/v1/runs", json={"scenario_id": "fusion-crash", "mode": "protected"}
    ).json()["run_id"]
    _wait(client, run_id)
    return client, run_id, app.state.root


def test_integrity_graph_diagnosis_and_export_from_fake_run(tmp_path: Path) -> None:
    client, run_id, root = _completed_run(tmp_path)
    try:
        integrity = client.get(f"/api/v1/runs/{run_id}/integrity")
        assert integrity.status_code == 200
        body = integrity.json()
        assert body["kind"] == "run-integrity"
        assert body["data_mode"] == "replay"
        assert body["verification_scope"] == "REPLAY"
        assert body["verifier"]["host_version"]
        assert body["status"] in {"COMPLETE", "INCOMPLETE"}
        assert body["run"]["terminal"] is True
        assert body["sequence"]["missing_total"] == 0
        assert body["truncated"] is False

        graph_response = client.get(f"/api/v1/runs/{run_id}/causality")
        assert graph_response.status_code == 200
        graph = graph_response.json()
        assert graph["data_mode"] == "replay"
        assert graph["provenance"]["labels"] == ["REPLAY"]
        assert graph["graph"]["run_id"] == run_id
        assert graph["graph"]["summary"]["edge_count"] > 0
        assert graph["graph"]["edges"]
        for edge in graph["graph"]["edges"]:
            assert edge["basis"] in {"confirmed", "rule_inferred", "temporal_only"}
            assert edge["evidence"] or edge["basis"] == "temporal_only"

        diagnosis = client.get(f"/api/v1/runs/{run_id}/diagnosis")
        assert diagnosis.status_code == 200
        payload = diagnosis.json()
        assert payload["provider"] == {
            "configured": False,
            "external_enabled": False,
            "provenance": "rule_based",
        }
        assert payload["diagnosis"]["provenance"] == "rule_based"
        assert payload["diagnosis"]["supporting_evidence"]
        assert isinstance(payload["diagnosis"]["uncertainty"], list)

        export_json = client.get(
            f"/api/v1/runs/{run_id}/report/export?format=json"
        )
        assert export_json.status_code == 200
        assert export_json.headers["content-type"].startswith("application/json")
        assert (
            f"experiment-report-{run_id}.json"
            in export_json.headers["content-disposition"]
        )
        document = export_json.json()
        assert document["kind"] == "resilience-experiment-report"
        assert document["provenance"]["data_mode"] == "replay"
        assert document["provenance"]["labels"] == ["REPLAY"]
        assert document["report"]["run_id"] == run_id
        assert document["integrity"]["run_id"] == run_id
        assert document["causality"]["graph"]["run_id"] == run_id
        assert document["diagnosis"]["diagnosis"]["provenance"] == "rule_based"

        export_md = client.get(
            f"/api/v1/runs/{run_id}/report/export?format=markdown"
        )
        assert export_md.status_code == 200
        assert export_md.headers["content-type"].startswith("text/markdown")
        assert f"experiment-report-{run_id}.md" in export_md.headers[
            "content-disposition"
        ]
        assert "Provenance: **REPLAY**" in export_md.text
        assert "## Data integrity" in export_md.text
        assert "## Fault dependency graph" in export_md.text
        assert "## Diagnosis" in export_md.text

        assert (root / "artifacts" / "runs" / run_id / "report.json").is_file()
    finally:
        client.__exit__(None, None, None)


def test_integrity_reports_a_sequence_gap_and_truncation(tmp_path: Path) -> None:
    client, run_id, root = _completed_run(tmp_path)
    try:
        events_path = root / "artifacts" / "runs" / run_id / "events.ndjson"
        lines = events_path.read_bytes().splitlines(keepends=True)
        # Drop one middle control event and the terminal RUN_END line.
        removed = [line for line in lines if b'"kind":"CONTROL_CYCLE"' in line][0]
        remaining = [line for line in lines if line != removed]
        remaining = [
            line
            for line in remaining
            if b'"kind":"RUN_END"' not in line
        ]
        events_path.write_bytes(b"".join(remaining))

        response = client.get(f"/api/v1/runs/{run_id}/integrity")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "INCOMPLETE"
        assert body["incomplete"] is True
        assert body["truncated"] is True
        assert body["sequence"]["missing_total"] >= 1
        codes = {item["code"] for item in body["warnings"]}
        assert "SEQ_GAP" in codes
        assert "MISSING_RUN_END" in codes
        assert "EVENT_HASH_MISMATCH" in codes

        # Graph and diagnosis endpoints refuse unparsable evidence but a gap is
        # still structurally valid; the graph marks itself incomplete.
        graph = client.get(f"/api/v1/runs/{run_id}/causality")
        assert graph.status_code == 200
        assert graph.json()["graph"]["integrity"] == "incomplete"
    finally:
        client.__exit__(None, None, None)


def test_dropped_records_are_counted(tmp_path: Path) -> None:
    client, run_id, root = _completed_run(tmp_path)
    try:
        run_dir = root / "artifacts" / "runs" / run_id
        events_path = run_dir / "events.ndjson"
        lines = events_path.read_bytes().splitlines()
        end = next(
            json.loads(line)
            for line in lines
            if json.loads(line)["kind"] == "RUN_END"
        )
        dropped = {
            "schema_version": 1,
            "event_id": f"{run_id}/supervisor/1/99999",
            "run_id": run_id,
            "target_boot_id": end["target_boot_id"],
            "source_id": "supervisor",
            "generation": 1,
            "seq": 99999,
            "mono_us": end["mono_us"] + 1,
            "kind": "TELEMETRY_DROPPED",
            "severity": "ERROR",
            "data": {
                "source": "control",
                "count": 7,
                "reason": "ring_full",
            },
        }
        events_path.write_bytes(
            events_path.read_bytes()
            + json.dumps(dropped, sort_keys=True).encode("utf-8")
            + b"\n"
        )
        response = client.get(f"/api/v1/runs/{run_id}/integrity")
        assert response.status_code == 200
        body = response.json()
        assert body["dropped_records"]["total"] >= 7
        assert body["dropped_records"]["notification_total"] == 7
        assert body["status"] == "INCOMPLETE"
        assert any(
            item["code"] == "DROPPED_RECORDS" for item in body["warnings"]
        )
    finally:
        client.__exit__(None, None, None)


def test_capabilities_are_dynamic_and_honest(tmp_path: Path) -> None:
    root = tmp_path
    (root / "experiments").mkdir()
    (root / "experiments" / "cpu-load.yaml").write_text(
        "schema_version: 1\n", encoding="utf-8"
    )
    (root / "experiments" / "sensor-fault.yaml").write_text(
        "schema_version: 1\n", encoding="utf-8"
    )
    app, repo = _app(tmp_path)
    with TestClient(app) as client:
        payload = client.get("/api/v1/capabilities").json()
        by_id = {item["id"]: item for item in payload["capabilities"]}
        assert by_id["kernel_trace"]["status"] == "supported"
        assert "operator-granted ability" in by_id["kernel_trace"]["reason"]
        assert "p1-03-trace-live.json" in by_id["kernel_trace"]["reason"]
        assert by_id["ham"]["status"] == "supported"
        assert "Supervisor remains the default" in by_id["ham"]["reason"]
        assert "p1-04-ham-live.json" in by_id["ham"]["reason"]
        assert by_id["cpu_load"]["status"] == "disabled"
        assert "orchestrator allowlist" in by_id["cpu_load"]["reason"]
        assert by_id["sensor_fault"]["status"] == "disabled"
        assert by_id["ai_llm"]["status"] == "disabled"
        assert "rule_based" in by_id["ai_llm"]["reason"]
        assert by_id["resource_manager"]["status"] == "supported"
        assert "operator-granted ability" in by_id["resource_manager"]["reason"]
        assert "p2-02-resmgr-live.json" in by_id["resource_manager"]["reason"]
        assert by_id["multi_target"]["status"] == "disabled"
        assert payload["recovery"]["active"] == "supervisor"
        backends = {item["id"]: item for item in payload["recovery"]["backends"]}
        assert backends["supervisor"]["status"] == "enabled"
        assert backends["supervisor"]["active"] is True
        assert backends["ham"]["status"] == "supported"
        assert backends["ham"]["active"] is False

    baseline = repo.get("baseline")
    experiments_root = Path(__file__).resolve().parents[2] / "experiments"
    cpu_experiment = c.load_experiment_yaml(
        (experiments_root / "cpu-load.yaml").read_bytes()
    )
    sensor_experiment = c.load_experiment_yaml(
        (experiments_root / "sensor-fault.yaml").read_bytes()
    )
    extended = orchestrator.ScenarioRepository(
        root,
        scenarios={
            **{item.scenario_id: item for item in repo.list()},
            "cpu-load": dataclasses.replace(
                baseline,
                scenario_id="cpu-load",
                experiment=cpu_experiment,
                source_path="experiments/cpu-load.yaml",
            ),
            "sensor-fault": dataclasses.replace(
                baseline,
                scenario_id="sensor-fault",
                experiment=sensor_experiment,
                source_path="experiments/sensor-fault.yaml",
            ),
        },
    )
    app, _ = _app(tmp_path, repository=extended)
    with TestClient(app) as client:
        payload = client.get("/api/v1/capabilities").json()
        by_id = {item["id"]: item for item in payload["capabilities"]}
        assert by_id["cpu_load"]["status"] == "enabled"
        assert by_id["cpu_load"]["scenario_ids"] == ["cpu-load"]
        assert by_id["sensor_fault"]["status"] == "enabled"
        assert by_id["sensor_fault"]["scenario_ids"] == ["sensor-fault"]


class _Provider:
    """Local test provider; it records calls and never uses the network."""

    name = "fake"

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, _prompt: str) -> str:
        self.calls += 1
        return json.dumps(
            {
                "probable_root_cause": "Provider-labelled test root cause.",
                "recovery_explanation": "Provider-labelled advisory recovery.",
                "supporting_evidence": [],
                "affected_components": ["fusion"],
                "confidence": {"level": "medium", "score": 0.5},
                "recommended_actions": ["Review the stored evidence."],
                "uncertainty": ["Provider output remains advisory."],
                "limitations": ["Host-only fake provider."],
            }
        )


def test_provider_is_off_by_default_and_enabled_only_explicitly(
    tmp_path: Path,
) -> None:
    provider = _Provider()
    client, run_id, _ = _completed_run(
        tmp_path, diagnosis_provider=provider, allow_external_diagnosis=False
    )
    try:
        payload = client.get(f"/api/v1/runs/{run_id}/diagnosis").json()
        assert payload["diagnosis"]["provenance"] == "rule_based"
        assert provider.calls == 0
        capabilities = client.get("/api/v1/capabilities").json()
        by_id = {item["id"]: item for item in capabilities["capabilities"]}
        assert by_id["ai_llm"]["status"] == "disabled"
    finally:
        client.__exit__(None, None, None)

    provider = _Provider()
    client, run_id, _ = _completed_run(
        tmp_path,
        diagnosis_provider=provider,
        allow_external_diagnosis=True,
    )
    try:
        payload = client.get(f"/api/v1/runs/{run_id}/diagnosis").json()
        assert payload["diagnosis"]["provenance"] == "llm:fake"
        assert provider.calls == 1
        capabilities = client.get("/api/v1/capabilities").json()
        by_id = {item["id"]: item for item in capabilities["capabilities"]}
        assert by_id["ai_llm"]["status"] == "enabled"
    finally:
        client.__exit__(None, None, None)


def _batch_document(batch_id: str | None = None) -> dict:
    return {
        "schema_version": 1,
        "kind": "batch-result",
        "batch_id": batch_id or str(uuid.uuid4()),
        "started_at": "2026-12-06T00:00:00+00:00",
        "finished_at": "2026-12-06T00:01:00+00:00",
        "suite": {"schema_version": 1, "name": "p0-regression"},
        "backend": {
            "data_mode": "replay",
            "transport": "fixture",
            "build_id": None,
            "source_revision": None,
        },
        "data_mode": "replay",
        "verification_scope": "HOST_ONLY",
        "host_only": True,
        "verifier": {"host_version": "test"},
        "cancelled": False,
        "cancel_reason": None,
        "entries": [
            {
                "entry_id": "p0-crash-protected",
                "scenario_id": "fusion-crash",
                "mode": "protected",
                "rounds": 1,
                "verdict": "PASS",
                "expectation_met": True,
                "aggregate": {
                    "metrics": {
                        "control.deadline_miss_rate": {
                            "n": 1,
                            "mean": "0",
                            "median": "0",
                            "p95": "0",
                            "min": "0",
                            "max": "0",
                        }
                    }
                },
                "runs": [],
            }
        ],
        "summary": {
            "entries": 1,
            "verdicts": {
                "PASS": 1,
                "FAIL": 0,
                "INVALID": 0,
                "BLOCKED": 0,
                "CANCELLED": 0,
            },
        },
        "baseline": None,
        "exit_code": 0,
    }


def test_batches_are_read_only_and_validated(tmp_path: Path) -> None:
    batches = tmp_path / "artifacts" / "batches"
    batches.mkdir(parents=True)
    document = _batch_document()
    (batches / "batch.json").write_text(
        json.dumps(document), encoding="utf-8"
    )
    (batches / "broken.json").write_text("{not json", encoding="utf-8")
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        listing = client.get("/api/v1/batches")
        assert listing.status_code == 200
        body = listing.json()
        assert body["count"] == 1
        assert body["directory"] == "artifacts/batches"
        assert body["batches"][0]["batch_id"] == document["batch_id"]
        assert body["batches"][0]["suite"] == "p0-regression"
        assert body["batches"][0]["data_mode"] == "replay"
        assert body["invalid"][0]["file"] == "broken.json"

        detail = client.get(f"/api/v1/batches/{document['batch_id']}")
        assert detail.status_code == 200
        returned = detail.json()
        assert returned["batch_id"] == document["batch_id"]
        assert returned["file"] == "batch.json"
        assert returned["entries"][0]["entry_id"] == "p0-crash-protected"

        unknown = client.get(f"/api/v1/batches/{uuid.uuid4()}")
        assert unknown.status_code == 404
        assert _error(unknown)["code"] == "NOT_FOUND"
        invalid = client.get("/api/v1/batches/not-a-uuid")
        assert invalid.status_code == 400
        assert _error(invalid)["code"] == "INVALID_REQUEST"


def test_unknown_run_and_invalid_id_use_the_frozen_error_shape(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        unknown = client.get(f"/api/v1/runs/{uuid.uuid4()}/integrity")
        assert unknown.status_code == 404
        assert _error(unknown)["code"] == "NOT_FOUND"
        invalid = client.get("/api/v1/runs/not-a-run/causality")
        assert invalid.status_code == 400
        assert _error(invalid)["code"] == "INVALID_REQUEST"
        unknown_export = client.get(
            f"/api/v1/runs/{uuid.uuid4()}/report/export"
        )
        assert unknown_export.status_code == 404


HISTORICAL_REPLAY = (
    Path(__file__).resolve().parents[2]
    / "artifacts"
    / "runs"
    / "a937d167-7e31-4b15-ba37-014db749d5ac"
)


@pytest.mark.skipif(
    not HISTORICAL_REPLAY.is_dir(),
    reason="retained replay artifact is not present in this checkout",
)
def test_retained_replay_artifact_end_to_end() -> None:
    """Exercise the read-only surface on one retained real QNX replay run."""
    root = HISTORICAL_REPLAY.parents[2]
    backend = FakeBackend()
    manager = orchestrator.RunManager(root, backend, db_path=Path(":memory:"))
    app = api.create_app(manager=manager)
    with TestClient(app) as client:
        run_id = HISTORICAL_REPLAY.name
        integrity = client.get(f"/api/v1/runs/{run_id}/integrity").json()
        assert integrity["data_mode"] == "replay"
        assert integrity["status"] == "COMPLETE"
        assert integrity["run"]["verdict"] == "PASS"
        assert integrity["warnings"] == []

        graph = client.get(f"/api/v1/runs/{run_id}/causality").json()["graph"]
        assert graph["run_id"] == run_id
        assert graph["integrity"] == "complete"
        assert graph["summary"]["node_count"] > 0
        assert graph["summary"]["edge_count"] > 0

        diagnosis = client.get(f"/api/v1/runs/{run_id}/diagnosis").json()
        assert diagnosis["diagnosis"]["provenance"] == "rule_based"
        assert diagnosis["data_mode"] == "replay"

        export = client.get(
            f"/api/v1/runs/{run_id}/report/export?format=json"
        ).json()
        assert export["report"]["run_id"] == run_id
        assert export["provenance"]["labels"] == ["REPLAY"]
        assert export["report"]["verdict"] == "PASS"
        assert export["integrity"]["complete"] is True


def _overhead_receipt() -> dict:
    """Minimal receipt shaped like artifacts/baseline/p0-g3/p1-07-overhead.json."""
    return {
        "schema_version": 1,
        "case": "p1-07-overhead",
        "classification": "LIVE_QNX",
        "result": "PASS",
        "session": "20261206T090724Z-b89da89a",
        "build_id": "20261206T084503Z-ef972fb7",
        "source_revision": "ab65400a226da8b14281b94eb234ecb18027f10f",
        "started_utc": "2026-12-06T09:07:24+00:00",
        "finished_utc": "2026-12-06T09:20:00+00:00",
        "protocol": {
            "rounds": 8,
            "configs": ["local-telemetry-off", "local-telemetry-on"],
            "statistics": {
                "comparison": (
                    "2000-iteration bootstrap over run-level medians, 95% "
                    "percentile CI, seed 20261206; not distinguishable when "
                    "the CI includes zero"
                )
            },
            "workload": {"experiment": "experiments/baseline.yaml"},
        },
        "aggregates": {
            "local-telemetry-off": {
                "runs_recorded": 8,
                "runs_passed": 8,
                "metrics": {
                    "control.latency_p50_us": {
                        "n": 8,
                        "median": "960",
                        "p95": "1433",
                        "min": "510",
                        "max": "1433",
                    }
                },
            },
            "local-telemetry-on": {
                "runs_recorded": 8,
                "runs_passed": 8,
                "metrics": {
                    "control.latency_p50_us": {
                        "n": 8,
                        "median": "1205",
                        "p95": "1364",
                        "min": "680",
                        "max": "1364",
                    }
                },
            },
        },
        "comparisons": {
            "telemetry": {
                "baseline_config": "local-telemetry-off",
                "treatment_config": "local-telemetry-on",
                "baseline_runs": 8,
                "treatment_runs": 8,
                "metrics": {
                    "control.latency_p50_us": {
                        "n_baseline": 8,
                        "n_treatment": 8,
                        "median_difference": 245.0,
                        "ci95_low": -116.0,
                        "ci95_high": 676.5,
                        "distinguishable": False,
                        "note": (
                            "not distinguishable inside run-to-run noise "
                            "(95% bootstrap CI includes 0)"
                        ),
                    }
                },
            }
        },
        "limitations": [
            "VM wall-clock and scheduler timing is not a hard real-time "
            "guarantee; differences inside run-to-run noise are reported as "
            "not distinguishable."
        ],
        "checks": {"planned_runs_recorded": True, "all_runs_passed": True},
    }


def test_overhead_benchmark_endpoint_reads_only_the_fixed_receipt(
    tmp_path: Path,
) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        missing = client.get("/api/v1/benchmarks/p1-07-overhead")
        assert missing.status_code == 404
        assert _error(missing)["code"] == "BENCHMARK_UNAVAILABLE"
        assert _error(missing)["retryable"] is False

    receipt = tmp_path / "artifacts/baseline/p0-g3/p1-07-overhead.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(json.dumps(_overhead_receipt()), encoding="utf-8")

    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        response = client.get("/api/v1/benchmarks/p1-07-overhead")
        assert response.status_code == 200
        body = response.json()
        assert body["benchmark_id"] == "p1-07-overhead"
        assert body["classification"] == "LIVE_QNX"
        assert body["receipt"] == "artifacts/baseline/p0-g3/p1-07-overhead.json"
        assert [item["id"] for item in body["configurations"]] == [
            "local-telemetry-off",
            "local-telemetry-on",
        ]
        assert (
            body["configurations"][1]["samples"]["control.latency_p50_us"]["median"]
            == "1205"
        )
        assert body["configurations"][1]["samples"]["control.latency_p50_us"]["n"] == 8

        metric = body["comparisons"][0]["metrics"][0]
        assert metric["metric"] == "control.latency_p50_us"
        assert metric["baseline_median"] == "960"
        assert metric["treatment_median"] == "1205"
        assert metric["median_difference"] == 245.0
        assert metric["ci95_low"] == -116.0
        assert metric["ci95_high"] == 676.5
        assert metric["distinguishable"] is False
        assert metric["note"] == (
            "not distinguishable inside run-to-run noise "
            "(95% bootstrap CI includes 0)"
        )
        assert body["limitations"][0].startswith("VM wall-clock")

        # There is no user-supplied path: other names and traversal do not route.
        assert (
            client.get("/api/v1/benchmarks/other.json").status_code == 404
        )
        assert (
            client.get("/api/v1/benchmarks/%2e%2e%2fp1-07-overhead").status_code
            == 404
        )

    # A corrupt fixed receipt is refused, not partially served.
    receipt.write_text("{not json", encoding="utf-8")
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        corrupt = client.get("/api/v1/benchmarks/p1-07-overhead")
        assert corrupt.status_code == 404
        assert _error(corrupt)["code"] == "BENCHMARK_UNAVAILABLE"
