"""Build the fixed QNX probes and T02 services, rejecting stale outputs."""

import hashlib
import json
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from rl_evidence import Evidence, write_json
from rl_sdk import BIN, VARIANT, cmd_action, inspect_sdk, sdk_env

PROBE_ELFS = ("hello_qnx", "cpp17_probe", "ipc_probe", "timing_probe", "priority_probe")
SERVICE_ELFS = (
    "rl-sensor",
    "rl-fusion",
    "rl-control",
    "rl-supervisor",
    "rl-gateway",
    "rl-cpuload",
)
CONTRACT_ELF = "rl-contract-check"
ELFS = (*PROBE_ELFS, *SERVICE_ELFS, CONTRACT_ELF)
# Optional resource-manager artifact: built only when RL_BUILD_RESMGR=1 and
# recorded beside (never inside) the fixed deployable file set, so the default
# build, manifest and deploy validation stay byte-identical.
RESMGR_ELF = "rl-sensor-resmgr"
RESMGR_ENV = "RL_BUILD_RESMGR"
RESMGR_MAKEFILE = "target/resmgr.mk"
RESMGR_SOURCES = (
    "target/resmgr/main.cpp",
    "target/resmgr/protocol.hpp",
    "target/resmgr/sensor_state.hpp",
    "target/resmgr.mk",
)
CAPABILITIES = "scripts/target/capabilities.sh"
CONTRACT_DATA = "contract-v1.ndjson"
CONTRACT_FIXTURE = "tests/fixtures/contract/v1.ndjson"
CONTRACT_DATA_P1 = "contract-p1.ndjson"
CONTRACT_FIXTURE_P1 = "tests/fixtures/contract/p1.ndjson"
ARTIFACTS = (*ELFS, "capabilities.sh", CONTRACT_DATA, CONTRACT_DATA_P1)
CONTRACT_MAX_BYTES = 8 * 1024 * 1024
FIXED_SOURCES = ("target/Makefile", "target/sdv.mk", "scripts/qnx-env.cmd", CAPABILITIES)
PROBE_SOURCES = tuple(
    f"target/probes/{name}.{'cpp' if name == 'cpp17_probe' else 'c'}" for name in PROBE_ELFS
)
NATIVE_SOURCES = (
    "target/common/baseline.hpp",
    "target/common/extended.hpp",
    "target/common/ipc.hpp",
    "target/common/telemetry.hpp",
    "target/common/timing.hpp",
    "target/workloads/fallback.hpp",
    "target/workloads/workload_common.hpp",
    "target/workloads/cpuload.cpp",
    "target/workloads/sensor.cpp",
    "target/workloads/fusion.cpp",
    "target/workloads/control.cpp",
    "target/supervisor/main.cpp",
    "target/gateway/main.cpp",
)
CONTRACT_SOURCES = (
    "target/contracts/main.cpp",
    "target/common/contracts.cpp",
    "target/common/contracts.hpp",
    "target/vendor/nlohmann/json.hpp",
    "target/vendor/nlohmann/LICENSE.MIT",
    CONTRACT_FIXTURE,
    CONTRACT_FIXTURE_P1,
)
BUILD_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}")


class UnverifiedBuild(ValueError):
    """The current sources and artifacts have no approved build manifest."""


def _digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _source_hashes(root: Path, include_resmgr: bool = False) -> dict[str, str]:
    names = (*FIXED_SOURCES, *PROBE_SOURCES, *NATIVE_SOURCES, *CONTRACT_SOURCES)
    if include_resmgr:
        names += RESMGR_SOURCES
    return {name: _digest(root / name) for name in names}


def _contract_data(path: Path) -> bytes:
    """Return the fixture with LF endings preserved as normalized UTF-8 bytes."""
    data = path.read_bytes()
    if not data or len(data) > CONTRACT_MAX_BYTES:
        raise ValueError("contract fixture size is invalid")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("contract fixture is not UTF-8") from exc
    if "\x00" in text:
        raise ValueError("contract fixture contains NUL")
    normalized = text.replace("\r\n", "\n")
    if "\r" in normalized:
        raise ValueError("contract fixture contains a lone CR")
    return normalized.encode("utf-8")


def _elf_is_qnx_x86_64(text: str) -> bool:
    return all(re.search(pattern, text, re.M) for pattern in (
        r"^\s*Class:\s*ELF64\s*$",
        r"^\s*Data:.*little endian\s*$",
        r"^\s*Machine:.*(?:X86-64|x86-64|AMD64)\s*$",
        r"Requesting program interpreter: [^\]]*/ldqnx-64\.so\.\d+\]",
    ))


