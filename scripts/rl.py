"""Run ResilienceLab's allowlisted Windows environment actions."""

import argparse
import os
import re
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from rl_build import UnverifiedBuild, build, load_build
from rl_config import ConfigError, load_config
from rl_evidence import Evidence, write_json
from rl_host import doctor_host
from rl_sdk import SdkCheck, inspect_sdk
from rl_storage import BUILD_ID_RE, RUN_ID_RE
from rl_target import (
    FIX003_CASE,
    FIX004_CASE,
    FIX008_CASE,
    P1_07_CASE,
    T02_CASE,
    T03_CASE,
    T04_CASES,
    T06_CASE,
    T08_E2E_CASE,
    T12_CASES,
    WATCHDOG_CASE,
    deploy,
    integration,
    smoke,
)

ROOT = Path(__file__).resolve().parent.parent
SESSION = re.compile(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8}")
FUTURE_ACTIONS = ("demo",)
QEMU_CASE_ACTIONS = {
    "qemu-b01": "B01",
    "qemu-b02": "B02",
    "qemu-c01": "C01",
    "qemu-d01": "D01",
    "qemu-d02": "D02",
}
QEMU_ACTIONS = (
    "qemu-bringup",
    "qemu-pin",
    "qemu-deploy",
    "qemu-smoke",
    "qemu-c02",
    *QEMU_CASE_ACTIONS,
    "qemu-stop",
)
TARGET_ACTIONS = (
    "target-build",
    "target-deploy",
    "target-smoke",
    "target-storage",
    *QEMU_ACTIONS,
)
HOST_ACTIONS = ("host-test",)
UI_ACTIONS = ("ui-test",)
HOST_CLI_ACTIONS = ("run", "compare", "report", "replay", "serve")
INTEGRATION_CASES = (
    T02_CASE,
    WATCHDOG_CASE,
    T03_CASE,
    *T04_CASES,
    *T12_CASES,
    T06_CASE,
    T08_E2E_CASE,
    FIX003_CASE,
    FIX008_CASE,
    FIX004_CASE,
    P1_07_CASE,
)


class Parser(argparse.ArgumentParser):
    """Use the runner's argument-error exit code."""

    def error(self, message: str) -> None:
        """Reject invalid arguments without printing arbitrary values."""
        self.exit(64, "Usage: rl.py ACTION [--session ID] [--case CASE] "
                  "[--sdk-path PATH --env-script PATH --vm-dir PATH] "
                  "[--release BUILD_ID --run UUID --archive] "
                  "[--ref REF --matrix ID --tag-name NAME] [--verify DIR]\n"
                  "Invalid arguments. Use --help for accepted actions and options.\n")


def _new_session() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]


