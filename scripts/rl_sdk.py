"""Inspect the selected QNX SDK without invoking another installation."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from rl_evidence import Evidence

VARIANT = "gcc_ntox86_64"
HOST = Path("host/win64/x86_64")
BIN = HOST / "usr/bin"
IMAGE = Path("host/common/bin/mkqnximage.bat")
WHERE_TOOLS = {
    "where-qcc": ("qcc", BIN / "qcc.exe"),
    "where-uppercase-qcc": ("QCC", BIN / "qcc.exe"),
    "where-cxx": ("q++", BIN / "q++.exe"),
    "where-mkqnximage": ("mkqnximage", IMAGE),
    "where-make": ("make", BIN / "make.exe"),
}
COMMANDS = {
    "layout": ["verify initialized SDK paths and target files"],
    **{key: ["where", name] for key, (name, _) in WHERE_TOOLS.items()},
    "variants": ["qcc.exe", "-V"],
    "version": ["qcc.exe", "--version"],
    "image-help": ["call", "mkqnximage.bat", "--help=brief"],
}


@dataclass(frozen=True)
class SdkCheck:
    """Result of SDK discovery, not proof of compile authorization."""

    passed: bool
    detail: str
    paths: list[str]
    exit_code: int | None


def sdk_env(sdk: Path, script: Path) -> dict[str, str]:
    """Construct the environment for a fixed CMD entrypoint."""
    return {**os.environ, "QNX_SDP_PATH": str(sdk), "QNX_ENV_SCRIPT": str(script)}


def cmd_action(action: str) -> list[str]:
    """Select one of the constant CMD command lines."""
    suffix = {"sdk-doctor": "sdk-doctor", "build": "build"}[action]
    return [str(Path(os.environ["SystemRoot"]) / "System32/cmd.exe"),
            "/d", "/v:off", "/c", "scripts\\qnx-env.cmd", suffix]


def inspect_sdk(evidence: Evidence, sdk: Path, script: Path) -> SdkCheck:
    """Run SDK inspection and preserve actual per-command statuses."""
    if not sdk.is_dir() or not script.is_file():
        return SdkCheck(False, "SDK directory or initialization script is missing; SDK commands NOT_RUN.", [], None)
    paths: list[str] = []
    run = evidence.run(
        "E01", "sdk-doctor", cmd_action("sdk-doctor"),
        env=sdk_env(sdk, script), command=["cmd.exe", "/d", "/v:off", "/c", "scripts/qnx-env.cmd", "sdk-doctor"],
        sanitize=lambda _out, _err: ("CMD streams are logged separately for each SDK command.", ""),
    )
    paths.append(run.path)
    init = re.search(r"^\[rl\] init (-?\d+)[ \t]*$", run.stdout, re.M)
    commands = re.compile(r"^\[rl\] begin ([a-z-]+)[ \t]*\n(.*?)^\[rl\] end (-?\d+)[ \t]*$", re.M | re.S)
    checks = {part[1]: (int(part[3]), part[2].rstrip()) for part in commands.finditer(run.stdout)}
    errors = {part[1]: part[2].rstrip() for part in commands.finditer(run.stderr)}
    init_code = int(init[1]) if init else None
    paths.append(evidence.record("E01", "sdk-init", ["call", '"%QNX_ENV_SCRIPT%"'], init_code,
                                 "Initialization stdout and stderr suppressed (local settings / license hook).",
                                 timed_out=run.timed_out and init_code is None))
    for name, argv in COMMANDS.items():
        code, output = checks.get(name, (None, "NOT_RUN or did not report an exit code."))
        error = errors.get(name, "")
        if name in WHERE_TOOLS and code == 0:
            _, rel = WHERE_TOOLS[name]
            expected = (sdk / rel).resolve()
            hits = output.splitlines()
            matching = sum(Path(hit).resolve() == expected for hit in hits)
            output = (f"Verified SDK match: {rel.as_posix()}\n" if matching else "No match within selected SDK.\n")
            output += f"Other paths omitted: {len(hits) - matching}"
        paths.append(evidence.record("E01", name, argv, code, output, error,
                                     timed_out=run.timed_out and code is None))
    if init_code != 0:
        return SdkCheck(False, "SDK initialization did not pass; later SDK commands NOT_RUN.", paths, init_code)
    needed = [BIN / "qcc.exe", BIN / "ntox86_64-readelf.exe", IMAGE]
    missing = [part.as_posix() for part in needed if not (sdk / part).is_file()]
    if missing:
        return SdkCheck(False, f"Selected SDK is missing: {', '.join(missing)}", paths, None)
    variants_code, variants = checks.get("variants", (None, ""))
    variants += "\n" + errors.get("variants", "")
    if not re.search(rf"(?<![\w-]){VARIANT}(?![\w-])", variants):
        return SdkCheck(False, f"Exact QNX compiler variant {VARIANT} not reported.", paths, variants_code)
    for name in ("layout", "version", "image-help"):
        code, output = checks.get(name, (None, ""))
        if code != 0 or not (output or errors.get(name)):
            return SdkCheck(False, f"SDK check {name} did not pass.", paths, code)
    if run.code != 0:
        return SdkCheck(False, "SDK command session did not complete.", paths, run.code)
    version = next(line.strip() for line in (checks["version"][1] or errors["version"]).splitlines() if line.strip())
    version = " ".join(version.split())
    return SdkCheck(True, f"{version}; variant {VARIANT}; compile authorization not yet verified.", paths, 0)