def build(evidence: Evidence, config: dict[str, str]) -> int:
    """Create a new SDK build; publish only after verifying all artifacts."""
    root = evidence.root
    build_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    base = root / "artifacts/build"
    out = base / build_id
    out.mkdir(parents=True, exist_ok=False)
    write_json(base / "latest-attempt.json", build_id)
    sdk_path, env_script = config["QNX_SDP_PATH"], config["QNX_ENV_SCRIPT"]
    if not sdk_path or not env_script:
        print("BLOCKED: SDK not configured.")
        return 3
    sdk, script = Path(sdk_path), Path(env_script)
    inspection = inspect_sdk(evidence, sdk, script)
    if not inspection.passed:
        print(f"BLOCKED: {inspection.detail}")
        return 3
    resmgr = os.environ.get(RESMGR_ENV) == "1"
    try:
        src = _source_hashes(root, resmgr)
    except OSError:
        print("FAIL: one or more required build inputs are missing or unreadable.")
        return 2
    driver, mode = ("q++.exe", "") if (sdk / BIN / "q++.exe").is_file() else ("qcc.exe", "-lang-c++")
    env = sdk_env(sdk, script)
    env.update(RL_BUILD_DIR=out.relative_to(root).as_posix(), RL_CXX_DRIVER=driver, RL_CXX_MODE=mode)
    if resmgr:
        env["MAKEFILES"] = RESMGR_MAKEFILE
    result = evidence.run("E04", "sdk-cross-build", cmd_action("build"), cwd=root, env=env, timeout=120,
                          command=["cmd.exe", "/d", "/v:off", "/c", "scripts/qnx-env.cmd", "build"])
    print(f"SDK build exit={result.code}; evidence={result.path}")
    if result.code != 0:
        if re.search(r"(?i)licen[sc]e", result.stdout + result.stderr) or re.search(
            r"^\[rl\] init (?!0\s*$)-?\d+", result.stdout, re.M
        ):
            print("BLOCKED: SDK authorization or initialization did not pass; see SDK log.")
            return 3
        return 2
    paths = [*inspection.paths, result.path]
    for name in ELFS:
        result = evidence.run("E04", f"readelf-{name}",
                              [str(sdk / BIN / "ntox86_64-readelf.exe"), "-h", "-l", str(out / name)],
                              cwd=root, command=["ntox86_64-readelf.exe", "-h", "-l", f"<build-dir>/{name}"])
        if result.code != 0 or not _elf_is_qnx_x86_64(result.stdout):
            print(f"FAIL: not a verified QNX x86_64 ELF: {name}; evidence={result.path}")
            return 2
        paths.append(result.path)
    if resmgr:
        result = evidence.run("E04", f"readelf-{RESMGR_ELF}",
                              [str(sdk / BIN / "ntox86_64-readelf.exe"), "-h", "-l", str(out / RESMGR_ELF)],
                              cwd=root, command=["ntox86_64-readelf.exe", "-h", "-l", f"<build-dir>/{RESMGR_ELF}"])
        if result.code != 0 or not _elf_is_qnx_x86_64(result.stdout):
            print(f"FAIL: not a verified QNX x86_64 ELF: {RESMGR_ELF}; evidence={result.path}")
            return 2
        paths.append(result.path)
    shutil.copyfile(root / CAPABILITIES, out / "capabilities.sh")
    try:
        (out / CONTRACT_DATA).write_bytes(_contract_data(root / CONTRACT_FIXTURE))
        (out / CONTRACT_DATA_P1).write_bytes(_contract_data(root / CONTRACT_FIXTURE_P1))
    except (OSError, ValueError):
        print("FAIL: contract fixture is missing, oversized, or not normalized UTF-8.")
        return 2
    try:
        current = _source_hashes(root, resmgr)
    except OSError:
        print("FAIL: one or more build inputs changed during the build.")
        return 2
    if current != src:
        print("FAIL: build inputs changed during the build.")
        return 2
    rev = evidence.run("E04", "source-revision", ["git", "rev-parse", "--verify", "HEAD"], cwd=root)
    paths.append(rev.path)
    manifest = {
        "build_id": build_id, "sdk": inspection.detail.split(";", 1)[0], "variant": VARIANT,
        "source_revision": rev.stdout.strip() if rev.code == 0 else "UNBORN" if rev.code == 128 else None,
        "sources": src, "files": {name: _digest(out / name) for name in ARTIFACTS}, "evidence": paths,
    }
    if resmgr:
        manifest["optional_files"] = {RESMGR_ELF: _digest(out / RESMGR_ELF)}
    write_json(out / "manifest.json", manifest)
    write_json(base / "latest.json", manifest)
    hashes = "\n".join(f"{name} sha256={value}" for name, value in manifest["files"].items())
    if resmgr:
        hashes += "\n" + "\n".join(
            f"optional {name} sha256={value}" for name, value in manifest["optional_files"].items()
        )
    print(f"PASS: verified QNX build {build_id}\n{hashes}")
    return 0


def load_build(evidence: Evidence) -> dict:
    """Read the latest successful build only when the source and output hashes match."""
    base = evidence.root / "artifacts/build"
    try:
        manifest = json.loads((base / "latest.json").read_text(encoding="utf-8"))
        attempted = json.loads((base / "latest-attempt.json").read_text(encoding="utf-8"))
        identifier = manifest["build_id"]
        if not isinstance(identifier, str) or not BUILD_ID.fullmatch(identifier) or identifier != attempted:
            raise UnverifiedBuild("Latest build attempt has no verified manifest.")
        optional = manifest.get("optional_files", {})
        if not isinstance(optional, dict) or any(
            name != RESMGR_ELF or not isinstance(value, str) for name, value in optional.items()
        ):
            raise UnverifiedBuild("Optional build artifact list is invalid.")
        if manifest["variant"] != VARIANT or manifest["sources"] != _source_hashes(
            evidence.root, bool(optional)
        ):
            raise UnverifiedBuild("Build inputs changed after the verified build.")
        expected = {name: _digest(base / identifier / name) for name in ARTIFACTS}
        if manifest["files"] != expected:
            raise UnverifiedBuild("One or more QNX artifacts do not match the verified build.")
        if optional and optional != {RESMGR_ELF: _digest(base / identifier / RESMGR_ELF)}:
            raise UnverifiedBuild("The optional QNX artifact does not match the verified build.")
    except (OSError, KeyError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
        raise UnverifiedBuild("Build manifest or required build input/output is missing or invalid.") from exc
    return manifest