def _args(argv: list[str]) -> argparse.Namespace:
    parser = Parser(allow_abbrev=False)
    parser.add_argument("action", choices=("doctor", *TARGET_ACTIONS, *HOST_ACTIONS, *UI_ACTIONS,
                                           "integration", "matrix", "release-check", "package",
                                           *FUTURE_ACTIONS))
    parser.add_argument("--session", action="append")
    parser.add_argument("--case", action="append")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--cases", default=None)
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--release", default=None, action="append")
    parser.add_argument("--run", default=None, action="append")
    parser.add_argument("--archive", action="store_true")
    parser.add_argument("--approver", default=None)
    parser.add_argument("--ref", default=None)
    parser.add_argument("--matrix", default=None)
    parser.add_argument("--tag-name", default=None)
    parser.add_argument("--verify", default=None)
    for name in ("sdk-path", "env-script", "vm-dir"):
        parser.add_argument(f"--{name}", default=None, action="append")
    args = parser.parse_args(argv)
    if args.session is not None and (len(args.session) != 1 or not SESSION.fullmatch(args.session[0])):
        parser.error("invalid session ID")
    for name in ("sdk_path", "env_script", "vm_dir"):
        option = getattr(args, name)
        if option is not None and (len(option) != 1 or args.action not in {"doctor", "target-build"}):
            parser.error("invalid path override")
    if args.case is not None:
        if len(args.case) != 1 or args.action != "integration" or args.case[0] not in INTEGRATION_CASES:
            parser.error("invalid integration case")
    if args.action == "integration" and args.case is None:
        parser.error("integration requires --case")
    if args.action != "matrix" and (
        args.rounds != 3 or args.cases is not None or args.pilot
    ):
        parser.error("--rounds/--cases/--pilot are only valid for matrix")
    if args.action != "target-storage" and (
        args.release is not None or args.run is not None or args.archive
    ):
        parser.error("--release/--run/--archive are only valid for target-storage")
    if args.release is not None and (
        len(args.release) != 1
        or not BUILD_ID_RE.fullmatch(args.release[0])
    ):
        parser.error("invalid release ID")
    if args.run is not None and (
        len(args.run) > 32
        or len(set(args.run)) != len(args.run)
        or any(not RUN_ID_RE.fullmatch(value) for value in args.run)
    ):
        parser.error("invalid run ID")
    if args.action == "target-storage" and args.archive and args.run is None:
        parser.error("target-storage --archive requires --run")
    if args.approver is not None and (
        args.action != "qemu-pin"
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}", args.approver)
    ):
        parser.error("invalid --approver")
    package_options = (args.ref, args.matrix, args.tag_name, args.verify)
    if args.action != "package" and any(value is not None for value in package_options):
        parser.error("--ref/--matrix/--tag-name/--verify are only valid for package")
    if args.action == "package":
        if args.verify is not None:
            if not args.verify or "\x00" in args.verify or any(
                value is not None for value in (args.ref, args.matrix, args.tag_name)
            ):
                parser.error("invalid package verify arguments")
        else:
            if args.matrix is None or not BUILD_ID_RE.fullmatch(args.matrix):
                parser.error("package requires a valid --matrix")
            if args.ref is not None and (
                not args.ref
                or len(args.ref) > 200
                or args.ref.startswith("-")
                or any(character.isspace() or ord(character) < 32 for character in args.ref)
            ):
                parser.error("invalid --ref")
            if args.tag_name is not None and not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", args.tag_name
            ):
                parser.error("invalid --tag-name")
    return args


def _host_test(evidence: Evidence) -> int:
    """Run the repository host tests with this interpreter, labeled HOST_ONLY."""
    run = evidence.run(
        "T03",
        "host-tests",
        [sys.executable, "-m", "pytest", "-c", "host/pyproject.toml", "host/tests", "-q"],
        cwd=ROOT,
        timeout=300,
        command=["python", "-m", "pytest", "-c", "host/pyproject.toml", "host/tests", "-q"],
    )
    exit_text = "null" if run.code is None else str(run.code)
    if run.timed_out:
        label, code = "BLOCKED", 3
    elif run.code is None:
        label, code = "BLOCKED", 3
    elif run.code == 0:
        label, code = "PASS", 0
    else:
        label, code = "FAIL", 2
    print(f"host-test: {label} (HOST_ONLY, pytest exit {exit_text}, evidence {run.path})")
    try:
        evidence.record(
            "T03",
            "host-test-result",
            ["rl.py", "host-test"],
            code,
            f"HOST_ONLY\nresult={label}\npytest_exit={exit_text}\nevidence={run.path}",
        )
    except OSError:
        print("host-test: result evidence could not be written", file=sys.stderr)
        return 3
    return code


