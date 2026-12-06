"""FastAPI contract tests for the frozen v1 REST/SSE surface (HOST_ONLY)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from resiliencelab import api, contracts as c

from t08_fixtures import FailingBackend, FakeBackend, make_repository


def _app(tmp_path: Path, backend=None):
    repo = make_repository(tmp_path)
    app = api.create_app(
        tmp_path, backend=backend or FakeBackend(), scenarios=repo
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
    assert isinstance(body["error"]["code"], str)
    assert isinstance(body["error"]["retryable"], bool)
    return body["error"]


def test_health_and_scenarios_label_data_mode(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        health = client.get("/api/v1/health").json()
        assert health["host"] == "resiliencelab"
        assert health["data_mode"] == "replay"
        assert health["target"]["state"] == "CONNECTED"
        assert "sse" in health["capabilities"]
        scenarios = client.get("/api/v1/scenarios").json()
        assert scenarios["schema_version"] == 1
        assert [item["scenario_id"] for item in scenarios["scenarios"]] == [
            "baseline",
            "fusion-crash",
            "fusion-delay",
        ]


def test_run_report_and_cursor_paging(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/runs", json={"scenario_id": "fusion-crash", "mode": "protected"}
        )
        assert response.status_code == 202
        run_id = response.json()["run_id"]
        assert response.json()["data_mode"] == "replay"
        view = _wait(client, run_id)
        assert view["state"] == "COMPLETED"
        assert view["verdict"] == "PASS"
        assert view["data_mode"] == "replay"
        assert view["report"]["available"] is True

        report = client.get(f"/api/v1/runs/{run_id}/report?format=json")
        assert report.status_code == 200
        assert report.headers["content-type"].startswith("application/json")
        payload = report.json()
        assert payload["run_id"] == run_id
        assert payload["verdict"] == "PASS"
        html = client.get(f"/api/v1/runs/{run_id}/report?format=html")
        assert html.status_code == 200
        assert html.headers["content-type"].startswith("text/html")
        assert "replay" in html.text
        assert payload["config_hash"] in html.text

        first = client.get(f"/api/v1/runs/{run_id}/events?cursor=0&limit=5").json()
        assert len(first["events"]) == 5
        assert first["next_cursor"] == 5
        assert first["has_more"] is True
        second = client.get(
            f"/api/v1/runs/{run_id}/events?cursor=5&limit=5"
        ).json()
        ids = {item["event"]["event_id"] for item in first["events"]}
        ids |= {item["event"]["event_id"] for item in second["events"]}
        assert len(ids) == 10
        assert second["events"][0]["cursor"] == 5


@pytest.mark.parametrize("cursor", [0, 100])
def test_sse_stream_and_last_event_id_resume(tmp_path: Path, cursor: int) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        run_id = client.post(
            "/api/v1/runs", json={"scenario_id": "fusion-crash"}
        ).json()["run_id"]
        _wait(client, run_id)
        full = client.get(f"/api/v1/runs/{run_id}/stream")
        assert full.status_code == 200
        assert full.headers["content-type"].startswith("text/event-stream")
        assert full.text.count("event: run_event") > 0
        assert "event: end" in full.text
        event_ids = [line for line in full.text.splitlines() if line.startswith("id: ")]
        assert event_ids[cursor] == f"id: {cursor}"
        for resume, start in (
            ({"headers": {"Last-Event-ID": str(cursor)}}, cursor + 1),
            ({"params": {"last_event_id": str(cursor)}}, cursor),
        ):
            resumed = client.get(f"/api/v1/runs/{run_id}/stream", **resume)
            resumed_ids = [
                line for line in resumed.text.splitlines() if line.startswith("id: ")
            ]
            assert resumed_ids == event_ids[start:]
            assert "event: end" in resumed.text


def test_stop_is_idempotent_and_cancel_never_pass(tmp_path: Path) -> None:
    backend = FakeBackend()
    backend.gate = __import__("threading").Event()
    app, _ = _app(tmp_path, backend)
    with TestClient(app) as client:
        run_id = client.post(
            "/api/v1/runs", json={"scenario_id": "fusion-crash"}
        ).json()["run_id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if client.get(f"/api/v1/runs/{run_id}").json()["state"] == "RUNNING":
                break
            time.sleep(0.02)
        first = client.post(f"/api/v1/runs/{run_id}/stop")
        second = client.post(f"/api/v1/runs/{run_id}/stop")
        assert first.status_code == second.status_code == 200
        assert first.json()["stop_requested"] is True
        backend.gate.set()
        view = _wait(client, run_id)
        assert view["state"] == "ABORTED"
        assert view["verdict"] != "PASS"
        third = client.post(f"/api/v1/runs/{run_id}/stop")
        assert third.status_code == 200
        assert third.json()["state"] == "ABORTED"


def test_duplicate_submission_returns_409(tmp_path: Path) -> None:
    backend = FakeBackend()
    backend.gate = __import__("threading").Event()
    app, _ = _app(tmp_path, backend)
    with TestClient(app) as client:
        first = client.post("/api/v1/runs", json={"scenario_id": "fusion-crash"})
        assert first.status_code == 202
        second = client.post("/api/v1/runs", json={"scenario_id": "fusion-crash"})
        assert second.status_code == 409
        error = _error(second)
        assert error["code"] == "RUN_ACTIVE"
        assert error["retryable"] is True
        client.post(f"/api/v1/runs/{first.json()['run_id']}/stop")
        backend.gate.set()
        _wait(client, first.json()["run_id"])


def test_target_unavailable_returns_503(tmp_path: Path) -> None:
    app, _ = _app(tmp_path, FailingBackend())
    with TestClient(app) as client:
        health = client.get("/api/v1/health").json()
        assert health["target"]["state"] == "DISCONNECTED"
        response = client.post("/api/v1/runs", json={"scenario_id": "fusion-crash"})
        assert response.status_code == 503
        error = _error(response)
        assert error["code"] == "TARGET_UNAVAILABLE"
        assert error["retryable"] is True
        assert client.get("/api/v1/runs").json()["runs"] == []


@pytest.mark.parametrize(
    "payload",
    [
        {"scenario_id": "not-a-scenario"},
        {"scenario_id": "fusion-crash", "mode": "invalid"},
        {"config": "x" * 65_537},
        {"scenario_id": "fusion-crash", "config": {}},
        {},
    ],
)
def test_illegal_requests_are_400_and_start_no_fault(tmp_path: Path, payload) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        response = client.post("/api/v1/runs", json=payload)
        assert response.status_code == 400
        assert _error(response)["code"] == "INVALID_REQUEST"
        assert client.get("/api/v1/runs").json()["runs"] == []


def test_invalid_run_id_and_unknown_report(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        response = client.get("/api/v1/runs/not-a-uuid")
        assert response.status_code == 400
        assert _error(response)["code"] == "INVALID_REQUEST"
        missing = client.get(
            "/api/v1/runs/11111111-2222-4333-8444-555555555555/report"
        )
        assert missing.status_code == 404
        assert _error(missing)["code"] == "NOT_FOUND"
        bad_format = client.get(
            "/api/v1/runs/11111111-2222-4333-8444-555555555555/report?format=pdf"
        )
        assert bad_format.status_code == 400


def test_comparison_api(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/comparisons",
            json={"scenario_id": "fusion-crash", "rounds": 1},
        )
        assert response.status_code == 202
        comparison_id = response.json()["comparison_id"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            view = client.get(f"/api/v1/comparisons/{comparison_id}").json()
            if view.get("state") in {"COMPLETED", "ERROR"}:
                break
            time.sleep(0.05)
        assert view["state"] == "COMPLETED"
        assert view["overall_verdict"] == "PASS"
        assert len(view["round_rows"]) == 1
        assert view["aggregates"]["protected"]["metrics"]["control.valid_output_rate"]["n"] == 1


def test_no_secret_or_token_in_responses_or_run_metadata(tmp_path: Path) -> None:
    secret = "0123456789abcdef" * 4
    app, _ = _app(tmp_path)
    with TestClient(app) as client:
        run_id = client.post(
            "/api/v1/runs", json={"scenario_id": "fusion-crash"}
        ).json()["run_id"]
        _wait(client, run_id)
        for url in (
            f"/api/v1/runs/{run_id}",
            f"/api/v1/runs/{run_id}/report?format=json",
            "/api/v1/health",
        ):
            assert secret not in client.get(url).text
        metadata = (tmp_path / "artifacts" / "runs" / run_id / "run.json").read_text(
            encoding="utf-8"
        )
        assert secret not in metadata
        assert "token" not in metadata.casefold()


def test_openapi_document_matches_committed_file() -> None:
    committed = Path(__file__).resolve().parents[2] / "docs" / "openapi.json"
    assert committed.is_file(), "docs/openapi.json is missing"
    assert committed.read_text(encoding="utf-8") == api.openapi_text()
