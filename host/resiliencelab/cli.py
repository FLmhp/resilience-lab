"""Command-line entry points for the ResilienceLab host.

The canonical wrappers are ``scripts/rl.ps1 run|compare|report|replay|serve``;
direct invocation is also supported::

    .\\.venv\\Scripts\\python.exe -m resiliencelab.cli run \\
        --config experiments/fusion-crash.yaml --mode protected

Exit codes follow the Windows plan: ``0`` completed + PASS, ``1`` FAIL,
``2`` INVALID/execution failure, ``3`` blocked environment and ``64`` bad
arguments.  A machine-readable summary is printed as the final
``RL_RESULT <json>`` line; run evidence paths are relative to the repo root.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__, batch, orchestrator
from .orchestrator import (
    InvalidRequest,
    OrchestratorError,
    RunManager,
    ScenarioRepository,
    TargetBlocked,
    TargetUnavailable,
)

__all__ = ["main"]

_ROOT = Path(__file__).resolve().parents[2]


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # noqa: D401 - argparse contract
        self.exit(64, f"invalid arguments: {message}\n")


def _print_result(payload: dict[str, Any]) -> None:
    print("RL_RESULT " + json.dumps(payload, sort_keys=True, ensure_ascii=False))


def _relative(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def _manager(
    root: Path, backend: Any | None, scenarios: ScenarioRepository | None
) -> RunManager:
    if backend is None:
        from .live import default_backend

        backend = default_backend(root)
    return RunManager(root, backend, scenarios=scenarios)


def _scenario_from_option(
    repo: ScenarioRepository, value: str
) -> orchestrator.Scenario:
    normalized = value.replace("\\", "/")
    if normalized in orchestrator.SCENARIO_FILES:
        return repo.get(normalized)
    path = Path(normalized)
    if path.is_absolute() or ".." in path.parts:
        raise InvalidRequest("config must stay under the repo experiments/ directory")
    if len(path.parts) != 2 or path.parts[0] != "experiments":
        raise InvalidRequest("config must be experiments/<allowlisted>.yaml")
    for scenario_id, filename in orchestrator.SCENARIO_FILES.items():
        if filename == path.parts[1]:
            return repo.get(scenario_id)
    raise InvalidRequest("config is not an allowlisted experiment")


def _exit_for_run(session: orchestrator.RunSession) -> int:
    if session.state is orchestrator.c.RunState.COMPLETED:
        return 0 if session.verdict is orchestrator.c.Verdict.PASS else 1
    if session.error_code in {"TARGET_UNAVAILABLE", "TARGET_BLOCKED"}:
        return 3
    return 2


def _run_summary(
    manager: RunManager, session: orchestrator.RunSession
) -> dict[str, Any]:
    view = session.snapshot()
    return {
        "action": "run",
        "run_id": session.run_id,
        "state": session.state.value,
        "verdict": session.verdict.value,
        "mode": session.mode.value,
        "data_mode": session.data_mode,
        "scenario_id": session.scenario_id,
        "config_hash": orchestrator.c.config_hash(session.experiment),
        "build_id": manager.build_id(),
        "source_revision": manager.source_revision(),
        "reasons": list(session.reasons),
        "events": {
            "count": view["events"]["count"],
            "sha256": view["events"]["sha256"],
            "raw_sha256": view["events"]["raw_sha256"],
            "path": _relative(manager.root, session.paths.file("events.ndjson")),
        },
        "report": (
            None
            if session.report is None
            else {
                "json": _relative(manager.root, session.paths.file("report.json")),
                "html": _relative(manager.root, session.paths.file("report.html")),
                "sha256": session.report_sha256,
                "html_sha256": session.html_sha256,
            }
        ),
        "exit_code": _exit_for_run(session),
    }


def _cmd_run(args: argparse.Namespace, manager: RunManager) -> int:
    scenario = _scenario_from_option(manager.scenarios, args.config)
    resolved = manager.scenarios.resolve(scenario.scenario_id, orchestrator.c.Mode(args.mode) if args.mode else None)
    session = manager.start_run(
        resolved,
        timeout_s=args.timeout_seconds,
        async_run=False,
    )
    summary = _run_summary(manager, session)
    print(
        f"run {session.run_id}: state={session.state.value} "
        f"verdict={session.verdict.value} mode={session.mode.value} "
        f"data_mode={session.data_mode}"
    )
    if summary["report"]:
        print(f"report: {summary['report']['json']} / {summary['report']['html']}")
    _print_result(summary)
    return int(summary["exit_code"])


def _cmd_compare(args: argparse.Namespace, manager: RunManager) -> int:
    scenario = _scenario_from_option(manager.scenarios, args.config)
    resolved = manager.scenarios.resolve(scenario.scenario_id, orchestrator.c.Mode.PROTECTED)
    job = manager.start_comparison(resolved, rounds=args.rounds)
    expected = 2 * args.rounds * (resolved.experiment.run.duration_ms / 1000.0 + 30.0) + 60.0
    if not job.done.wait(timeout=min(expected, 1800.0)):
        print("compare: timed out waiting for queued runs", file=sys.stderr)
        _print_result(
            {
                "action": "compare",
                "comparison_id": job.comparison_id,
                "state": "TIMEOUT",
                "exit_code": 2,
            }
        )
        return 2
    summary = {
        "action": "compare",
        "comparison_id": job.comparison_id,
        "state": job.state,
        "overall_verdict": job.overall_verdict,
        "scenario_id": scenario.scenario_id,
        "rounds": args.rounds,
        "run_ids": list(job.run_ids),
        "config_hash": orchestrator.c.config_hash(scenario.experiment),
        "build_id": manager.build_id(),
        "source_revision": manager.source_revision(),
        "comparison": _relative(
            manager.root,
            manager.comparisons_root / job.comparison_id / "comparison.json",
        ),
        "error": job.error,
        "exit_code": 0,
    }
    if job.error or job.state != "COMPLETED":
        summary["exit_code"] = 2
    elif job.overall_verdict == "FAIL":
        summary["exit_code"] = 1
    elif job.overall_verdict != "PASS":
        summary["exit_code"] = 2
    print(
        f"comparison {job.comparison_id}: state={job.state} "
        f"verdict={job.overall_verdict} runs={len(job.run_ids)}"
    )
    _print_result(summary)
    return int(summary["exit_code"])


def _cmd_report(args: argparse.Namespace, manager: RunManager) -> int:
    view = manager.get_run(args.run_id)
    if not view.get("report", {}).get("available"):
        print("report: not available for this run", file=sys.stderr)
        _print_result(
            {
                "action": "report",
                "run_id": args.run_id,
                "state": view.get("state"),
                "error": "REPORT_NOT_READY",
                "exit_code": 2,
            }
        )
        return 2
    path, _media = manager.report_file(args.run_id, args.format)
    summary = {
        "action": "report",
        "run_id": args.run_id,
        "data_mode": view.get("data_mode"),
        "state": view.get("state"),
        "verdict": view.get("verdict"),
        "format": args.format,
        "path": _relative(manager.root, path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "exit_code": 0,
    }
    print(f"report {args.run_id}: {summary['path']} sha256={summary['sha256']}")
    _print_result(summary)
    return 0


def _cmd_replay(args: argparse.Namespace, manager: RunManager) -> int:
    result = orchestrator.replay_run(manager, args.run_id)
    exit_code = 0
    if not result["identical"]:
        exit_code = 2
    elif result["verdict"] == "FAIL":
        exit_code = 1
    elif result["verdict"] not in {"PASS", "FAIL"}:
        exit_code = 2
    summary = {
        "action": "replay",
        **result,
        "build_id": manager.build_id(),
        "source_revision": manager.source_revision(),
        "exit_code": exit_code,
    }
    print(
        f"replay {args.run_id}: verdict={result['verdict']} "
        f"identical={result['identical']} data_mode=replay"
    )
    _print_result(summary)
    return exit_code


def _print_batch_round(item: dict[str, Any]) -> None:
    print(
        f"batch entry {item['entry_id']} round {item['round']}/{item['rounds']}: "
        f"{item['verdict']} run={item['run_id']} data_mode={item['data_mode']}"
    )


def _check_batch_backend(args: argparse.Namespace, manager: RunManager) -> None:
    if args.backend is None:
        return
    actual = str(getattr(manager.backend, "data_mode", "unknown"))
    if args.backend != actual:
        raise InvalidRequest(
            f"--backend {args.backend} does not match the active {actual} backend"
        )


def _batch_path(result: dict[str, Any]) -> str:
    output = result.get("output") or {}
    directory = str(output.get("directory") or ".")
    filename = str(output.get("file") or "")
    return filename if directory in {".", ""} else f"{directory}/{filename}"


def _cmd_batch(args: argparse.Namespace, manager: RunManager) -> int:
    _check_batch_backend(args, manager)
    if args.compare is not None:
        if args.baseline is not None:
            raise InvalidRequest("--baseline is only valid with --suite")
        comparison = batch.compare_batch_files(args.compare[0], args.compare[1])
        written = None
        if args.output is not None:
            target = batch.output_path(
                args.output, args.name or "batch-comparison.json"
            )
            batch.write_document(target, comparison)
            written = _relative(manager.root, target)
        summary = {
            "action": "batch",
            "mode": "compare",
            "comparable": comparison["comparable"],
            "reason": comparison["reason"],
            "data_mode": comparison["data_mode"],
            "path": written,
            "summary": comparison["summary"],
            "exit_code": int(comparison["exit_code"]),
        }
        print(
            f"batch comparison: comparable={summary['comparable']} "
            f"entries={comparison['summary']['entries']} "
            f"exit={summary['exit_code']}"
        )
        _print_result(summary)
        return int(summary["exit_code"])
    if args.suite is None:
        raise InvalidRequest("batch needs --suite or --compare")
    if args.output is None:
        raise InvalidRequest("batch --suite requires --output")
    result = batch.run_suite_file(
        manager,
        args.suite,
        output_dir=args.output,
        filename=args.name or "batch.json",
        baseline=args.baseline,
        on_round=_print_batch_round,
    )
    path = _batch_path(result)
    summary = {
        "action": "batch",
        "mode": "suite",
        "batch_id": result["batch_id"],
        "suite": result["suite"]["name"],
        "data_mode": result["data_mode"],
        "verification_scope": result["verification_scope"],
        "cancelled": result["cancelled"],
        "baseline": (
            None
            if result["baseline"] is None
            else {
                "comparable": result["baseline"]["comparable"],
                "reason": result["baseline"]["reason"],
            }
        ),
        "entries": [
            {
                "entry_id": item["entry_id"],
                "expect": item["expect"],
                "verdict": item["verdict"],
                "expectation_met": item["expectation_met"],
            }
            for item in result["entries"]
        ],
        "summary": result["summary"],
        "path": path,
        "build_id": manager.build_id(),
        "source_revision": manager.source_revision(),
        "exit_code": int(result["exit_code"]),
    }
    print(
        f"batch {result['batch_id']}: entries={summary['summary']['entries']} "
        f"verdicts={summary['summary']['verdicts']} "
        f"scope={result['verification_scope']} exit={summary['exit_code']}"
    )
    _print_result(summary)
    return int(summary["exit_code"])


def _commands() -> argparse.ArgumentParser:
    parser = _Parser(prog="resiliencelab", allow_abbrev=False)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="action", required=True)

    run = sub.add_parser("run", allow_abbrev=False)
    run.add_argument("--config", required=True)
    run.add_argument("--mode", choices=("protected", "unprotected"), default=None)
    run.add_argument("--timeout-seconds", type=float, default=None)
    run.set_defaults(handler=_cmd_run)

    compare = sub.add_parser("compare", allow_abbrev=False)
    compare.add_argument("--config", required=True)
    compare.add_argument("--rounds", type=int, default=3)
    compare.set_defaults(handler=_cmd_compare)

    report = sub.add_parser("report", allow_abbrev=False)
    report.add_argument("--run-id", required=True)
    report.add_argument("--format", choices=("json", "html"), default="json")
    report.set_defaults(handler=_cmd_report)

    replay = sub.add_parser("replay", allow_abbrev=False)
    replay.add_argument("--run-id", required=True)
    replay.set_defaults(handler=_cmd_replay)

    batch_parser = sub.add_parser("batch", allow_abbrev=False)
    batch_group = batch_parser.add_mutually_exclusive_group(required=True)
    batch_group.add_argument("--suite")
    batch_group.add_argument(
        "--compare",
        nargs=2,
        metavar=("BASELINE", "CURRENT"),
        help="compare two previous batch result JSON documents",
    )
    batch_parser.add_argument("--output")
    batch_parser.add_argument("--name", default=None)
    batch_parser.add_argument("--baseline", default=None)
    batch_parser.add_argument(
        "--backend",
        choices=("live", "replay", "fake"),
        default=None,
        help="must match the active backend; the CLI only creates live backends",
    )
    batch_parser.set_defaults(handler=_cmd_batch)

    serve = sub.add_parser("serve", allow_abbrev=False)
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(handler=None)

    doctor = sub.add_parser("doctor", allow_abbrev=False)
    doctor.set_defaults(handler=None)
    return parser


def _serve(manager: RunManager, port: int) -> int:
    if not 1 <= port <= 65535:
        raise InvalidRequest("port must be between 1 and 65535")
    from .api import create_app

    app = create_app(manager=manager)
    try:
        import uvicorn
    except ImportError:
        print("serve: uvicorn is not installed", file=sys.stderr)
        return 3
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    print(f"RL_SERVE http://127.0.0.1:{port}", flush=True)
    try:
        server.run()
    finally:
        manager.close()
    return 0


def _doctor(manager: RunManager) -> int:
    health = manager.probe_target()
    scenarios = [item.to_dict() for item in manager.scenarios.list()]
    payload = {
        "action": "doctor",
        "host": "resiliencelab",
        "version": __version__,
        "data_mode": manager.backend.data_mode,
        "target": health,
        "scenarios": scenarios,
        "build_id": manager.build_id(),
        "source_revision": manager.source_revision(),
        "exit_code": 0 if health.get("state") == "CONNECTED" else 3,
    }
    print(
        f"doctor: target={health.get('state')} data_mode={manager.backend.data_mode} "
        f"scenarios={len(scenarios)} build={manager.build_id()}"
    )
    _print_result(payload)
    return int(payload["exit_code"])


def main(
    argv: Sequence[str] | None = None,
    *,
    root: Path | None = None,
    backend: Any | None = None,
    scenarios: ScenarioRepository | None = None,
) -> int:
    """Run one host CLI action and return its documented exit code."""
    parser = _commands()
    args = parser.parse_args(None if argv is None else list(argv))
    base = Path(root or _ROOT).resolve()
    manager: RunManager | None = None
    try:
        manager = _manager(base, backend, scenarios)
        if args.action == "serve":
            return _serve(manager, args.port)
        if args.action == "doctor":
            return _doctor(manager)
        if args.action == "run":
            return _cmd_run(args, manager)
        if args.action == "compare":
            return _cmd_compare(args, manager)
        if args.action == "report":
            return _cmd_report(args, manager)
        if args.action == "replay":
            return _cmd_replay(args, manager)
        if args.action == "batch":
            return _cmd_batch(args, manager)
        raise InvalidRequest(f"unknown action {args.action!r}")
    except InvalidRequest as exc:
        print(f"argument error: {exc}", file=sys.stderr)
        _print_result({"action": args.action, "error": exc.code, "message": str(exc), "exit_code": 64})
        return 64
    except (TargetBlocked, TargetUnavailable) as exc:
        print(f"blocked: {exc.code}: {exc}", file=sys.stderr)
        _print_result({"action": args.action, "error": exc.code, "message": str(exc), "exit_code": 3})
        return 3
    except OrchestratorError as exc:
        print(f"error: {exc.code}: {exc}", file=sys.stderr)
        _print_result({"action": args.action, "error": exc.code, "message": str(exc), "exit_code": 2})
        return 2
    finally:
        if manager is not None and args.action != "serve":
            manager.close()


if __name__ == "__main__":
    raise SystemExit(main())