def _ui_test(evidence: Evidence) -> int:
    """Run the dashboard checks locally; always HOST_ONLY, never QNX evidence."""
    ui = ROOT / "ui"
    npm = shutil.which("npm")
    steps: list[tuple[str, str, int | None, str]] = []

    def step(label: str, args: list[str], timeout: int) -> bool:
        if npm is None:
            steps.append((label, "BLOCKED", None, ""))
            return False
        run = evidence.run(
            "T09",
            f"ui-{label}",
            [npm, *args],
            cwd=ui,
            timeout=timeout,
            command=["npm", *args],
        )
        if run.timed_out:
            result = "TIMEOUT"
        elif run.code is None:
            result = "BLOCKED"
        elif run.code == 0:
            result = "PASS"
        else:
            result = "FAIL"
        steps.append((label, result, run.code, run.path))
        return result == "PASS"

    if npm is None:
        print("ui-test: BLOCKED (HOST_ONLY) — npm is not on PATH", file=sys.stderr)
    elif (ui / "node_modules").is_dir():
        steps.append(("ci", "SKIPPED", None, ""))
    elif not step("ci", ["ci"], 600):
        pass
    if npm is not None and steps[-1][1] in {"PASS", "SKIPPED"}:
        for label, args, timeout in (
            ("typecheck", ["run", "typecheck"], 240),
            ("test", ["test"], 300),
            ("build", ["run", "build"], 300),
        ):
            if not step(label, args, timeout):
                break

    if npm is not None and len(steps) < 5:
        for label in ("typecheck", "test", "build"):
            if all(item[0] != label for item in steps):
                steps.append((label, "NOT_RUN", None, ""))
    results = {label: result for label, result, _code, _path in steps}
    if npm is None:
        label, code = "BLOCKED", 3
    elif any(result in {"BLOCKED", "TIMEOUT"} for result in results.values()):
        label, code = "BLOCKED", 3
    elif any(result == "FAIL" for result in results.values()):
        label, code = "FAIL", 2
    elif all(result in {"PASS", "SKIPPED"} for result in results.values()):
        label, code = "PASS", 0
    else:
        label, code = "BLOCKED", 3
    detail = "".join(
        f"{name}={result}({code if code is not None else 'null'})\n"
        for name, result, code, _path in steps
    )
    first_evidence = next((path for _s, _r, _c, path in steps if path), "")
    print(f"ui-test: {label} (HOST_ONLY, npm {'missing' if npm is None else 'present'})")
    print(detail, end="")
    if first_evidence:
        print(f"ui-test evidence: {first_evidence}")
    try:
        evidence.record(
            "T09",
            "ui-test-result",
            ["rl.py", "ui-test"],
            code,
            "HOST_ONLY\nresult={}\n{}".format(label, detail),
        )
    except OSError:
        print("ui-test: result evidence could not be written", file=sys.stderr)
        return 3
    return code


def _doctor(evidence: Evidence, values: dict[str, str]) -> int:
    vm_dir = Path(values["QNX_VM_DIR"]) if values["QNX_VM_DIR"] else None
    host_ok, host_paths = doctor_host(evidence, vm_dir)
    sdk_root, sdk_script = values["QNX_SDP_PATH"], values["QNX_ENV_SCRIPT"]
    if not sdk_root or not sdk_script:
        sdk = SdkCheck(False, "SDK not configured; SDK commands NOT_RUN.", [], None)
    else:
        sdk = inspect_sdk(evidence, Path(sdk_root), Path(sdk_script))
    print(f"E00 host: {'PASS' if host_ok else 'BLOCKED'}")
    print(f"E01 SDK: {'PASS' if sdk.passed else 'BLOCKED'} — {sdk.detail}")
    write_json(evidence.root / "artifacts/env" / evidence.session / "doctor.json", {
        "checks": [
            {"id": "E00", "result": "PASS" if host_ok else "BLOCKED", "evidence": host_paths},
            {"id": "E01", "result": "PASS" if sdk.passed else "BLOCKED", "detail": sdk.detail,
             "exit_code": sdk.exit_code, "evidence": sdk.paths},
        ],
    })
    return 0 if host_ok and sdk.passed else 3


