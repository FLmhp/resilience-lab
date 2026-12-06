"""Host-only tests for the T08 CLI exit codes and summaries."""

from __future__ import annotations

import json
from pathlib import Path

from resiliencelab import cli

from t08_fixtures import FakeBackend, make_repository


def _run(tmp_path: Path, argv: list[str], backend=None, capsys=None):
    repo = make_repository(tmp_path)
    code = cli.main(
        argv,
        root=tmp_path,
        backend=backend or FakeBackend(),
        scenarios=repo,
    )
    return code


def _last_result(capsys) -> dict:
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("RL_RESULT ")]
    assert lines
    return json.loads(lines[-1][len("RL_RESULT ") :])


def test_cli_run_writes_report_and_returns_zero(tmp_path: Path, capsys) -> None:
    code = _run(
        tmp_path,
        ["run", "--config", "experiments/fusion-crash.yaml", "--mode", "protected"],
        capsys=capsys,
    )
    assert code == 0
    result = _last_result(capsys)
    assert result["state"] == "COMPLETED"
    assert result["verdict"] == "PASS"
    assert result["data_mode"] == "replay"
    assert result["report"]["json"].startswith("artifacts/runs/")
    assert (tmp_path / result["report"]["json"]).is_file()
    assert (tmp_path / result["report"]["html"]).is_file()


def test_cli_rejects_paths_outside_experiments(tmp_path: Path, capsys) -> None:
    assert _run(
        tmp_path,
        ["run", "--config", "C:/Windows/win.ini"],
        capsys=capsys,
    ) == 64
    assert _run(
        tmp_path,
        ["run", "--config", "experiments/../../secret.yaml"],
        capsys=capsys,
    ) == 64


def test_cli_report_and_replay(tmp_path: Path, capsys) -> None:
    assert _run(
        tmp_path,
        ["run", "--config", "fusion-crash"],
        capsys=capsys,
    ) == 0
    run_id = _last_result(capsys)["run_id"]
    assert _run(
        tmp_path,
        ["report", "--run-id", run_id, "--format", "html"],
        capsys=capsys,
    ) == 0
    report = _last_result(capsys)
    assert report["format"] == "html"
    assert report["sha256"]
    assert _run(
        tmp_path,
        ["replay", "--run-id", run_id],
        capsys=capsys,
    ) == 0
    replay = _last_result(capsys)
    assert replay["data_mode"] == "replay"
    assert replay["identical"] is True


def test_cli_compare_returns_zero_for_passing_pair(tmp_path: Path, capsys) -> None:
    code = _run(
        tmp_path,
        ["compare", "--config", "experiments/fusion-crash.yaml", "--rounds", "1"],
        capsys=capsys,
    )
    assert code == 0
    result = _last_result(capsys)
    assert result["state"] == "COMPLETED"
    assert result["overall_verdict"] == "PASS"
    assert len(result["run_ids"]) == 2


def test_cli_report_unknown_run_is_two(tmp_path: Path, capsys) -> None:
    assert _run(
        tmp_path,
        ["report", "--run-id", "11111111-2222-4333-8444-555555555555"],
        capsys=capsys,
    ) == 2


def test_cli_blocks_when_target_unavailable(tmp_path: Path, capsys) -> None:
    from t08_fixtures import FailingBackend

    assert _run(
        tmp_path,
        ["run", "--config", "fusion-crash"],
        backend=FailingBackend(),
        capsys=capsys,
    ) == 3