def main(argv: list[str]) -> int:
    """Return the documented action status to PowerShell or the direct caller."""
    if argv and argv[0] in HOST_CLI_ACTIONS:
        from resiliencelab.cli import main as host_cli_main

        return host_cli_main(argv)
    args = _args(argv)
    if os.name != "nt" or sys.version_info[:2] != (3, 12):
        print("BLOCKED: Run on native Windows with CPython 3.12.", file=sys.stderr)
        return 3
    if args.action == "package":
        from rl_package import package as run_package, verify as verify_package

        if args.verify is not None:
            return verify_package(Path(args.verify))
        return run_package(args.ref or "HEAD", args.matrix, args.tag_name)
    session = args.session[0] if args.session else _new_session()
    if args.action in HOST_ACTIONS:
        print(f"Evidence session: {session}")
        return _host_test(Evidence(ROOT, session))
    if args.action in UI_ACTIONS:
        print(f"Evidence session: {session}")
        return _ui_test(Evidence(ROOT, session))
    if args.action == "release-check":
        from rl_release import release_check

        print(f"Evidence session: {session}")
        return release_check(ROOT, session)
    overrides = {
        key: option[0] for key, option in (
            ("QNX_SDP_PATH", args.sdk_path), ("QNX_ENV_SCRIPT", args.env_script), ("QNX_VM_DIR", args.vm_dir)
        ) if option is not None
    }
    try:
        values = load_config(ROOT, overrides)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 64
    private = tuple(values[key] for key in ("QNX_SDP_PATH", "QNX_ENV_SCRIPT", "QNX_VM_DIR", "QNX_SSH_USER")
                    if values[key])
    evidence = Evidence(ROOT, session, private)
    command = ["rl.py", args.action, "--session", session]
    if args.case is not None:
        command.extend(("--case", args.case[0]))
    print(f"Evidence session: {session}")
    if args.action == "doctor":
        return _doctor(evidence, values)
    if args.action in FUTURE_ACTIONS:
        print("NOT_IMPLEMENTED: outside T00/T01.")
        evidence.record("runner", args.action, command, 2, "NOT_IMPLEMENTED: outside T00/T01.")
        return 2
    if args.action == "target-build":
        return build(evidence, values)
    if args.action == "target-storage":
        from rl_storage import storage

        return storage(
            evidence,
            values,
            args.release[0] if args.release else None,
            tuple(args.run or ()),
            args.archive,
        )
    if args.action == "qemu-bringup":
        from rl_qemu import bringup as qemu_bringup

        return qemu_bringup(evidence, values)
    if args.action == "qemu-pin":
        from rl_qemu import pin as qemu_pin

        return qemu_pin(evidence, args.approver)
    if args.action == "qemu-stop":
        from rl_qemu import stop as qemu_stop

        return qemu_stop(evidence)
    try:
        manifest = load_build(evidence)
    except UnverifiedBuild as exc:
        detail = f"BLOCKED: {exc}"
        print(detail, file=sys.stderr)
        evidence.record("E04", args.action, command, 3, detail)
        return 3
    if args.action == "qemu-deploy":
        from rl_qemu import deploy as qemu_deploy

        return qemu_deploy(evidence, values, manifest)
    if args.action == "qemu-smoke":
        from rl_qemu import smoke as qemu_smoke

        return qemu_smoke(evidence, values, manifest)
    if args.action == "qemu-c02":
        from rl_qemu import c02 as qemu_c02

        return qemu_c02(evidence, values, manifest)
    if args.action in QEMU_CASE_ACTIONS:
        from rl_qemu import case as qemu_case

        return qemu_case(evidence, values, manifest, QEMU_CASE_ACTIONS[args.action])
    if args.action == "integration":
        return integration(evidence, values, manifest, args.case[0])
    if args.action == "matrix":
        from rl_matrix import matrix as run_matrix

        return run_matrix(
            evidence, values, manifest, args.rounds, args.cases, args.pilot
        )
    action = deploy if args.action == "target-deploy" else smoke
    return action(evidence, values, manifest)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
