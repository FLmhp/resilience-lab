"""Deploy and smoke-test verified ResilienceLab target artifacts over SSH.

This module issues only fixed remote operations.  Before any transfer or probe,
it re-validates the local E03 receipt, recomputes the pinned Ed25519 host-key
fingerprint, confirms the project VM is running with an isolated network, and
checks that the ``qnx-target`` alias resolves to the recorded endpoint without
proxies or ``HostKeyAlias``.  Raw command streams stay in memory for parsing;
the on-disk evidence is redacted by :class:`rl_evidence.Evidence` plus the
target-specific masking implemented here.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import random
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from ipaddress import IPv4Address
from pathlib import Path
from typing import Any
from uuid import uuid4

from rl_build import ARTIFACTS, CONTRACT_DATA, CONTRACT_DATA_P1, CONTRACT_ELF, ELFS
from rl_evidence import Evidence, Run, write_json
from rl_host import vmrun_path

_ROOT = Path(__file__).resolve().parent.parent
_HOST_ROOT = _ROOT / "host"
if str(_HOST_ROOT) not in sys.path:
    sys.path.insert(0, str(_HOST_ROOT))

from resiliencelab import contracts as host_contracts  # noqa: E402
from resiliencelab import gateway as host_gateway  # noqa: E402
from resiliencelab import metrics as host_metrics  # noqa: E402
from resiliencelab.evidence import verify_run as verify_t04_evidence  # noqa: E402

STAGE = "E04"
BINARIES = ELFS
SCRIPT = "capabilities.sh"
RELEASE_FILES = ARTIFACTS
RECEIPT_PATH = Path("artifacts/env/target-local.json")
PIN_PATH = Path("artifacts/env/target-known-hosts")
DEPLOYED_PATH = Path("artifacts/build/deployed.json")
RECEIPTS_PATH = Path("artifacts/build/receipts")
T02_CASE = "t02-baseline"
WATCHDOG_CASE = "t02-watchdog"
T03_CASE = "t03-contract"
T04_PROTECTED_CASE = "t04-crash-protected"
T04_UNPROTECTED_CASE = "t04-crash-unprotected"
T04_CRASH_CASES = (T04_PROTECTED_CASE, T04_UNPROTECTED_CASE)
T04_DELAY_PROTECTED_CASE = "t04-delay-protected"
T04_DELAY_UNPROTECTED_CASE = "t04-delay-unprotected"
T04_DELAY_CASES = (T04_DELAY_PROTECTED_CASE, T04_DELAY_UNPROTECTED_CASE)
T04_CASES = (*T04_CRASH_CASES, *T04_DELAY_CASES)
NAME_CHECK_TIMEOUT_S = 30
BASELINE_TIMEOUT_S = 90  # Bounded host timeout beyond the target's 60 s watchdog.
WATCHDOG_TIMEOUT_S = 90  # One fixed 60 s watchdog plus bounded local cleanup.
WATCHDOG_MIN_ELAPSED_NS = 60_000_000_000
WATCHDOG_MIN_WALL_S = 60.0
WATCHDOG_IDLE_TIMEOUT_S = 10.0
WATCHDOG_IDLE_MARKER = "RL_WATCHDOG_IDLE"
WATCHDOG_BUSY_MARKER = "RL_WATCHDOG_BUSY"
CONTRACT_TIMEOUT_S = 120
T04_TIMEOUT_S = 90
T04_EVENTS_LIMIT = 50 * 1024 * 1024
# Frozen canonical hash of experiments/fusion-crash.yaml (protected preset).
T04_PROTECTED_HASH = "7c3fe4cb4bbd52131e1a30e805001ac702773ec345ab400be383fa2b57ef275f"
T04_EXPERIMENT = Path("experiments/fusion-crash.yaml")
# Frozen canonical hash of experiments/fusion-delay.yaml (protected preset).
T04_DELAY_PROTECTED_HASH = "23fb1fc9771562ab6b7ae89f26922f6b397f9dfb072e13790b2b830225de525c"
T04_DELAY_EXPERIMENT = Path("experiments/fusion-delay.yaml")
T04_RUNS = Path("artifacts/runs")
# P1 bounded-fault integration cases.  They reuse the T04 supervisor marker,
# event-download and verify_run path; only the preset/experiment differ.
T12_CPU_PROTECTED_CASE = "t12-cpu-load-protected"
T12_CPU_UNPROTECTED_CASE = "t12-cpu-load-unprotected"
T12_SENSOR_PROTECTED_CASE = "t12-sensor-fault-protected"
T12_SENSOR_UNPROTECTED_CASE = "t12-sensor-fault-unprotected"
T12_CASES = (
    T12_CPU_PROTECTED_CASE,
    T12_CPU_UNPROTECTED_CASE,
    T12_SENSOR_PROTECTED_CASE,
    T12_SENSOR_UNPROTECTED_CASE,
)
# Cases whose runner stores a build id plus a verified events blob and no
# baseline marker.  Keeping this explicit prevents a t12 pass from falling
# through to the t02 summary branch (KeyError: 'baseline').
EVENT_CASES = (*T04_CASES, *T12_CASES)
T12_CPU_HASH = "4017693101e6f3e5f2da239f674f29a8df4a9b02272c79d9200d3d4859a14a4c"
T12_CPU_EXPERIMENT = Path("experiments/cpu-load.yaml")
T12_SENSOR_HASH = "1fed6fb7b9074d6f779e84f728fbf2b6bd570668c6bff31baccb1570d6ec0acd"
T12_SENSOR_EXPERIMENT = Path("experiments/sensor-fault.yaml")
T06_CASE = "t06-gateway"
T06_GATEWAY = "rl-gateway"
T06_GATEWAY_PORT = 8765
T06_START_TIMEOUT_S = 20
T06_RUN_TIMEOUT_S = 60
T06_CONNECT_TIMEOUT_S = 15
T06_POLL_S = 0.25
T06_LOG_LIMIT = 4096
T06_EXPERIMENT = T04_EXPERIMENT
T06_EXPERIMENT_HASH = T04_PROTECTED_HASH
T08_MIN_FREE_KB = 2048
T08_ESTIMATED_RUN_KB = 2048
T08_RUN_BUDGET_KB = T08_ESTIMATED_RUN_KB + T08_MIN_FREE_KB
T08_E2E_CASE = "t08-e2e"
T08_E2E_LIVE_RUNS = 4
T08_E2E_REQUIRED_KB = T08_E2E_LIVE_RUNS * T08_ESTIMATED_RUN_KB + T08_MIN_FREE_KB
T08_E2E_API_PORT_FALLBACK = 8000
# FIX-008: ten serial real gateway-kill trials through the Host API.
FIX008_CASE = "fix008-gateway-kill"
FIX008_TRIALS = 10
FIX008_RUN_TIMEOUT_S = 30.0
FIX008_IDLE_TIMEOUT_S = 75.0
FIX008_RECEIPT = Path("artifacts/baseline/p0-g3/fix008-gateway-kill.json")
# FIX-004: bounded, off-by-default native telemetry-loss knob on Sensor.
FIX004_CASE = "fix004-live-overflow"
FIX004_TEST_DROP = 5
FIX004_RECEIPT = Path("artifacts/baseline/p0-g3/fix004-live-overflow.json")
# FIX-003: the default 60 s Supervisor watchdog combined with Host/Gateway loss.
# Trial A starts a real run through the Host API/gateway and kills that gateway;
# the Supervisor must finish locally.  Trial B runs the fixed default-watchdog
# diagnostic while a fresh authenticated gateway control connection is killed
# inside its 60 s barrier; the real 60 s watchdog must still fire and reap.
FIX003_CASE = "fix003-watchdog-hostloss"
FIX003_RECEIPT = Path("artifacts/baseline/p0-g3/fix003-watchdog-hostloss.json")
FIX003_RUN_TIMEOUT_S = 60.0
FIX003_KILL_AFTER_EVENTS = 50
FIX003_WATCHDOG_KILL_AFTER_S = 8.0
FIX003_IDLE_TIMEOUT_S = 75.0
# P1-07: serial observability-overhead comparison on one deploy.  Every
# configuration runs the frozen baseline workload; only the observability path
# changes.  The only compiled-in telemetry-off path is the historical T02
# ``baseline`` preset (mode 0), so that preset is the honest "telemetry off"
# treatment and its confound is recorded in the receipt and the report.
P1_07_CASE = "p1-07-overhead"
P1_07_RECEIPT = Path("artifacts/baseline/p0-g3/p1-07-overhead.json")
P1_07_BASELINE_EXPERIMENT = Path("experiments/baseline.yaml")
# Frozen canonical hash of experiments/baseline.yaml (protected).
P1_07_BASELINE_HASH = (
    "355121f63820a1b91006bc05b02daceb24498fb7208c3ac015d46cbb0620099b"
)
P1_07_ROUNDS = 8
P1_07_TIMEOUT_S = 90
P1_07_API_POLL_S = 0.1
P1_07_SSE_CLIENTS = 3
P1_07_CONFIG_OFF = "local-telemetry-off"
P1_07_CONFIG_ON = "local-telemetry-on"
P1_07_CONFIG_GATEWAY = "gateway-stream"
P1_07_CONFIG_API_0 = "dashboard-0sse"
P1_07_CONFIG_API_3 = "dashboard-3sse"
P1_07_CONFIGS = (
    P1_07_CONFIG_OFF,
    P1_07_CONFIG_ON,
    P1_07_CONFIG_GATEWAY,
    P1_07_CONFIG_API_0,
    P1_07_CONFIG_API_3,
)
P1_07_EVENT_CONFIGS = frozenset(
    {
        P1_07_CONFIG_ON,
        P1_07_CONFIG_GATEWAY,
        P1_07_CONFIG_API_0,
        P1_07_CONFIG_API_3,
    }
)
P1_07_COMPARISONS = (
    ("telemetry", P1_07_CONFIG_OFF, P1_07_CONFIG_ON),
    ("gateway-stream", P1_07_CONFIG_ON, P1_07_CONFIG_GATEWAY),
    ("dashboard-sse", P1_07_CONFIG_API_0, P1_07_CONFIG_API_3),
)
P1_07_COMPARISON_METRICS = (
    "control.latency_p50_us",
    "control.latency_p95_us",
    "control.latency_p99_us",
    "control.jitter_abs_p99_us",
    "control.deadline_miss_rate",
    "control.completed_cycles",
)
P1_07_BOOTSTRAP_ITERATIONS = 2000
P1_07_BOOTSTRAP_SEED = 20261206
# 32 event-producing runs leave one run directory plus, for gateway/API runs,
# one supervisor log.  The direct telemetry-off preset writes no run directory.
P1_07_ESTIMATED_RUN_KB = T08_ESTIMATED_RUN_KB
P1_07_REQUIRED_KB = 32 * P1_07_ESTIMATED_RUN_KB + T08_MIN_FREE_KB
DEPLOY_SAFETY_RESERVE_KB = T08_MIN_FREE_KB
SPACE_PROBE_PREFIX = "RL_SPACE_PATH="


class LiveTargetError(RuntimeError):
    """A live backend operation failed with a machine-readable code."""

    def __init__(self, code: str, message: str, *, retryable: bool = True) -> None:
        """Store the bounded code and message; never include a token."""
        super().__init__(message)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True)
class LiveTargetSpec:
    """One verified deployment prepared for live host orchestration."""

    build_id: str
    source_revision: str
    files: dict[str, str]
    release: str
    target: "_Target"
    scp_mode: str
    receipt: str
    receipt_sha256: str
    remote_verify: str


@dataclass
class LiveSpace:
    """Parsed guest ``df -k`` snapshot for the deployment data path."""

    ok: bool
    total_kb: int | None
    used_kb: int | None
    available_kb: int | None
    percent: int | None
    reason: str | None
    path: str | None = None
    probe: str | None = None
    required_kb: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "total_kb": self.total_kb,
            "used_kb": self.used_kb,
            "available_kb": self.available_kb,
            "percent": self.percent,
            "reason": self.reason,
            "path": self.path,
            "probe": self.probe,
            "required_kb": self.required_kb,
        }

_BUILD_ID_RE = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}")
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
_FINGERPRINT_RE = re.compile(r"SHA256:[A-Za-z0-9+/]{43}=?")
_ALIAS_RE = re.compile(r"[A-Za-z0-9_-]{1,48}")
_USER_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
_WORKDIR_RE = re.compile(r"/[A-Za-z0-9._/-]+")
_DATA_DEVICE_RE = re.compile(r"/dev/(?:hd|sd)[0-9]+t[0-9]+")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_KEY_LINE_RE = re.compile(
    r"^\s*(\d+)\s+(SHA256:[A-Za-z0-9+/=]+)\s+(.+?)\s+\(([A-Za-z0-9-]+)\)\s*$"
)
_VMX_LINE_RE = re.compile(
    r'^ethernet(\d+)\.(present|connectionType)\s*=\s*"([^"]*)"\s*$', re.IGNORECASE
)
_SFTP_MISSING_RE = re.compile(
    r"(?i)(?:subsystem request failed|unknown subsystem|does not support sftp|"
    r"sftp-server[^\n]*(?:not found|no such)|sftp[^\n]*(?:not found|command not found))"
)
_UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_NAME_CHECK_RE = re.compile(rf"T02 name-check result=(?P<result>PASS|FAIL) run_id=(?P<run_id>{_UUID_PATTERN})")
_BASELINE_RE = re.compile(
    rf"T02 baseline result=(?P<result>PASS|FAIL) run_id=(?P<run_id>{_UUID_PATTERN}) "
    r"completed=(?P<completed>\d+) skipped=(?P<skipped>\d+) rpc_ok=(?P<rpc_ok>\d+) "
    r"normal=(?P<normal>\d+) degraded=(?P<degraded>\d+) misses=(?P<misses>\d+) "
    r"reaped=(?P<reaped>\d+)"
)
_T04_RESULT_RE = re.compile(
    rf"T04 run result=(?P<result>COMPLETED|ABORTED|ERROR) run_id=(?P<run_id>{_UUID_PATTERN}) "
    r"mode=(?P<mode>protected|unprotected) events=(?P<events>\d+) "
    r"bytes=(?P<bytes>\d+) events_sha256=(?P<sha256>[0-9a-f]{64})"
)
_WATCHDOG_MARKER_RE = re.compile(
    r"RL_WATCHDOG_TIMEOUT elapsed_ns=(?P<elapsed_ns>\d+) "
    r"reason=(?P<reason>[a-z][a-z0-9-]*) detail=(?P<detail>[a-z][a-z0-9-]*)"
)
_WATCHDOG_TERMINAL_RE = re.compile(
    rf"T02 baseline result=FAIL run_id=(?P<run_id>{_UUID_PATTERN}) reason=watchdog"
)
_WATCHDOG_CHILD_RE = re.compile(
    r"T02 supervisor service=(?P<service>sensor|fusion|control) pid=(?P<pid>\d+) "
    r"ready_error=(?P<ready_error>-?\d+) report=(?P<report>summary|ready|none) "
    r"summary=\d+ completed=\d+ skipped=\d+ valid=\d+ degraded=\d+ "
    r"rpc_ok=\d+ misses=\d+ requested_priority=-?\d+ policy=-?\d+ "
    r"priority=-?\d+ sched_error=-?\d+ exit=(?P<exit>exit:\d+|signal:\d+|unknown)"
)
_CYCLE_RE = re.compile(
    rf"T02 cycle run_id=(?P<run_id>{_UUID_PATTERN}) "
    r"service=(?P<service>sensor|fusion|control) index=(?P<index>\d+) "
    r"release_us=(?P<release>-?\d+) start_us=(?P<start>-?\d+) finish_us=(?P<finish>-?\d+) "
    r"state=(?P<state>[A-Z]+) err=(?P<err>-?\d+) sample_seq=(?P<seq>-?\d+) "
    r"sample_time_us=(?P<sample_time>-?\d+) speed_mm_s=(?P<speed>-?\d+)"
)
_CONTRACT_KINDS = frozenset({"experiment", "event", "frame", "transition", "yaml_subset"})
_CONTRACT_KEYS = frozenset({"id", "kind", "accept", "wire", "canonical", "sha256", "pad_to"})
_CONTRACT_REQUIRED = frozenset({"id", "kind", "accept", "wire"})
_CASE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
_CONTRACT_CASE_RE = re.compile(
    r"T03 contract case id=(?P<id>\S+) kind=(?P<kind>[a-z_]+) "
    r"expected=(?P<expected>ACCEPT|REJECT) observed=(?P<observed>ACCEPT|REJECT) "
    r"result=(?P<result>PASS|FAIL)"
)
_CONTRACT_END_RE = re.compile(r"T03 contract result=(?P<result>PASS|FAIL) cases=(?P<cases>\d+)")
_CONTRACT_LIMIT = 8 * 1024 * 1024

_LAYOUT_REASONS = {
    11: "target work directory is unavailable",
    12: "target work directory is not a plain directory",
    13: "target bin directory is unavailable",
    14: "target bin directory is not a plain directory",
    21: "target release directory is missing",
    22: "target release directory is not a plain directory",
    23: "target release artifact is missing",
    24: "target release artifact is not a plain file",
    27: "target release directory already exists",
    28: "target release directory could not be created",
}

_PROBES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("P00", "hello_qnx", ()),
    ("P01", "cpp17_probe", ()),
    ("P02", "ipc_probe", ("roundtrip",)),
    ("P03-send", "ipc_probe", ("send-timeout",)),
    ("P03-reply", "ipc_probe", ("reply-timeout",)),
    ("P04", "ipc_probe", ("pulse",)),
    ("P05-idle", "timing_probe", ("idle",)),
    ("P05-ordinary", "timing_probe", ("ordinary",)),
    ("P06", "priority_probe", ()),
    ("P07", "capabilities.sh", ()),
)
_PROBE_IDS = tuple(item[0] for item in _PROBES)
_BLOCKED_PROBES = {"P02", "P03-send", "P03-reply", "P04", "P06"}
_CYCLE_SPECS = {"sensor": (1200, 10_000), "fusion": (600, 20_000), "control": (1200, 10_000)}
_CYCLE_STATES = {
    "sensor": {"VALID", "SKIP"},
    "fusion": {"VALID", "INVALID", "SKIP"},
    "control": {"NORMAL", "DEGRADED", "SKIP"},
}
_CONTROL_DEADLINE_US = 10_000
_MAX_SAMPLE_AGE_US = 60_000
_SENSOR_SEED = 42
_SPEED_BASE = 8000
_SPEED_STEP = 17
_SPEED_MODULUS = 2001


@dataclass(frozen=True)
class _CycleRow:
    """One validated per-cycle evidence row from a T02 service."""

    service: str
    index: int
    release_us: int
    start_us: int
    finish_us: int
    state: str
    err: int
    sample_seq: int
    sample_time_us: int
    speed_mm_s: int


class _Blocked(RuntimeError):
    """The target or transport state is not safe to use."""


class _Failed(RuntimeError):
    """A deployment or probe operation ran and did not pass."""


@dataclass(frozen=True)
class _Target:
    """Validated local target identity and pinned transport settings."""

    vmx: Path
    ip: str
    alias: str
    user: str
    port: int
    workdir: str
    fingerprint: str
    scp_mode: str
    pin: Path
    ssh: str
    scp: str
    ssh_keygen: str
    data_device: str | None = None
    # Optional dedicated OpenSSH inputs for a separately approved target.
    # The VMware target leaves both unset and keeps the existing alias config.
    ssh_config: Path | None = None
    identity: Path | None = None

    def release_dir(self, build_id: str) -> str:
        """Return the single per-build release directory below ``workdir``."""
        return f"{self.workdir}/bin/rl-{build_id}"


def _utc() -> str:
    """Return the current UTC timestamp used in local manifests."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_path(value: Path | str) -> str:
    """Return a case-normalized real path without requiring it to exist."""
    return os.path.normcase(os.path.realpath(os.path.abspath(str(value))))


def _within(path: Path | str, parent: Path | str) -> bool:
    """Return whether ``path`` is ``parent`` or lives below it."""
    candidate = _norm_path(path)
    base = _norm_path(parent)
    return candidate == base or candidate.startswith(base + os.sep)


def _is_link(path: Path) -> bool:
    """Report symbolic links and Windows junctions, failing closed on errors."""
    try:
        if path.is_symlink():
            return True
        junction = getattr(path, "is_junction", None)
        return bool(junction()) if junction is not None else False
    except OSError:
        return True


def _assert_regular(path: Path, label: str) -> None:
    """Require an existing regular file that is not a symbolic link."""
    try:
        info = path.lstat()
    except OSError as exc:
        raise _Blocked(f"{label} is unavailable") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise _Blocked(f"{label} is not a regular file")


def _read_json_object(path: Path, label: str) -> dict[str, Any]:
    """Read a small JSON object from a regular, non-linked file."""
    _assert_regular(path, label)
    try:
        if path.stat().st_size > 1_048_576:
            raise _Blocked(f"{label} is unexpectedly large")
        data = json.loads(path.read_text(encoding="utf-8"))
    except _Blocked:
        raise
    except (OSError, UnicodeError, ValueError) as exc:
        raise _Blocked(f"{label} is unreadable") from exc
    if not isinstance(data, dict):
        raise _Blocked(f"{label} is not a JSON object")
    return data


def _read_text_limited(path: Path, label: str, limit: int) -> str:
    """Read a bounded UTF-8 text file from a regular, non-linked path."""
    _assert_regular(path, label)
    try:
        if path.stat().st_size > limit:
            raise _Blocked(f"{label} is unexpectedly large")
        return path.read_text(encoding="utf-8", errors="replace")
    except _Blocked:
        raise
    except OSError as exc:
        raise _Blocked(f"{label} is unreadable") from exc


def _sha256_file(path: Path) -> str:
    """Return the SHA-256 digest of a regular file."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _tool(name: str) -> str:
    """Resolve one fixed OpenSSH executable without installing or modifying PATH."""
    found = shutil.which(name)
    if found is None and not name.lower().endswith(".exe"):
        found = shutil.which(name + ".exe")
    if found is None:
        raise _Blocked("required OpenSSH tooling is unavailable")
    candidate = Path(found)
    try:
        if not candidate.is_file():
            raise _Blocked("required OpenSSH tooling is unavailable")
    except OSError as exc:
        raise _Blocked("required OpenSSH tooling is unavailable") from exc
    return str(candidate)


def _config_value(config: dict[str, str], key: str, *, required: bool = True) -> str:
    """Read one recognized configuration string without echoing its contents."""
    value = config.get(key)
    if not isinstance(value, str):
        raise _Blocked("runner configuration is incomplete")
    if required and not value:
        raise _Blocked("runner configuration is incomplete")
    return value


def _config_port(config: dict[str, str]) -> int:
    """Return the configured SSH port as an integer."""
    raw = _config_value(config, "QNX_SSH_PORT")
    if not raw.isdigit() or len(raw) > 5 or not 1 <= int(raw) <= 65535:
        raise _Blocked("runner SSH port is invalid")
    return int(raw)


def _string_field(data: dict[str, Any], key: str, label: str, limit: int = 260) -> str:
    """Require one non-empty control-character-free receipt string."""
    value = data.get(key)
    if (
        not isinstance(value, str)
        or not value
        or len(value) > limit
        or _CONTROL_RE.search(value)
    ):
        raise _Blocked(f"{label} field {key} is invalid")
    return value


def _valid_workdir(value: str, expected_name: str) -> str:
    """Validate one absolute POSIX target work directory."""
    if (
        len(value) > 220
        or not value.startswith("/")
        or value.endswith("/")
        or "//" in value
        or "\\" in value
        or not _WORKDIR_RE.fullmatch(value)
    ):
        raise _Blocked("target receipt work directory is invalid")
    parts = value[1:].split("/")
    if any(part in {"", ".", ".."} for part in parts) or parts[-1] != expected_name:
        raise _Blocked("target receipt work directory is invalid")
    return value


def _valid_ip(value: str) -> str:
    """Require a canonical private IPv4 endpoint."""
    try:
        address = IPv4Address(value)
    except ValueError as exc:
        raise _Blocked("target receipt address is invalid") from exc
    if (
        str(address) != value
        or not address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or address.is_reserved
    ):
        raise _Blocked("target receipt address is not an isolated private IPv4 address")
    return value


def _valid_port(value: object) -> int:
    """Require a receipt port that is an integer or a decimal string."""
    if isinstance(value, bool):
        raise _Blocked("target receipt port is invalid")
    if isinstance(value, int):
        port = value
    elif isinstance(value, str) and value.isdigit() and len(value) <= 5:
        port = int(value)
    else:
        raise _Blocked("target receipt port is invalid")
    if not 1 <= port <= 65535:
        raise _Blocked("target receipt port is invalid")
    return port


def _read_target(evidence: Evidence, config: dict[str, str]) -> _Target:
    """Load and validate the local E03 receipt and its fixed pin location."""
    root = evidence.root
    data = _read_json_object(root / RECEIPT_PATH, "target receipt")

    alias = _string_field(data, "alias", "target receipt", 48)
    if not _ALIAS_RE.fullmatch(alias) or alias != _config_value(config, "QNX_SSH_HOST"):
        raise _Blocked("target receipt alias does not match configuration")

    user = _string_field(data, "user", "target receipt", 32)
    if not _USER_RE.fullmatch(user):
        raise _Blocked("target receipt account is invalid")
    configured_user = _config_value(config, "QNX_SSH_USER", required=False)
    if configured_user and user != configured_user:
        raise _Blocked("target receipt account does not match configuration")

    port = _valid_port(data.get("port"))
    if port != _config_port(config):
        raise _Blocked("target receipt port does not match configuration")

    expected_name = _config_value(config, "QNX_TARGET_WORKDIR")
    workdir = _valid_workdir(_string_field(data, "workdir", "target receipt", 220), expected_name)
    data_device = None
    if "data_device" in data:
        data_device = _string_field(data, "data_device", "target receipt", 40)
        if not _DATA_DEVICE_RE.fullmatch(data_device):
            raise _Blocked("target receipt data device is not a QNX disk partition")

    fingerprint = _string_field(data, "host_fingerprint", "target receipt", 64)
    if not _FINGERPRINT_RE.fullmatch(fingerprint):
        raise _Blocked("target receipt host fingerprint is invalid")

    scp_mode = _string_field(data, "scp_mode", "target receipt", 16)
    if scp_mode not in {"sftp", "legacy"}:
        raise _Blocked("target receipt SCP mode is invalid")

    ip = _valid_ip(_string_field(data, "ip", "target receipt", 15))

    vmx_raw = _string_field(data, "vmx", "target receipt", 32767)
    vmx = Path(vmx_raw)
    if (
        not vmx.is_absolute()
        or not re.fullmatch(r"[A-Za-z]:", vmx.drive)
        or vmx.suffix.casefold() != ".vmx"
    ):
        raise _Blocked("target receipt VMX path is invalid")

    pin = root / PIN_PATH
    _assert_regular(pin, "target host-key pin")
    try:
        if not 0 < pin.stat().st_size <= 131_072:
            raise _Blocked("target host-key pin is empty or too large")
    except OSError as exc:
        raise _Blocked("target host-key pin is unavailable") from exc

    return _Target(
        vmx=vmx,
        ip=ip,
        alias=alias,
        user=user,
        port=port,
        workdir=workdir,
        fingerprint=fingerprint,
        scp_mode=scp_mode,
        pin=pin,
        ssh=_tool("ssh"),
        scp=_tool("scp"),
        ssh_keygen=_tool("ssh-keygen"),
        data_device=data_device,
    )


def _check_vmx(evidence: Evidence, target: _Target, config: dict[str, str]) -> None:
    """Confirm the receipt VMX exists, is isolated, and is not linked elsewhere."""
    _assert_regular(target.vmx, "project VMX")
    if _is_link(target.vmx):
        raise _Blocked("project VMX is a linked path")
    if os.path.normcase(os.path.abspath(str(target.vmx))) != _norm_path(target.vmx):
        raise _Blocked("project VMX resolves outside its recorded path")

    vm_dir = _config_value(config, "QNX_VM_DIR", required=False)
    if vm_dir and not _within(target.vmx, vm_dir):
        raise _Blocked("project VMX is outside the configured VM directory")

    text = _read_text_limited(target.vmx, "project VMX", 1_048_576)
    present: dict[int, bool] = {}
    kinds: dict[int, str] = {}
    for line in text.splitlines():
        match = _VMX_LINE_RE.match(line.strip())
        if not match:
            continue
        index = int(match.group(1))
        key = match.group(2).casefold()
        value = match.group(3).strip()
        if key == "present":
            present[index] = value.casefold() == "true"
        else:
            kinds[index] = value.casefold()

    active = sorted(index for index, is_present in present.items() if is_present)
    if not active:
        raise _Blocked("project VMX has no active network adapter")
    for index in active:
        if kinds.get(index) not in {"nat", "hostonly"}:
            raise _Blocked("project VMX network is not NAT or host-only")

    summary = "\n".join(f"nic={index} connectionType={kinds[index]}" for index in active)
    evidence.record(
        STAGE,
        "vm-network",
        ["read", "project VMX", "network settings"],
        0,
        f"result=isolated\n{summary}",
    )


def _vmrun_paths(text: str) -> list[str]:
    """Extract running VM paths from ``vmrun -T ws list`` output."""
    paths: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        label, separator, value = stripped.partition(":")
        if separator and label.strip().casefold() == "total running vms":
            continue
        paths.append(stripped.strip('"'))
    return paths


def _check_vm_running(evidence: Evidence, target: _Target) -> None:
    """Require the recorded project VMX to appear in the running-VM list."""
    vmrun = vmrun_path()
    if vmrun is None:
        raise _Blocked("vmrun is unavailable")

    expected = _norm_path(target.vmx)

    def sanitize(stdout: str, _stderr: str) -> tuple[str, str]:
        paths = _vmrun_paths(stdout)
        running = any(_norm_path(path) == expected for path in paths)
        return (
            f"running_vm_count={len(paths)}\n"
            f"project_vm_running={'true' if running else 'false'}",
            "<vmrun stderr omitted>",
        )

    run = evidence.run(
        STAGE,
        "vm-state",
        [str(vmrun), "-T", "ws", "list"],
        timeout=30,
        command=["vmrun", "-T", "ws", "list"],
        sanitize=sanitize,
    )
    if run.timed_out or run.code is None:
        raise _Blocked("vmrun list timed out")
    if run.code != 0:
        raise _Blocked("vmrun list failed")
    paths = _vmrun_paths(run.stdout)
    if not any(_norm_path(path) == expected for path in paths):
        raise _Blocked("project VM is not running")


def _check_pin(evidence: Evidence, target: _Target) -> None:
    """Recompute the pin fingerprint and require the receipt endpoint key."""
    def sanitize(stdout: str, _stderr: str) -> tuple[str, str]:
        lines: list[str] = []
        for line in stdout.splitlines():
            match = _KEY_LINE_RE.match(line)
            if match:
                lines.append(
                    f"{match.group(1)} {match.group(2)} <target-endpoint> ({match.group(4)})"
                )
        return ("\n".join(lines) or "no key entries", "<ssh-keygen stderr omitted>")

    run = evidence.run(
        STAGE,
        "pin-fingerprint",
        [target.ssh_keygen, "-E", "sha256", "-lf", str(target.pin)],
        timeout=30,
        command=["ssh-keygen", "-E", "sha256", "-lf", "artifacts/env/target-known-hosts"],
        sanitize=sanitize,
    )
    if run.timed_out or run.code is None:
        raise _Blocked("target host-key pin inspection timed out")
    if run.code != 0:
        raise _Blocked("target host-key pin could not be inspected")

    entries: list[tuple[int, str, str, str]] = []
    for line in run.stdout.splitlines():
        match = _KEY_LINE_RE.match(line)
        if match:
            entries.append(
                (int(match.group(1)), match.group(2), match.group(3).strip(), match.group(4))
            )

    if len(entries) != 1:
        raise _Blocked("target host-key pin must contain exactly one key")
    bits, fingerprint, host, kind = entries[0]
    if fingerprint != target.fingerprint:
        raise _Blocked("target host-key fingerprint does not match the receipt")
    if bits != 256 or kind.casefold() != "ed25519":
        raise _Blocked("target host-key pin is not an Ed25519 key")
    expected_host = target.ip if target.port == 22 else f"[{target.ip}]:{target.port}"
    if host != expected_host:
        raise _Blocked("target host-key pin does not match the receipt endpoint")

    evidence.record(
        STAGE,
        "pin-check",
        ["verify", "artifacts/env/target-known-hosts", "receipt fingerprint"],
        0,
        "pin_entries=1\nkey_type=ed25519\nfingerprint=matched\nendpoint=matched",
    )


def _ssh_pairs(text: str) -> list[tuple[str, str]]:
    """Return lower-cased key/value pairs from ``ssh -G`` output."""
    pairs: list[tuple[str, str]] = []
    for line in text.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            pairs.append((parts[0].casefold(), parts[1].strip()))
    return pairs


def _values(pairs: list[tuple[str, str]], key: str) -> list[str]:
    """Return every value for one ``ssh -G`` key."""
    return [value for name, value in pairs if name == key]


def _none_or_unset(values: list[str]) -> bool:
    """Require an absent setting or an explicit ``none`` value."""
    return all(value.casefold() in {"", "none"} for value in values)


def _check_ssh_alias(evidence: Evidence, target: _Target) -> None:
    """Require the alias to resolve to the receipt endpoint without indirection."""
    def sanitize(stdout: str, _stderr: str) -> tuple[str, str]:
        pairs = _ssh_pairs(stdout)
        host_ok = bool(_values(pairs, "hostname")) and all(
            value == target.ip for value in _values(pairs, "hostname")
        )
        user_ok = bool(_values(pairs, "user")) and all(
            value == target.user for value in _values(pairs, "user")
        )
        port_ok = bool(_values(pairs, "port")) and all(
            value == str(target.port) for value in _values(pairs, "port")
        )
        proxy_ok = _none_or_unset(_values(pairs, "proxycommand")) and _none_or_unset(
            _values(pairs, "proxyjump")
        )
        alias_ok = _none_or_unset(_values(pairs, "hostkeyalias"))
        command_ok = all(
            _none_or_unset(_values(pairs, key))
            for key in ("remotecommand", "localcommand", "knownhostscommand")
        )
        return (
            f"hostname_matches={'true' if host_ok else 'false'}\n"
            f"user_matches={'true' if user_ok else 'false'}\n"
            f"port_matches={'true' if port_ok else 'false'}\n"
            f"proxies_absent={'true' if proxy_ok else 'false'}\n"
            f"hostkeyalias_absent={'true' if alias_ok else 'false'}\n"
            f"commands_absent={'true' if command_ok else 'false'}",
            "<ssh -G stderr omitted>",
        )

    run = evidence.run(
        STAGE,
        "ssh-alias-config",
        [target.ssh, "-G", target.alias],
        timeout=30,
        command=["ssh", "-G", target.alias],
        sanitize=sanitize,
    )
    if run.timed_out or run.code is None:
        raise _Blocked("SSH alias configuration timed out")
    if run.code != 0:
        raise _Blocked("SSH alias configuration could not be resolved")

    pairs = _ssh_pairs(run.stdout)
    hostnames = _values(pairs, "hostname")
    users = _values(pairs, "user")
    ports = _values(pairs, "port")
    if not hostnames or any(value != target.ip for value in hostnames):
        raise _Blocked("SSH alias hostname does not match the receipt")
    if not users or any(value != target.user for value in users):
        raise _Blocked("SSH alias account does not match the receipt")
    if not ports or any(value != str(target.port) for value in ports):
        raise _Blocked("SSH alias port does not match the receipt")
    if not _none_or_unset(_values(pairs, "proxycommand")) or not _none_or_unset(
        _values(pairs, "proxyjump")
    ):
        raise _Blocked("SSH alias uses a proxy")
    if not _none_or_unset(_values(pairs, "hostkeyalias")):
        raise _Blocked("SSH alias sets HostKeyAlias")
    for key in ("remotecommand", "localcommand", "knownhostscommand"):
        if not _none_or_unset(_values(pairs, key)):
            raise _Blocked("SSH alias defines a local or remote command")

    evidence.record(
        STAGE,
        "ssh-alias-check",
        ["verify", target.alias, "hostname user port proxies HostKeyAlias"],
        0,
        "endpoint=matched\nproxies=none\nhostkeyalias=none\ncommands=none",
    )


def _audit(evidence: Evidence, config: dict[str, str]) -> _Target:
    """Fail-closed target identity, VM, pin, and alias verification."""
    target = _read_target(evidence, config)
    _check_vmx(evidence, target, config)
    _check_vm_running(evidence, target)
    _check_pin(evidence, target)
    _check_ssh_alias(evidence, target)
    evidence.record(
        STAGE,
        "target-identity",
        ["verify", "receipt", "pin", "ssh -G", "vmrun"],
        0,
        "receipt=valid\npin=matched\nalias=matched\nproxies=none\nvm=isolated-running",
    )
    return target


def _normalize_files(raw: object) -> dict[str, str]:
    """Validate the manifest file map and return lower-case SHA-256 digests."""
    if not isinstance(raw, dict) or set(raw) != set(RELEASE_FILES):
        raise _Failed("build manifest file list is invalid")
    result: dict[str, str] = {}
    for name in RELEASE_FILES:
        value = raw[name]
        if not isinstance(value, str):
            raise _Failed("build manifest contains an invalid hash")
        text = value.strip()
        if text.casefold().startswith("sha256:"):
            text = text[7:].strip()
        if not _SHA256_RE.fullmatch(text):
            raise _Failed("build manifest contains an invalid hash")
        result[name] = text.lower()
    return result


def _checked_build(
    evidence: Evidence, manifest: dict[str, Any]
) -> tuple[str, dict[str, str], Path]:
    """Re-verify the parent-verified build manifest and local artifacts."""
    if not isinstance(manifest, dict):
        raise _Failed("build manifest is invalid")
    build_id = manifest.get("build_id")
    if not isinstance(build_id, str) or not _BUILD_ID_RE.fullmatch(build_id):
        raise _Failed("build manifest ID is invalid")
    files = _normalize_files(manifest.get("files"))

    build_root = evidence.root / "artifacts" / "build"
    try:
        root_resolved = build_root.resolve(strict=True)
    except OSError as exc:
        raise _Failed("build output directory is unavailable") from exc
    base = build_root / build_id
    if _is_link(base):
        raise _Failed("verified build output directory is not safe")
    try:
        if not base.is_dir():
            raise _Failed("verified build output is missing")
        base_resolved = base.resolve(strict=True)
    except OSError as exc:
        raise _Failed("verified build output is missing") from exc
    if not _within(base_resolved, root_resolved):
        raise _Failed("verified build output is outside the build directory")

    lines: list[str] = []
    for name in RELEASE_FILES:
        path = base / name
        try:
            info = path.lstat()
        except OSError as exc:
            raise _Failed(f"build artifact {name} is missing") from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise _Failed(f"build artifact {name} is not a plain file")
        try:
            resolved = path.resolve(strict=True)
            digest = _sha256_file(resolved)
        except OSError as exc:
            raise _Failed(f"build artifact {name} is unreadable") from exc
        if resolved.parent != base_resolved:
            raise _Failed(f"build artifact {name} resolves outside the build directory")
        if digest != files[name]:
            raise _Failed(f"build artifact {name} does not match the manifest")
        lines.append(f"{name} {digest}")

    evidence.record(
        STAGE,
        "build-artifacts",
        ["verify", f"artifacts/build/{build_id}", "sha256"],
        0,
        "\n".join(lines),
    )
    return build_id, files, base


def _verified_bundle_kb(base: Path) -> int:
    """Return the rounded-up release payload size of a verified build.

    The files were already hash-checked by ``_checked_build``; this second
    pass only reads their sizes and still rejects a link or non-file that was
    swapped in afterwards.
    """
    total = 0
    for name in RELEASE_FILES:
        path = base / name
        try:
            info = path.lstat()
        except OSError as exc:
            raise _Failed(f"build artifact {name} size is unavailable") from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise _Failed(f"build artifact {name} is not a plain file")
        total += info.st_size
    return (total + 1023) // 1024


def _target_record(target: _Target) -> dict[str, Any]:
    """Return the local deployment receipt view of a validated target."""
    return {
        "vmx": str(target.vmx),
        "ip": target.ip,
        "alias": target.alias,
        "user": target.user,
        "port": target.port,
        "workdir": target.workdir,
        "host_fingerprint": target.fingerprint,
    }


def _read_deployed(evidence: Evidence) -> dict[str, Any]:
    """Read the deployment receipt produced by a successful deploy."""
    return _read_json_object(evidence.root / DEPLOYED_PATH, "deployment receipt")


def _receipt_path(evidence: Evidence, build_id: str) -> Path:
    """Return the per-build deployment receipt path for one verified build."""
    return evidence.root / RECEIPTS_PATH / f"{build_id}.json"


def _archive_previous_deploy(evidence: Evidence) -> None:
    """Preserve the previous latest pointer under its own build ID.

    The archived bytes are not re-validated against the current artifact list:
    an older release legitimately has fewer files.  Only the build ID is
    checked, so the archive stays historical and never authorizes a deployment.
    """
    source = evidence.root / DEPLOYED_PATH
    if not source.exists():
        return
    previous = _read_json_object(source, "deployment receipt")
    build_id = previous.get("build_id")
    if not isinstance(build_id, str) or not _BUILD_ID_RE.fullmatch(build_id):
        raise _Blocked("existing deployment receipt has no valid build ID")
    destination = _receipt_path(evidence, build_id)
    if destination.exists():
        return
    try:
        content = source.read_bytes()
    except OSError as exc:
        raise _Blocked("existing deployment receipt is unreadable") from exc
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _Blocked("previous deployment receipt could not be archived") from exc
    try:
        with destination.open("xb") as handle:
            handle.write(content)
    except FileExistsError:
        return
    except OSError as exc:
        raise _Blocked("previous deployment receipt could not be archived") from exc


def _validate_deployed_build(
    deployed: dict[str, Any], build_id: str, files: dict[str, str]
) -> None:
    """Reject a deployment receipt from a different or stale build."""
    if deployed.get("build_id") != build_id:
        raise _Blocked("deployment receipt does not match the verified build")
    try:
        recorded = _normalize_files(deployed.get("files"))
    except _Failed as exc:
        raise _Blocked("deployment receipt file list is invalid") from exc
    if recorded != files:
        raise _Blocked("deployment receipt files do not match the verified build")


def _validate_deployed_target(
    deployed: dict[str, Any], target: _Target, build_id: str, files: dict[str, str]
) -> str:
    """Require the receipt to describe the currently verified target."""
    if deployed.get("target") != _target_record(target):
        raise _Blocked("deployment receipt target identity does not match")
    release = target.release_dir(build_id)
    if deployed.get("release_dir") != release:
        raise _Blocked("deployment receipt release directory does not match")
    if deployed.get("scp_mode") not in {"sftp", "legacy"}:
        raise _Blocked("deployment receipt SCP mode is invalid")
    if deployed.get("remote_verify") not in {"sha256sum", "download"}:
        raise _Blocked("deployment receipt verification mode is invalid")
    if deployed.get("build_id") != build_id:
        raise _Blocked("deployment receipt does not match the verified build")
    try:
        recorded = _normalize_files(deployed.get("files"))
    except _Failed as exc:
        raise _Blocked("deployment receipt file list is invalid") from exc
    if recorded != files:
        raise _Blocked("deployment receipt files do not match the verified build")
    return release


def _common_ssh_options(target: _Target) -> list[str]:
    """Return the fixed fail-closed OpenSSH options shared by SSH and SCP."""
    return [
        "BatchMode=yes",
        "ConnectTimeout=5",
        "StrictHostKeyChecking=yes",
        "UpdateHostKeys=no",
        "ForwardAgent=no",
        "ClearAllForwardings=yes",
        f"UserKnownHostsFile={target.pin}",
        "GlobalKnownHostsFile=none",
        "Ciphers=aes256-ctr",
        "MACs=hmac-sha2-256-etm@openssh.com",
        "HostKeyAlgorithms=ssh-ed25519",
        "ControlMaster=no",
        "ControlPath=none",
        "PermitLocalCommand=no",
        "ProxyCommand=none",
        "ProxyJump=none",
        "RequestTTY=no",
    ]


def _ssh_argv(target: _Target, remote_command: str) -> list[str]:
    """Build one SSH invocation pinned to the receipt endpoint."""
    argv = [target.ssh]
    if target.ssh_config is not None:
        argv.extend(("-F", str(target.ssh_config)))
    if target.identity is not None:
        argv.extend(("-i", str(target.identity)))
    for option in _common_ssh_options(target):
        argv.extend(("-o", option))
    for option in (
        f"HostName={target.ip}",
        f"User={target.user}",
        f"Port={target.port}",
    ):
        argv.extend(("-o", option))
    argv.extend((target.alias, remote_command))
    return argv


def _scp_argv(
    target: _Target, source: str, destination: str, *, legacy: bool
) -> list[str]:
    """Build one SCP invocation pinned to the receipt endpoint."""
    argv = [target.scp]
    if target.ssh_config is not None:
        argv.extend(("-F", str(target.ssh_config)))
    if target.identity is not None:
        argv.extend(("-i", str(target.identity)))
    for option in _common_ssh_options(target):
        argv.extend(("-o", option))
    for option in (f"HostName={target.ip}", f"User={target.user}"):
        argv.extend(("-o", option))
    argv.extend(("-P", str(target.port)))
    if legacy:
        argv.append("-O")
    argv.extend((source, destination))
    return argv


def _scrub(
    text: str,
    target: _Target,
    release: str | None = None,
    secret_values: tuple[str, ...] = (),
) -> str:
    """Remove target-specific private paths, identity, and runtime secrets."""
    replacements: list[tuple[str, str]] = []
    if release:
        replacements.append((release, "<target-release>"))
    replacements.extend(
        (
            (str(target.pin), "<target-pin>"),
            (target.workdir, "<target-workdir>"),
            (str(target.vmx), "<target-vmx>"),
            (target.ip, "<target-ip>"),
            (target.user, "<target-user>"),
        )
    )
    if target.ssh_config is not None:
        replacements.append((str(target.ssh_config), "<target-ssh-config>"))
    if target.identity is not None:
        replacements.append((str(target.identity), "<target-identity>"))
    for secret in secret_values:
        if secret:
            replacements.append((secret, "<redacted-token>"))
    for value, label in replacements:
        if value:
            text = text.replace(value, label)
    return text


def _run_remote(
    evidence: Evidence,
    target: _Target,
    remote_command: str,
    *,
    stage: str = STAGE,
    label: str,
    release: str | None = None,
    timeout: int = 30,
) -> Run:
    """Execute one fixed remote command and log it with target values masked."""
    argv = _ssh_argv(target, remote_command)
    shown = [_scrub(item, target, release) for item in argv]

    def sanitize(stdout: str, stderr: str) -> tuple[str, str]:
        return _scrub(stdout, target, release), _scrub(stderr, target, release)

    return evidence.run(
        stage,
        label,
        argv,
        timeout=timeout,
        command=shown,
        sanitize=sanitize,
    )


def _run_scp(
    evidence: Evidence,
    target: _Target,
    source: str,
    destination: str,
    *,
    label: str,
    legacy: bool,
    release: str | None = None,
) -> Run:
    """Execute one SCP transfer and log it with target values masked."""
    argv = _scp_argv(target, source, destination, legacy=legacy)
    shown = [_scrub(item, target, release) for item in argv]

    def sanitize(stdout: str, stderr: str) -> tuple[str, str]:
        return _scrub(stdout, target, release), _scrub(stderr, target, release)

    return evidence.run(
        STAGE,
        label,
        argv,
        timeout=30,
        command=shown,
        sanitize=sanitize,
    )


def _sftp_missing(run: Run) -> bool:
    """Recognize only the documented SFTP-subsystem-unavailable failure."""
    return bool(_SFTP_MISSING_RE.search(run.stdout + "\n" + run.stderr))


def _scp_transfer(
    evidence: Evidence,
    target: _Target,
    source: str,
    destination: str,
    *,
    label: str,
    legacy: bool,
    release: str,
) -> tuple[Run, bool]:
    """Run one SCP transfer, retrying with legacy SCP only when SFTP is absent."""
    run = _run_scp(
        evidence,
        target,
        source,
        destination,
        label=label,
        legacy=legacy,
        release=release,
    )
    if run.code == 0 or legacy or run.timed_out or not _sftp_missing(run):
        return run, legacy
    retry = _run_scp(
        evidence,
        target,
        source,
        destination,
        label=f"{label}-legacy",
        legacy=True,
        release=release,
    )
    if retry.code == 0:
        evidence.record(
            STAGE,
            "scp-legacy-fallback",
            ["scp", "-O", "verified transfer"],
            0,
            "SFTP subsystem reported unavailable; legacy SCP transfer verified",
        )
    return retry, True


def _sh_quote(value: str) -> str:
    """Quote one constant remote-shell argument."""
    return "'" + value.replace("'", "'\\''") + "'"


def _create_script(target: _Target, release: str) -> str:
    """Return the fixed preflight and exclusive release-directory creation script."""
    workdir = _sh_quote(target.workdir)
    release_path = _sh_quote(release)
    return (
        f"test -d {workdir} || {{ echo rl:workdir-missing; exit 11; }}; "
        f"test ! -L {workdir} || {{ echo rl:workdir-symlink; exit 12; }}; "
        f"test -d {workdir}/bin || {{ echo rl:bin-missing; exit 13; }}; "
        f"test ! -L {workdir}/bin || {{ echo rl:bin-symlink; exit 14; }}; "
        f"test ! -L {release_path} || {{ echo rl:release-symlink; exit 22; }}; "
        f"test ! -e {release_path} || {{ echo rl:release-exists; exit 27; }}; "
        f"mkdir {release_path} || {{ echo rl:mkdir-failed; exit 28; }}"
    )


def _space_probe_script(target: _Target) -> str:
    """Return the fixed layout-safe ``df`` probe for the deployment data path.

    ``bin`` is preferred because it is the directory that receives the
    release.  When it is absent, the already audited work directory is the
    fallback location on the same filesystem.  Both choices reject symbolic
    links exactly like the release layout preflight, and no caller-controlled
    path reaches the remote shell.
    """
    workdir = _sh_quote(target.workdir)
    return (
        f"test -d {workdir} || {{ echo rl:workdir-missing; exit 11; }}; "
        f"test ! -L {workdir} || {{ echo rl:workdir-symlink; exit 12; }}; "
        f"if [ -d {workdir}/bin ]; then "
        f"test ! -L {workdir}/bin || {{ echo rl:bin-symlink; exit 14; }}; "
        f"p={workdir}/bin; "
        f"else "
        f"test ! -L {workdir}/bin || {{ echo rl:bin-symlink; exit 14; }}; "
        f"if [ -e {workdir}/bin ]; then echo rl:bin-not-directory; exit 13; fi; "
        f"p={workdir}; fi; "
        f"echo \"{SPACE_PROBE_PREFIX}$p\"; "
        f"df -k \"$p\""
    )


def _hash_script(target: _Target, release: str) -> str:
    """Return the fixed symlink-safe layout check and SHA-256 script."""
    workdir = _sh_quote(target.workdir)
    release_path = _sh_quote(release)
    names = " ".join(RELEASE_FILES)
    paths = " ".join(_sh_quote(f"{release}/{name}") for name in RELEASE_FILES)
    return (
        f"test -d {workdir} || {{ echo rl:workdir-missing; exit 11; }}; "
        f"test ! -L {workdir} || {{ echo rl:workdir-symlink; exit 12; }}; "
        f"test -d {workdir}/bin || {{ echo rl:bin-missing; exit 13; }}; "
        f"test ! -L {workdir}/bin || {{ echo rl:bin-symlink; exit 14; }}; "
        f"test -d {release_path} || {{ echo rl:release-missing; exit 21; }}; "
        f"test ! -L {release_path} || {{ echo rl:release-symlink; exit 22; }}; "
        f"for f in {names}; do "
        f"test -f {release_path}/\"$f\" || {{ echo \"rl:missing:$f\"; exit 23; }}; "
        f"test ! -L {release_path}/\"$f\" || {{ echo \"rl:symlink:$f\"; exit 24; }}; "
        f"done; "
        f"command -v sha256sum >/dev/null 2>&1 || exit 25; "
        f"sha256sum {paths} || exit 26"
    )


def _chmod_script(release: str) -> str:
    """Return the fixed executable-bit script for the published native binaries."""
    paths = " ".join(_sh_quote(f"{release}/{name}") for name in BINARIES)
    return f"chmod u+x {paths}"


def _create_release(evidence: Evidence, target: _Target, release: str) -> None:
    """Create the new exclusive release directory after safe-parent checks."""
    run = _run_remote(
        evidence,
        target,
        _create_script(target, release),
        label="deploy-create-release",
        release=release,
    )
    if run.timed_out or run.code is None:
        raise _Blocked("target release setup timed out")
    if run.code == 255:
        raise _Blocked("SSH transport failed during release setup")
    if run.code == 0:
        return
    if run.code in _LAYOUT_REASONS:
        raise _Blocked(_LAYOUT_REASONS[run.code])
    raise _Failed("target release directory could not be created")


def _upload(
    evidence: Evidence,
    target: _Target,
    base: Path,
    release: str,
    scp_mode: str,
) -> str:
    """Upload the fixed release files without overwriting and return the mode used."""
    legacy = scp_mode == "legacy"
    for name in RELEASE_FILES:
        source = str(base / name)
        destination = f"{target.alias}:{release}/{name}"
        run, legacy = _scp_transfer(
            evidence,
            target,
            source,
            destination,
            label=f"upload-{name}",
            legacy=legacy,
            release=release,
        )
        if run.timed_out or run.code is None:
            raise _Blocked("SCP upload timed out")
        if run.code == 255:
            raise _Blocked("SCP transport failed during upload")
        if run.code != 0:
            raise _Blocked("SCP upload failed")
    return "legacy" if legacy else "sftp"


def _chmod_binaries(evidence: Evidence, target: _Target, release: str) -> None:
    """Set the executable bit only on this build's native binaries."""
    run = _run_remote(
        evidence,
        target,
        _chmod_script(release),
        label="deploy-chmod",
        release=release,
    )
    if run.timed_out or run.code is None:
        raise _Blocked("executable-mode update timed out")
    if run.code == 255:
        raise _Blocked("SSH transport failed during executable-mode update")
    if run.code != 0:
        raise _Failed("executable mode could not be set")


def _parse_hashes(text: str) -> dict[str, str]:
    """Parse ``sha256sum`` output keyed by basename, rejecting duplicates."""
    hashes: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2 or not _SHA256_RE.fullmatch(parts[0]):
            continue
        path = parts[1].strip()
        if path.startswith("*"):
            path = path[1:]
        name = Path(path).name
        if name not in RELEASE_FILES or name in hashes:
            return {}
        hashes[name] = parts[0].lower()
    return hashes


def _verify_by_download(
    evidence: Evidence,
    target: _Target,
    release: str,
    build_id: str,
    files: dict[str, str],
    label_prefix: str,
    scp_mode: str,
) -> tuple[str, str]:
    """Download the release files into a private temp area and compare hashes."""
    build_root = evidence.root / "artifacts" / "build"
    try:
        build_root.mkdir(parents=True, exist_ok=True)
        temporary = Path(
            tempfile.mkdtemp(prefix=f".verify-{build_id}-", dir=str(build_root))
        )
    except OSError as exc:
        raise _Failed("local verification directory is unavailable") from exc

    legacy = scp_mode == "legacy"
    try:
        for name in RELEASE_FILES:
            destination = temporary / name
            run, legacy = _scp_transfer(
                evidence,
                target,
                f"{target.alias}:{release}/{name}",
                str(destination),
                label=f"{label_prefix}-download-{name}",
                legacy=legacy,
                release=release,
            )
            if run.timed_out or run.code is None:
                raise _Blocked("SCP download for verification timed out")
            if run.code == 255:
                raise _Blocked("SCP transport failed during verification download")
            if run.code != 0:
                raise _Blocked("SCP download for verification failed")
            try:
                info = destination.lstat()
            except OSError as exc:
                raise _Blocked("downloaded artifact is unavailable") from exc
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise _Blocked("downloaded artifact is not a plain file")
            try:
                digest = _sha256_file(destination)
            except OSError as exc:
                raise _Failed("downloaded artifact is unreadable") from exc
            if digest != files[name]:
                raise _Failed("downloaded artifact does not match the verified build")
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    return "download", "legacy" if legacy else "sftp"


def _verify_remote_hashes(
    evidence: Evidence,
    target: _Target,
    release: str,
    build_id: str,
    files: dict[str, str],
    *,
    label_prefix: str,
    scp_mode: str,
) -> tuple[str, str]:
    """Verify remote artifacts with sha256sum or a fresh download comparison."""
    run = _run_remote(
        evidence,
        target,
        _hash_script(target, release),
        label=f"{label_prefix}-remote-hash",
        release=release,
    )
    if run.timed_out or run.code is None:
        raise _Blocked("remote artifact verification timed out")
    if run.code == 255:
        raise _Blocked("SSH transport failed during artifact verification")

    effective_mode = scp_mode
    if run.code == 0:
        if _parse_hashes(run.stdout) != files:
            raise _Failed("remote artifact hashes do not match the verified build")
        verify_mode = "sha256sum"
    elif run.code == 25:
        evidence.record(
            STAGE,
            f"{label_prefix}-hash-tool",
            ["verify", "sha256sum", "availability"],
            None,
            "sha256sum is unavailable; download comparison used",
        )
        verify_mode, effective_mode = _verify_by_download(
            evidence,
            target,
            release,
            build_id,
            files,
            label_prefix,
            scp_mode,
        )
    elif run.code in _LAYOUT_REASONS:
        raise _Blocked(_LAYOUT_REASONS[run.code])
    else:
        raise _Failed("remote artifact verification failed")

    evidence.record(
        STAGE,
        f"{label_prefix}-remote-verify",
        ["verify", "<target-release>", "sha256"],
        0,
        f"mode={verify_mode}\nfiles={len(files)}\nresult=matched",
    )
    return verify_mode, effective_mode


def _probe_command(release: str, binary: str, arguments: tuple[str, ...]) -> str:
    """Return one fixed probe command executed from the release directory."""
    path = _sh_quote(f"./{binary}")
    prefix = f"cd {_sh_quote(release)} && exec "
    if binary == SCRIPT:
        return prefix + f"sh {path}"
    if not arguments:
        return prefix + path
    return prefix + " ".join((path, *(_sh_quote(argument) for argument in arguments)))


def _probe_entry(probe_id: str) -> dict[str, Any]:
    """Return a fresh NOT_RUN smoke record for one fixed probe."""
    return {
        "id": probe_id,
        "result": "NOT_RUN",
        "exit_code": None,
        "evidence": [],
        "detail": "Not executed.",
    }


def _write_smoke(evidence: Evidence, probes: list[dict[str, Any]]) -> None:
    """Write the per-session smoke report."""
    write_json(evidence.log_dir / "smoke.json", {"probes": probes})


def _smoke_label(code: int) -> str:
    """Map an action status to its documented label."""
    return {0: "PASS", 2: "FAIL", 3: "BLOCKED"}.get(code, "BLOCKED")


def _finish_smoke(
    evidence: Evidence,
    probes: list[dict[str, Any]],
    *,
    forced: int | None = None,
    reason: str | None = None,
) -> int:
    """Persist the smoke report, preserve individual results, and return status."""
    if reason:
        for entry in probes:
            if entry["result"] == "NOT_RUN":
                entry["detail"] = f"Not executed: {reason}"
    if any(entry["result"] == "FAIL" for entry in probes):
        code = 2
    elif forced is not None:
        code = forced
    elif any(entry["result"] == "BLOCKED" for entry in probes):
        code = 3
    elif any(entry["result"] != "PASS" for entry in probes):
        code = 3
    else:
        code = 0

    try:
        _write_smoke(evidence, probes)
    except OSError:
        print("target-smoke: smoke report could not be written", file=sys.stderr)
        return 3 if code == 3 else 2

    for entry in probes:
        exit_text = "null" if entry["exit_code"] is None else str(entry["exit_code"])
        print(f"{entry['id']}: {entry['result']} (exit {exit_text})")
    print(f"target-smoke: {_smoke_label(code)}")
    if reason:
        print(f"target-smoke detail: {reason}", file=sys.stderr)

    detail = reason or "required probes completed"
    try:
        evidence.record(
            STAGE,
            "smoke-result",
            ["rl.py", "target-smoke"],
            code,
            f"result={_smoke_label(code)}\n{detail}",
        )
    except OSError:
        print("target-smoke: result evidence could not be written", file=sys.stderr)
        code = 3 if code == 3 else 2
    return code


def _supervisor_run(
    evidence: Evidence,
    target: _Target,
    release: str,
    preset: str,
    run_id: str,
    timeout: int,
) -> Run:
    """Run one fixed supervisor preset from the deployed release directory."""
    command = (
        f"cd {_sh_quote(release)} && exec ./rl-supervisor "
        f"--preset {_sh_quote(preset)} --run-id {_sh_quote(run_id)}"
    )
    return _run_remote(
        evidence,
        target,
        command,
        stage="T02",
        label=f"supervisor-{preset}",
        release=release,
        timeout=timeout,
    )


def _require_remote_run(run: Run, label: str) -> None:
    """Map one supervisor invocation to the runner's blocked or failed status."""
    if run.timed_out:
        raise _Failed(f"{label} exceeded the bounded host timeout")
    if run.code is None:
        raise _Blocked(f"{label} did not report an exit status")
    if run.code == 255:
        raise _Blocked(f"SSH transport failed during {label}")
    if run.code == 3:
        raise _Blocked(f"{label} reported a permission blocker")
    if run.code != 0:
        raise _Failed(f"{label} exited with status {run.code}")


def _text_sha256(text: str) -> str:
    """Return the SHA-256 digest of one captured raw stream."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _marker_lines(text: str, prefix: str) -> list[str]:
    """Return trimmed lines that begin with one exact marker prefix."""
    return [line.strip() for line in text.splitlines() if line.strip().startswith(prefix)]


def _check_name_check(text: str, run_id: str) -> None:
    """Require exactly one passing name-service preflight marker."""
    lines = _marker_lines(text, "T02 name-check result=")
    if len(lines) != 1:
        raise _Failed("name-service preflight marker is missing or duplicated")
    match = _NAME_CHECK_RE.fullmatch(lines[0])
    if match is None or match["run_id"] != run_id:
        raise _Failed("name-service preflight marker does not match the run")
    if match["result"] != "PASS":
        raise _Failed("name-service preflight did not pass")


def _check_baseline_marker(text: str, run_id: str) -> dict[str, int]:
    """Parse and validate the single terminal baseline marker."""
    lines = _marker_lines(text, "T02 baseline result=")
    if len(lines) != 1:
        raise _Failed("baseline terminal marker is missing or duplicated")
    terminal = [line.strip() for line in text.splitlines() if line.strip()]
    if not terminal or terminal[-1] != lines[0]:
        raise _Failed("baseline terminal marker is not the final stdout line")
    if not lines[0].startswith("T02 baseline result=PASS "):
        raise _Failed("baseline terminal marker did not report PASS")
    match = _BASELINE_RE.fullmatch(lines[0])
    if match is None or match["run_id"] != run_id:
        raise _Failed("baseline terminal marker does not match the run")
    return {
        name: int(match[name])
        for name in ("completed", "skipped", "rpc_ok", "normal", "degraded", "misses", "reaped")
    }


def _check_watchdog_evidence(stdout: str, stderr: str, run_id: str) -> dict[str, Any]:
    """Validate the explicit default-watchdog diagnostic capture.

    The diagnostic must fail with exit 2 only after the unchanged 60 s hard
    deadline, identify the phase, and prove that the supervisor reaped its
    three registered children with SIGKILL (never the child-side SIGALRM).
    """
    markers = _marker_lines(stdout, "RL_WATCHDOG_TIMEOUT ")
    if not markers:
        raise _Failed("watchdog-check did not reach the 60 s watchdog")
    if len(markers) != 1:
        raise _Failed("watchdog timeout marker is missing or duplicated")
    marker = _WATCHDOG_MARKER_RE.fullmatch(markers[0])
    if marker is None:
        raise _Failed("watchdog timeout marker is malformed")
    elapsed_ns = int(marker["elapsed_ns"])
    if elapsed_ns < WATCHDOG_MIN_ELAPSED_NS:
        raise _Failed("watchdog fired before the 60 s deadline")
    if marker["reason"] != "watchdog" or marker["detail"] != "before-t0":
        raise _Failed("watchdog timeout marker reported the wrong failure")

    terminal = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not terminal:
        raise _Failed("watchdog-check produced no terminal marker")
    failure = _WATCHDOG_TERMINAL_RE.fullmatch(terminal[-1])
    if failure is None or failure["run_id"] != run_id:
        raise _Failed("watchdog-check terminal failure marker is invalid")

    child_lines = _marker_lines(stderr, "T02 supervisor service=")
    if len(child_lines) != 3:
        raise _Failed("watchdog-check did not report exactly three children")
    pids: dict[str, int] = {}
    seen_pids: set[int] = set()
    for line in child_lines:
        child = _WATCHDOG_CHILD_RE.fullmatch(line)
        if child is None:
            raise _Failed("watchdog-check child evidence is malformed")
        service = child["service"]
        if service in pids:
            raise _Failed("watchdog-check child evidence is duplicated")
        if int(child["ready_error"]) != 0 or child["report"] != "ready":
            raise _Failed("watchdog-check child was not cleanly ready")
        if child["exit"] != "signal:9":
            raise _Failed("watchdog-check child was not reaped after SIGKILL")
        pid = int(child["pid"])
        if pid <= 0 or pid in seen_pids:
            raise _Failed("watchdog-check child PIDs are not distinct")
        pids[service] = pid
        seen_pids.add(pid)
    if set(pids) != {"sensor", "fusion", "control"}:
        raise _Failed("watchdog-check child reports are incomplete")
    return {
        "elapsed_ns": elapsed_ns,
        "reason": marker["reason"],
        "detail": marker["detail"],
        "pids": pids,
    }


def _cycle_row(match: re.Match[str]) -> _CycleRow:
    """Convert one parsed cycle line into a typed row."""
    return _CycleRow(
        service=match["service"],
        index=int(match["index"]),
        release_us=int(match["release"]),
        start_us=int(match["start"]),
        finish_us=int(match["finish"]),
        state=match["state"],
        err=int(match["err"]),
        sample_seq=int(match["seq"]),
        sample_time_us=int(match["sample_time"]),
        speed_mm_s=int(match["speed"]),
    )


def _expected_speed(sample_seq: int) -> int:
    """Return the fixed deterministic sensor speed for one sample sequence."""
    return _SPEED_BASE + ((_SENSOR_SEED + _SPEED_STEP * sample_seq) % _SPEED_MODULUS)


def _check_cycle_row(row: _CycleRow) -> None:
    """Require a cycle row to carry only states and fields valid for its service."""
    if row.state not in _CYCLE_STATES[row.service]:
        raise _Failed(f"baseline {row.service} cycle state is invalid")
    if row.start_us < row.release_us or row.finish_us < row.start_us:
        raise _Failed(f"baseline {row.service} cycle timing is inconsistent")
    if row.state == "SKIP":
        if row.start_us != row.finish_us:
            raise _Failed(f"baseline {row.service} skipped cycle timing is invalid")
        if row.speed_mm_s != -1 or row.sample_seq != -1 or row.sample_time_us != -1:
            raise _Failed(f"baseline {row.service} skipped cycle carries sample data")
        return
    if row.state in {"VALID", "NORMAL"}:
        if (
            row.err != 0
            or row.sample_seq < 0
            or row.sample_time_us < 0
            or row.speed_mm_s < 0
        ):
            raise _Failed(f"baseline {row.service} {row.state} cycle output is invalid")
        if row.sample_time_us > row.finish_us:
            raise _Failed(f"baseline {row.service} sample timestamp is in the future")
        if row.start_us - row.sample_time_us > _MAX_SAMPLE_AGE_US:
            raise _Failed(f"baseline {row.service} sample is older than the age limit")
        if row.speed_mm_s != _expected_speed(row.sample_seq):
            raise _Failed(f"baseline {row.service} speed does not match the seeded formula")
    if row.service == "sensor" and row.state == "VALID":
        if row.sample_seq != row.index:
            raise _Failed("baseline sensor sample sequence does not match its cycle index")
        if not row.start_us <= row.sample_time_us <= row.finish_us:
            raise _Failed("baseline sensor sample time is outside its cycle")
    elif row.service == "fusion" and row.state == "INVALID":
        if row.sample_seq != -1 or row.sample_time_us != -1 or row.speed_mm_s != -1:
            raise _Failed("baseline fusion INVALID cycle carries sample data")
    elif row.service == "control" and row.state == "DEGRADED":
        if row.speed_mm_s != 0 or row.sample_seq != -1 or row.sample_time_us != -1:
            raise _Failed("baseline control DEGRADED cycle output is invalid")


def _parse_t02_cycles(text: str, run_id: str) -> dict[str, Any]:
    """Validate complete per-cycle evidence for all three T02 services."""
    rows: dict[str, dict[int, _CycleRow]] = {service: {} for service in _CYCLE_SPECS}
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("T02 cycle "):
            continue
        match = _CYCLE_RE.fullmatch(line)
        if match is None:
            raise _Failed("baseline cycle line is malformed")
        if match["run_id"] != run_id:
            raise _Failed("baseline cycle run ID does not match")
        row = _cycle_row(match)
        expected, _period = _CYCLE_SPECS[row.service]
        if row.index >= expected or row.index in rows[row.service]:
            raise _Failed(f"baseline {row.service} cycle index is missing, duplicate, or out of range")
        _check_cycle_row(row)
        rows[row.service][row.index] = row

    ordered: dict[str, list[_CycleRow]] = {}
    for service, (expected, period) in _CYCLE_SPECS.items():
        service_rows = rows[service]
        if set(service_rows) != set(range(expected)):
            raise _Failed(f"baseline {service} cycle coverage is incomplete")
        sequence = [service_rows[index] for index in range(expected)]
        first = sequence[0].release_us
        for index, row in enumerate(sequence):
            if row.release_us != first + index * period:
                raise _Failed(f"baseline {service} release schedule is not periodic")
        ordered[service] = sequence
    if len({ordered[service][0].release_us for service in _CYCLE_SPECS}) != 1:
        raise _Failed("baseline services do not share the same first release")

    control = ordered["control"]
    normal = sum(row.state == "NORMAL" for row in control)
    degraded = sum(row.state == "DEGRADED" for row in control)
    skipped = sum(row.state == "SKIP" for row in control)
    completed = normal + degraded
    late = sum(
        row.finish_us > row.release_us + _CONTROL_DEADLINE_US
        for row in control
        if row.state != "SKIP"
    )

    def maximum(service: str) -> int:
        return max(
            (row.finish_us - row.release_us for row in ordered[service] if row.state != "SKIP"),
            default=0,
        )

    return {
        "counts": {service: len(ordered[service]) for service in _CYCLE_SPECS},
        "completed": completed,
        "skipped": skipped,
        "normal": normal,
        "degraded": degraded,
        "late": late,
        "misses": skipped + late,
        "sensor_valid": sum(row.state == "VALID" for row in ordered["sensor"]),
        "fusion_valid": sum(row.state == "VALID" for row in ordered["fusion"]),
        "timing": {
            "control_deadline_us": _CONTROL_DEADLINE_US,
            "control_max_finish_us": maximum("control"),
            "sensor_max_finish_us": maximum("sensor"),
            "fusion_max_finish_us": maximum("fusion"),
        },
    }


def _validate_t02_summary(marker: dict[str, int], cycles: dict[str, Any]) -> None:
    """Cross-check the supervisor marker against independently parsed cycles."""
    if marker["reaped"] != 3:
        raise _Failed("baseline did not reap all three child processes")
    if cycles["completed"] != marker["completed"]:
        raise _Failed("baseline completed count does not match cycle evidence")
    if cycles["skipped"] != marker["skipped"]:
        raise _Failed("baseline skipped count does not match cycle evidence")
    if cycles["normal"] != marker["normal"]:
        raise _Failed("baseline normal count does not match cycle evidence")
    if cycles["degraded"] != marker["degraded"]:
        raise _Failed("baseline degraded count does not match cycle evidence")
    expected = _CYCLE_SPECS["control"][0]
    if cycles["completed"] + cycles["skipped"] != expected:
        raise _Failed("baseline control cycles are neither completed nor skipped")
    if marker["completed"] != marker["normal"] + marker["degraded"]:
        raise _Failed("baseline marker completed count is inconsistent")
    if cycles["misses"] != marker["misses"]:
        raise _Failed("baseline deadline-miss count does not match cycle evidence")
    if marker["rpc_ok"] <= 0 or marker["rpc_ok"] < marker["normal"]:
        raise _Failed("baseline did not record valid real RPC traffic")
    if cycles["completed"] <= 0:
        raise _Failed("baseline produced no control output")
    if cycles["sensor_valid"] <= 0 or cycles["fusion_valid"] <= 0:
        raise _Failed("baseline produced no valid sensor or fusion samples")


def parse_t02_evidence(text: str, run_id: str) -> dict[str, Any]:
    """Parse and cross-check one baseline stdout capture.

    Args:
        text: Raw supervisor stdout containing per-cycle rows and the terminal marker.
        run_id: Canonical lowercase UUID expected on every row and the marker.

    Returns:
        A mapping with the validated terminal ``marker`` and parsed ``cycles``.

    Raises:
        _Failed: If the marker, cycle coverage, timing, or output checks fail.
    """
    marker = _check_baseline_marker(text, run_id)
    cycles = _parse_t02_cycles(text, run_id)
    _validate_t02_summary(marker, cycles)
    return {"marker": marker, "cycles": cycles}


def _run_record(evidence: Evidence, run: Run, run_id: str) -> dict[str, Any]:
    """Return the non-private evidence view of one supervisor invocation."""
    return {
        "run_id": run_id,
        "exit_code": run.code,
        "timed_out": run.timed_out,
        "evidence": run.path,
        "log_sha256": _sha256_file(evidence.root / run.path),
        "stdout_sha256": _text_sha256(run.stdout),
        "stderr_sha256": _text_sha256(run.stderr),
    }


def _run_t02_baseline(
    evidence: Evidence, config: dict[str, str], manifest: dict[str, Any], summary: dict[str, Any]
) -> None:
    """Run and verify the fixed name-check preflight plus baseline window."""
    build_id, files, build_path = _checked_build(evidence, manifest)
    summary.update(build_id=build_id, source_revision=manifest["source_revision"],
                   build_manifest=(build_path / "manifest.json").relative_to(evidence.root).as_posix(),
                   files=files)
    deployed = _read_deployed(evidence)
    _validate_deployed_build(deployed, build_id, files)
    target = _audit(evidence, config)
    release = _validate_deployed_target(deployed, target, build_id, files)
    verify_mode, scp_mode = _verify_remote_hashes(
        evidence,
        target,
        release,
        build_id,
        files,
        label_prefix="integration",
        scp_mode=deployed["scp_mode"],
    )
    receipt_path = _receipt_path(evidence, build_id)
    summary.update(deployment_receipt=receipt_path.relative_to(evidence.root).as_posix(),
                   deployment_receipt_sha256=_sha256_file(receipt_path),
                   remote_verify=verify_mode, scp_mode=scp_mode)
    summary["space"] = require_live_space(
        evidence, target, release, stage="T02", required_kb=T08_RUN_BUDGET_KB
    )

    name_run_id = str(uuid4())
    name_run = _supervisor_run(
        evidence, target, release, "name-check", name_run_id, NAME_CHECK_TIMEOUT_S
    )
    summary["name_check"] = _run_record(evidence, name_run, name_run_id)
    _require_remote_run(name_run, "name-service preflight")
    _check_name_check(name_run.stdout, name_run_id)
    print(_marker_lines(name_run.stdout, "T02 name-check result=")[0])

    baseline_run_id = str(uuid4())
    baseline_run = _supervisor_run(
        evidence, target, release, "baseline", baseline_run_id, BASELINE_TIMEOUT_S
    )
    summary["baseline"] = _run_record(evidence, baseline_run, baseline_run_id)
    _require_remote_run(baseline_run, "baseline run")
    parsed = parse_t02_evidence(baseline_run.stdout, baseline_run_id)
    marker, cycles = parsed["marker"], parsed["cycles"]
    print(_marker_lines(baseline_run.stdout, "T02 baseline result=")[0])

    summary["baseline"].update(marker=marker, cycles=cycles)
    summary.update(result="PASS", exit_code=0, utc=_utc())
    write_json(evidence.log_dir / f"integration-{T02_CASE}.json", summary)
    evidence.record(
        "T02",
        "integration-result",
        ["rl.py", "integration", "--case", T02_CASE],
        0,
        f"result=PASS\nbuild_id={build_id}\nname_run_id={name_run_id}\n"
        f"baseline_run_id={baseline_run_id}\ncompleted={marker['completed']} "
        f"skipped={marker['skipped']} rpc_ok={marker['rpc_ok']} normal={marker['normal']} "
        f"degraded={marker['degraded']} misses={marker['misses']} reaped={marker['reaped']}\n"
        f"control_cycles={cycles['counts']['control']} sensor_cycles={cycles['counts']['sensor']} "
        f"fusion_cycles={cycles['counts']['fusion']}",
    )


def _watchdog_idle_command(release: str) -> str:
    """Return the fixed read-only project process check for watchdog-check."""
    return (
        f"cd {_sh_quote(release)} || exit 69; "
        "processes=$(pidin 2>/dev/null) || exit 69; "
        "if printf '%s\\n' \"$processes\" | "
        "grep -E 'rl-(sensor|fusion|control|supervisor|gateway)' >/dev/null 2>&1; then "
        f"echo {WATCHDOG_BUSY_MARKER}; exit 75; fi; "
        f"echo {WATCHDOG_IDLE_MARKER}"
    )


def _project_idle_once(
    evidence: Evidence, target: _Target, release: str, *, label: str
) -> bool:
    """Return False only for an explicit busy listing; fail closed otherwise."""
    run = _run_remote(
        evidence,
        target,
        _watchdog_idle_command(release),
        stage="T02",
        label=label,
        release=release,
        timeout=30,
    )
    if run.timed_out or run.code is None:
        raise _Blocked("watchdog-check project process check did not complete")
    lines = [line.strip() for line in run.stdout.splitlines() if line.strip()]
    if run.code == 0 and WATCHDOG_IDLE_MARKER in lines:
        return True
    if run.code == 75 and WATCHDOG_BUSY_MARKER in lines:
        return False
    raise _Blocked(f"watchdog-check project process check exited {run.code}")


def _require_no_project_workload(
    evidence: Evidence,
    target: _Target,
    release: str,
    *,
    label: str,
    before: bool,
) -> None:
    """Require an idle guest before the run and no survivors after it."""
    deadline = time.monotonic() + WATCHDOG_IDLE_TIMEOUT_S
    while True:
        if _project_idle_once(evidence, target, release, label=label):
            return
        if before:
            raise _Blocked("a project rl-* workload is already running")
        if time.monotonic() >= deadline:
            raise _Failed("watchdog-check left a project rl-* workload running")
        time.sleep(0.5)


def _run_t02_watchdog(
    evidence: Evidence, config: dict[str, str], manifest: dict[str, Any], summary: dict[str, Any]
) -> None:
    """Run and verify the fixed default-watchdog diagnostic."""
    build_id, files, build_path = _checked_build(evidence, manifest)
    summary.update(build_id=build_id, source_revision=manifest["source_revision"],
                   build_manifest=(build_path / "manifest.json").relative_to(evidence.root).as_posix(),
                   files=files)
    deployed = _read_deployed(evidence)
    _validate_deployed_build(deployed, build_id, files)
    target = _audit(evidence, config)
    release = _validate_deployed_target(deployed, target, build_id, files)
    verify_mode, scp_mode = _verify_remote_hashes(
        evidence,
        target,
        release,
        build_id,
        files,
        label_prefix="integration",
        scp_mode=deployed["scp_mode"],
    )
    receipt_path = _receipt_path(evidence, build_id)
    summary.update(deployment_receipt=receipt_path.relative_to(evidence.root).as_posix(),
                   deployment_receipt_sha256=_sha256_file(receipt_path),
                   remote_verify=verify_mode, scp_mode=scp_mode)
    summary["space"] = require_live_space(
        evidence, target, release, stage="T02", required_kb=T08_RUN_BUDGET_KB
    )
    _require_no_project_workload(
        evidence, target, release, label="watchdog-idle-preflight", before=True
    )

    name_run_id = str(uuid4())
    name_run = _supervisor_run(
        evidence, target, release, "name-check", name_run_id, NAME_CHECK_TIMEOUT_S
    )
    summary["name_check"] = _run_record(evidence, name_run, name_run_id)
    _require_remote_run(name_run, "name-service preflight")
    _check_name_check(name_run.stdout, name_run_id)
    print(_marker_lines(name_run.stdout, "T02 name-check result=")[0])

    watchdog_run_id = str(uuid4())
    watchdog_started_s = time.monotonic()
    watchdog_run = _supervisor_run(
        evidence,
        target,
        release,
        "watchdog-check",
        watchdog_run_id,
        WATCHDOG_TIMEOUT_S,
    )
    watchdog_wall_s = time.monotonic() - watchdog_started_s
    summary["watchdog"] = _run_record(evidence, watchdog_run, watchdog_run_id)
    if watchdog_run.timed_out:
        raise _Failed("watchdog-check exceeded the bounded host timeout")
    if watchdog_run.code is None:
        raise _Blocked("watchdog-check did not report an exit status")
    if watchdog_run.code == 255:
        raise _Blocked("SSH transport failed during watchdog-check")
    if watchdog_run.code == 3:
        raise _Blocked("watchdog-check reported a permission blocker")
    if watchdog_run.code == 0:
        raise _Failed("watchdog-check completed without firing the watchdog")
    if watchdog_run.code != 2:
        raise _Failed(f"watchdog-check exited with unexpected status {watchdog_run.code}")
    if watchdog_wall_s < WATCHDOG_MIN_WALL_S:
        raise _Failed("watchdog-check returned before the 60 s deadline")
    marker = _check_watchdog_evidence(
        watchdog_run.stdout, watchdog_run.stderr, watchdog_run_id
    )
    print(_marker_lines(watchdog_run.stdout, "RL_WATCHDOG_TIMEOUT ")[0])
    _require_no_project_workload(
        evidence, target, release, label="watchdog-idle-after", before=False
    )

    summary["watchdog"]["marker"] = marker
    summary["watchdog"]["wall_s"] = round(watchdog_wall_s, 3)
    summary.update(result="PASS", exit_code=0, utc=_utc())
    write_json(evidence.log_dir / f"integration-{WATCHDOG_CASE}.json", summary)
    evidence.record(
        "T02",
        "integration-result",
        ["rl.py", "integration", "--case", WATCHDOG_CASE],
        0,
        f"result=PASS\nbuild_id={build_id}\nname_run_id={name_run_id}\n"
        f"watchdog_run_id={watchdog_run_id}\nelapsed_ns={marker['elapsed_ns']}\n"
        f"wall_s={watchdog_wall_s:.3f}\nreaped=3\nsurvivors=0",
    )


def _fixture_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build one fixture object, rejecting duplicate keys at any depth."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    """Reject non-finite JSON constants in fixture metadata."""
    raise ValueError(f"non-finite JSON constant: {value}")


def _load_contract_cases(path: Path) -> dict[str, tuple[str, bool]]:
    """Load bounded fixture metadata and return the distinct expected cases."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise _Failed("contract fixture is unavailable") from exc
    if not data or len(data) > _CONTRACT_LIMIT:
        raise _Failed("contract fixture size is invalid")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _Failed("contract fixture is not strict UTF-8") from exc
    if "\r" in text or "\x00" in text:
        raise _Failed("contract fixture contains a raw CR or NUL")
    cases: dict[str, tuple[str, bool]] = {}
    for number, line in enumerate(text.split("\n"), 1):
        if not line:
            continue
        try:
            item = json.loads(line, object_pairs_hook=_fixture_object, parse_constant=_reject_constant)
        except ValueError as exc:
            raise _Failed(f"contract fixture line {number} is not strict JSON") from exc
        if not isinstance(item, dict) or set(item) - _CONTRACT_KEYS or not _CONTRACT_REQUIRED <= set(item):
            raise _Failed(f"contract fixture line {number} has an invalid field set")
        identifier, kind, accept, wire = item["id"], item["kind"], item["accept"], item["wire"]
        if not isinstance(identifier, str) or not _CASE_ID_RE.fullmatch(identifier):
            raise _Failed(f"contract fixture line {number} has an invalid case ID")
        if not isinstance(kind, str) or kind not in _CONTRACT_KINDS:
            raise _Failed(f"contract fixture line {number} has invalid metadata")
        if not isinstance(accept, bool) or not isinstance(wire, str):
            raise _Failed(f"contract fixture line {number} has invalid metadata")
        if "canonical" in item and not isinstance(item["canonical"], str):
            raise _Failed(f"contract fixture line {number} has invalid canonical text")
        if "sha256" in item and (
            not isinstance(item["sha256"], str) or not _SHA256_RE.fullmatch(item["sha256"])
        ):
            raise _Failed(f"contract fixture line {number} has an invalid SHA-256")
        if "pad_to" in item and (
            not isinstance(item["pad_to"], int) or isinstance(item["pad_to"], bool) or item["pad_to"] < 0
        ):
            raise _Failed(f"contract fixture line {number} has invalid padding")
        if identifier in cases:
            raise _Failed(f"contract fixture line {number} repeats a case ID")
        cases[identifier] = (kind, accept)
    if not cases:
        raise _Failed("contract fixture has no cases")
    return cases


def _check_contract_output(text: str, expected: dict[str, tuple[str, bool]]) -> dict[str, int]:
    """Require one matching proof line per fixture case and a terminal PASS marker."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        raise _Failed("contract checker produced no output")
    terminal = _CONTRACT_END_RE.fullmatch(lines[-1])
    if terminal is None:
        raise _Failed("contract terminal marker is missing or malformed")
    if terminal["result"] != "PASS":
        raise _Failed("contract checker did not report PASS")
    seen: set[str] = set()
    for line in lines[:-1]:
        if line.startswith("T03 contract result="):
            raise _Failed("contract terminal marker is duplicated")
        if not line.startswith("T03 contract case "):
            continue
        match = _CONTRACT_CASE_RE.fullmatch(line)
        if match is None:
            raise _Failed("contract case proof line is malformed")
        identifier = match["id"]
        if identifier not in expected:
            raise _Failed("contract checker reported an unknown case")
        if identifier in seen:
            raise _Failed("contract checker repeated a case proof")
        seen.add(identifier)
        kind, accepted = expected[identifier]
        wanted = "ACCEPT" if accepted else "REJECT"
        if (
            match["kind"] != kind
            or match["expected"] != wanted
            or match["observed"] != wanted
            or match["result"] != "PASS"
        ):
            raise _Failed(f"contract case {identifier} does not match the fixture")
    if seen != set(expected):
        raise _Failed("contract checker skipped one or more fixture cases")
    count = int(terminal["cases"])
    if count != len(expected):
        raise _Failed("contract checker case count does not match the fixture")
    accepted = sum(1 for _kind, value in expected.values() if value)
    return {"cases": count, "accepted": accepted, "rejected": count - accepted}


def _run_t03_contract(
    evidence: Evidence, config: dict[str, str], manifest: dict[str, Any], summary: dict[str, Any]
) -> None:
    """Run the fixed contract verifier against the deployed release bytes."""
    build_id, files, build_path = _checked_build(evidence, manifest)
    expected = _load_contract_cases(build_path / CONTRACT_DATA)
    p1_expected = _load_contract_cases(build_path / CONTRACT_DATA_P1)
    if set(expected) & set(p1_expected):
        raise _Failed("contract fixtures repeat a case ID")
    expected.update(p1_expected)
    summary.update(build_id=build_id, source_revision=manifest["source_revision"],
                   build_manifest=(build_path / "manifest.json").relative_to(evidence.root).as_posix(),
                   files=files)
    deployed = _read_deployed(evidence)
    _validate_deployed_build(deployed, build_id, files)
    target = _audit(evidence, config)
    release = _validate_deployed_target(deployed, target, build_id, files)
    verify_mode, scp_mode = _verify_remote_hashes(
        evidence,
        target,
        release,
        build_id,
        files,
        label_prefix="integration",
        scp_mode=deployed["scp_mode"],
    )
    receipt_path = _receipt_path(evidence, build_id)
    summary.update(deployment_receipt=receipt_path.relative_to(evidence.root).as_posix(),
                   deployment_receipt_sha256=_sha256_file(receipt_path),
                   remote_verify=verify_mode, scp_mode=scp_mode)

    run = _run_remote(
        evidence,
        target,
        _probe_command(release, CONTRACT_ELF, ()),
        stage="T03",
        label="contract-check",
        release=release,
        timeout=CONTRACT_TIMEOUT_S,
    )
    summary["contract"] = {
        "exit_code": run.code,
        "timed_out": run.timed_out,
        "evidence": run.path,
        "log_sha256": _sha256_file(evidence.root / run.path),
        "stdout_sha256": _text_sha256(run.stdout),
        "stderr_sha256": _text_sha256(run.stderr),
    }
    if run.timed_out:
        raise _Failed("contract checker exceeded the bounded host timeout")
    if run.code is None:
        raise _Blocked("contract checker did not report an exit status")
    if run.code == 255:
        raise _Blocked("SSH transport failed during the contract checker")
    if run.code != 0:
        raise _Failed(f"contract checker exited with status {run.code}")
    marker = _check_contract_output(run.stdout, expected)
    print(_marker_lines(run.stdout, "T03 contract result=")[0])
    summary["contract"].update(marker=marker)
    summary.update(result="PASS", exit_code=0, utc=_utc())
    write_json(evidence.log_dir / f"integration-{T03_CASE}.json", summary)
    evidence.record(
        "T03",
        "integration-result",
        ["rl.py", "integration", "--case", T03_CASE],
        0,
        f"result=PASS\nbuild_id={build_id}\ncases={marker['cases']} "
        f"accepted={marker['accepted']} rejected={marker['rejected']}\n"
        f"contract_log_sha256={summary['contract']['log_sha256']}",
    )


def _check_t04_marker(text: str, run_id: str, mode: str) -> dict[str, Any]:
    """Require exactly one terminal, complete T04 run marker."""
    lines = _marker_lines(text, "T04 run result=")
    if len(lines) != 1:
        raise _Failed("T04 terminal marker is missing or duplicated")
    terminal = [line.strip() for line in text.splitlines() if line.strip()]
    if not terminal or terminal[-1] != lines[0]:
        raise _Failed("T04 terminal marker is not the final stdout line")
    match = _T04_RESULT_RE.fullmatch(lines[0])
    if match is None or match["run_id"] != run_id or match["mode"] != mode:
        raise _Failed("T04 terminal marker does not match the run")
    if match["result"] != "COMPLETED":
        raise _Failed(f"T04 run result is {match['result']}")
    events = int(match["events"])
    size = int(match["bytes"])
    if events < 1:
        raise _Failed("T04 run produced no events")
    if size < 1 or size > T04_EVENTS_LIMIT:
        raise _Failed("T04 events size is outside the 50 MiB bound")
    return {
        "line": lines[0],
        "events": events,
        "bytes": size,
        "sha256": match["sha256"],
    }


def _t04_command(release: str, preset: str, mode: str, run_id: str) -> str:
    """Return the single authorized T04 supervisor command."""
    return (
        f"cd {_sh_quote(release)} && RL_EXPERIMENT_MODE=1 exec ./rl-supervisor "
        f"--preset {_sh_quote(preset)} --mode {_sh_quote(mode)} "
        f"--run-id {_sh_quote(run_id)}"
    )


def _download_t04_events(
    evidence: Evidence,
    target: _Target,
    release: str,
    run_id: str,
    scp_mode: str,
    *,
    label: str = "t04-download-events",
) -> Path:
    """Fetch exactly one run's events.ndjson into the local evidence tree."""
    directory = evidence.root / T04_RUNS / run_id
    destination = directory / "events.ndjson"
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _Blocked("local run evidence directory is unavailable") from exc
    if destination.exists() or _is_link(destination):
        raise _Failed("event evidence path already exists")
    run, _ = _scp_transfer(
        evidence,
        target,
        f"{target.alias}:{release}/runs/{run_id}/events.ndjson",
        str(destination),
        label=label,
        legacy=scp_mode == "legacy",
        release=release,
    )
    if run.timed_out or run.code is None:
        raise _Blocked("event download timed out")
    if run.code == 255:
        raise _Blocked("SCP transport failed during the event download")
    if run.code != 0:
        raise _Failed("event download failed")
    _assert_regular(destination, "downloaded event log")
    try:
        size = destination.stat().st_size
    except OSError as exc:
        raise _Blocked("downloaded event log is unavailable") from exc
    if size < 1 or size > T04_EVENTS_LIMIT:
        raise _Failed("downloaded event log is outside the 50 MiB bound")
    return destination


def _run_t04(
    evidence: Evidence,
    config: dict[str, str],
    manifest: dict[str, Any],
    summary: dict[str, Any],
    preset: str,
    experiment_source: Path,
    expected_hash: str,
    mode: str,
) -> None:
    """Run one fixed protected or unprotected T04 fault slice."""
    build_id, files, build_path = _checked_build(evidence, manifest)
    summary.update(
        build_id=build_id,
        source_revision=manifest["source_revision"],
        build_manifest=(build_path / "manifest.json").relative_to(evidence.root).as_posix(),
        files=files,
    )
    experiment_path = evidence.root / experiment_source
    try:
        experiment = host_contracts.load_experiment_yaml(experiment_path.read_bytes())
    except (OSError, host_contracts.ContractError):
        raise _Failed(f"frozen {preset} experiment is unavailable")
    if (
        experiment.name != preset
        or host_contracts.config_hash(experiment) != expected_hash
    ):
        raise _Failed(f"{preset} experiment is not the frozen preset")
    comparison = (
        host_contracts.unprotected_comparison(experiment)
        if mode == "unprotected"
        else experiment
    )
    summary["experiment"] = {
        "path": experiment_source.as_posix(),
        "config_hash": host_contracts.config_hash(comparison),
        "mode": mode,
    }

    deployed = _read_deployed(evidence)
    _validate_deployed_build(deployed, build_id, files)
    target = _audit(evidence, config)
    release = _validate_deployed_target(deployed, target, build_id, files)
    verify_mode, scp_mode = _verify_remote_hashes(
        evidence,
        target,
        release,
        build_id,
        files,
        label_prefix="integration",
        scp_mode=deployed["scp_mode"],
    )
    receipt_path = _receipt_path(evidence, build_id)
    summary.update(
        deployment_receipt=receipt_path.relative_to(evidence.root).as_posix(),
        deployment_receipt_sha256=_sha256_file(receipt_path),
        remote_verify=verify_mode,
        scp_mode=scp_mode,
    )
    summary["space"] = require_live_space(
        evidence, target, release, stage="T04", required_kb=T08_RUN_BUDGET_KB
    )

    run_id = str(uuid4())
    run = _run_remote(
        evidence,
        target,
        _t04_command(release, preset, mode, run_id),
        stage="T04",
        label=f"supervisor-{preset}-{mode}",
        release=release,
        timeout=T04_TIMEOUT_S,
    )
    summary["run"] = _run_record(evidence, run, run_id)
    _require_remote_run(run, f"T04 {mode} run")
    marker = _check_t04_marker(run.stdout, run_id, mode)

    destination = _download_t04_events(
        evidence, target, release, run_id, scp_mode
    )
    data = destination.read_bytes()
    digest = _sha256_file(destination)
    count = data.count(b"\n")
    if (
        len(data) != marker["bytes"]
        or count != marker["events"]
        or digest != marker["sha256"]
    ):
        raise _Failed("downloaded events do not match the T04 terminal marker")
    verification = verify_t04_evidence(data, comparison, mode)
    summary["events"] = {
        "path": destination.relative_to(evidence.root).as_posix(),
        "sha256": digest,
        "bytes": len(data),
        "count": count,
    }
    summary["verification"] = verification.to_dict()
    if verification.verdict is not host_contracts.Verdict.PASS:
        codes = ",".join(reason.code for reason in verification.reasons)
        raise _Failed(
            f"T04 {mode} verdict {verification.verdict.value}"
            + (f" ({codes})" if codes else "")
        )

    print(marker["line"])
    summary.update(result="PASS", exit_code=0, utc=_utc())
    write_json(evidence.log_dir / f"integration-{summary['case']}.json", summary)
    evidence.record(
        "T04",
        "integration-result",
        ["rl.py", "integration", "--case", summary["case"]],
        0,
        f"result=PASS\nbuild_id={build_id}\nrun_id={run_id}\nmode={mode}\n"
        f"events={count}\nbytes={len(data)}\nevents_sha256={digest}\n"
        f"verdict={verification.verdict.value}",
    )


class _T06Fallback(RuntimeError):
    """The TCP forward transport is unavailable; the stdio fallback may work."""


class _TailProcess:
    """Long-lived SSH child with a bounded stderr tail and optional stdin.

    The gateway and the SSH local-forward tunnel must outlive one synchronous
    command, so they are started directly instead of through
    :meth:`rl_evidence.Evidence.run`.  Stderr is drained in a daemon thread
    with a hard byte bound to keep memory and log volume bounded.
    """

    def __init__(
        self,
        argv: list[str],
        *,
        label: str,
        stdin_pipe: bool,
        stderr_limit: int = T06_LOG_LIMIT,
    ) -> None:
        """Record the fixed argv and pipe requirements."""
        self._argv = tuple(argv)
        self.label = label
        self._stdin_pipe = stdin_pipe
        self._stderr_limit = stderr_limit
        self._process: subprocess.Popen[bytes] | None = None
        self._last_code: int | None = None
        self._stderr = bytearray()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def __repr__(self) -> str:
        """Show only the label and argv0; never the session token."""
        executable = self._argv[0] if self._argv else ""
        return f"_TailProcess(label={self.label!r}, executable={executable!r})"

    def start(self) -> None:
        """Start the child and its stderr drain thread."""
        try:
            process = subprocess.Popen(
                list(self._argv),
                stdin=subprocess.PIPE if self._stdin_pipe else subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                bufsize=0,
                shell=False,
            )
        except OSError as exc:
            raise _Blocked(f"{self.label} could not start: {type(exc).__name__}") from None
        self._process = process
        stderr = process.stderr
        if stderr is not None:

            def pump() -> None:
                try:
                    while True:
                        chunk = stderr.read(2048)
                        if not chunk:
                            break
                        with self._lock:
                            self._stderr.extend(chunk)
                            excess = len(self._stderr) - self._stderr_limit
                            if excess > 0:
                                del self._stderr[:excess]
                except (OSError, ValueError):
                    pass

            self._thread = threading.Thread(
                target=pump, name=f"{self.label}-stderr", daemon=True
            )
            self._thread.start()

    def write(self, data: bytes) -> None:
        """Write bytes to the child's stdin or fail closed."""
        process = self._process
        if process is None or process.stdin is None:
            raise _Failed(f"{self.label} stdin is unavailable")
        try:
            process.stdin.write(data)
            process.stdin.flush()
        except (OSError, ValueError) as exc:
            raise _Failed(f"{self.label} stdin write failed") from exc

    def poll(self) -> int | None:
        """Return the child exit status when it is still owned and has exited."""
        process = self._process
        return None if process is None else process.poll()

    @property
    def returncode(self) -> int | None:
        """Return the exit status observed by the last :meth:`stop` call."""
        return self._last_code

    def stderr_tail(self) -> str:
        """Return the bounded stderr tail for scrubbed reporting."""
        with self._lock:
            return bytes(self._stderr).decode("utf-8", errors="replace")

    def stop(self) -> int | None:
        """Close stdin, then wait, terminate, and finally kill the child."""
        process, self._process = self._process, None
        if process is None:
            return None
        try:
            if process.stdin is not None:
                process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
        if process.stderr is not None:
            try:
                process.stderr.close()
            except (OSError, ValueError):
                pass
        self._last_code = process.returncode
        return self._last_code


@dataclass
class _T06Session:
    """One authenticated gateway connection plus its transport resources."""

    transport: str
    client: host_gateway.GatewayClient
    local_port: int | None = None
    tunnel: _TailProcess | None = None
    server: _TailProcess | None = None
    unauthorized: dict[str, Any] | None = None

    def close(self) -> None:
        """Close the client and every owned child process, tolerating repeats."""
        self.client.close()
        for process in (self.tunnel, self.server):
            if process is not None:
                process.stop()


_T06_FORWARD_REFUSED_RE = re.compile(
    r"(?i)(administratively prohibited|open failed|forwarding (?:is )?(?:disabled|refused)|"
    r"cannot listen|remote port forwarding failed|permission denied)"
)


def _t06_sanitize(
    text: str, target: _Target, release: str | None, token: str
) -> str:
    """Scrub target identity and the runtime token from captured text."""
    return _scrub(text, target, release, (token,))[:T06_LOG_LIMIT]


def _t06_ssh_options(target: _Target) -> list[str]:
    """Return the pinned options with only this case's forwarding re-enabled.

    OpenSSH uses the first obtained value, so ``ClearAllForwardings`` is
    replaced in place rather than appended.  Every other case keeps the
    pinned ``yes`` value from :func:`_common_ssh_options`.
    """
    options = _common_ssh_options(target)
    adjusted: list[str] = []
    for option in options:
        if option == "ClearAllForwardings=yes":
            adjusted.append("ClearAllForwardings=no")
        else:
            adjusted.append(option)
    adjusted.append("ExitOnForwardFailure=yes")
    return adjusted


def _t06_tunnel_argv(target: _Target, local_port: int) -> list[str]:
    """Build the single allowed local-forward invocation for this case."""
    argv = [target.ssh]
    for option in _t06_ssh_options(target):
        argv.extend(("-o", option))
    for option in (
        f"HostName={target.ip}",
        f"User={target.user}",
        f"Port={target.port}",
    ):
        argv.extend(("-o", option))
    argv.extend(
        (
            "-N",
            "-L",
            f"127.0.0.1:{local_port}:127.0.0.1:{T06_GATEWAY_PORT}",
            target.alias,
        )
    )
    return argv


def _t06_launch_prefix(launch_env: dict[str, str] | None) -> str:
    """Validate and export fixed test-only environment values for one launch."""
    if not launch_env:
        return ""
    exported = []
    for key, value in sorted(launch_env.items()):
        if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", key) is None:
            raise _Blocked("an invalid gateway launch environment name was requested")
        if not isinstance(value, str) or re.fullmatch(r"[0-9]{1,4}", value) is None:
            raise _Blocked("an invalid gateway launch environment value was requested")
        exported.append(f"export {key}={_sh_quote(value)}; ")
    return "".join(exported)


def _t06_gateway_command(
    release: str, *, stdio: bool, launch_env: dict[str, str] | None = None
) -> str:
    """Return the one authorized gateway remote command.

    ``launch_env`` is used only by the bounded FIX-004 telemetry-loss probe;
    every other path passes ``None`` and the command is byte-identical to the
    previously verified gateway launch.
    """
    mode = "--stdio" if stdio else f"--listen 127.0.0.1:{T06_GATEWAY_PORT}"
    return (
        f"cd {_sh_quote(release)} && {_t06_launch_prefix(launch_env)}"
        f"RL_EXPERIMENT_MODE=1 exec ./{T06_GATEWAY} {mode}"
    )


def _t06_free_port() -> int:
    """Reserve a free loopback port for the SSH local forward."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            return int(probe.getsockname()[1])
    except OSError as exc:
        raise _Blocked("no loopback port is available for the SSH forward") from exc


def _t06_connect(client: host_gateway.GatewayClient, timeout_s: float) -> None:
    """Connect and authenticate, retrying only transport-level failures."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            client.connect()
            return
        except (host_gateway.GatewayConnectionLost, host_gateway.GatewayTimeout):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)


def _t06_tcp_unauthorized(
    evidence: Evidence,
    target: _Target,
    release: str,
    token: str,
    local_port: int,
) -> dict[str, Any]:
    """Exercise the wrong-token rejection over a separate TCP connection."""
    wrong = "0" * len(token) if token != "0" * len(token) else "1" * len(token)
    client = host_gateway.GatewayClient(
        host_gateway.TcpTransport(port=local_port), wrong, read_timeout=5.0
    )
    try:
        try:
            _t06_connect(client, T06_CONNECT_TIMEOUT_S)
        except host_gateway.GatewayUnauthorized as exc:
            detail = {"rejected": True, "code": exc.code, "retryable": exc.retryable}
        else:
            raise _Failed("gateway accepted an invalid session token")
        evidence.record(
            "T06",
            "gateway-unauthorized",
            ["HELLO", "wrong-token", "tcp"],
            0,
            "result=REJECTED code=UNAUTHORIZED transport=tcp",
        )
        return detail
    finally:
        client.close()


def _t06_open_stdio(
    evidence: Evidence,
    target: _Target,
    release: str,
    token: str,
    *,
    with_unauthorized: bool,
    prefix: str,
) -> _T06Session:
    """Open the documented ``--stdio`` fallback and authenticate it."""
    argv = _ssh_argv(target, _t06_gateway_command(release, stdio=True))
    last_tail = ""

    def launch(hello_token: str) -> host_gateway.GatewayClient:
        nonlocal last_tail
        transport = host_gateway.StdioTransport(argv, token=token)
        client = host_gateway.GatewayClient(transport, hello_token, read_timeout=10.0)
        try:
            _t06_connect(client, T06_CONNECT_TIMEOUT_S)
        except BaseException:
            last_tail = transport.stderr_tail()
            client.close()
            raise
        return client

    unauthorized: dict[str, Any] | None = None
    if with_unauthorized:
        wrong = "0" * len(token) if token != "0" * len(token) else "1" * len(token)
        try:
            try:
                wrong_client = launch(wrong)
            except host_gateway.GatewayUnauthorized as exc:
                unauthorized = {
                    "rejected": True,
                    "code": exc.code,
                    "retryable": exc.retryable,
                }
                evidence.record(
                    "T06",
                    "gateway-unauthorized",
                    ["HELLO", "wrong-token", "stdio"],
                    0,
                    "result=REJECTED code=UNAUTHORIZED transport=stdio",
                )
            else:
                wrong_client.close()
                raise _Failed("gateway accepted an invalid session token")
        except (host_gateway.GatewayConnectionLost, host_gateway.GatewayTimeout) as exc:
            raise _Blocked(
                f"stdio gateway did not answer the authentication probe: {type(exc).__name__}"
            ) from None

    last_tail = ""
    for _attempt in range(2):
        try:
            client = launch(token)
        except (host_gateway.GatewayConnectionLost, host_gateway.GatewayTimeout):
            continue
        return _T06Session(
            transport="stdio",
            client=client,
            unauthorized=unauthorized,
        )
    evidence.record(
        "T06",
        f"{prefix}-stdio-failed",
        ["ssh", T06_GATEWAY, "--stdio"],
        None,
        _t06_sanitize(f"stderr:\n{last_tail}", target, release, token),
    )
    raise _Blocked("stdio gateway transport is unavailable")


def _t06_open_tcp(
    evidence: Evidence,
    target: _Target,
    release: str,
    token: str,
    *,
    stage: str = "T06",
    prefix: str = "t06",
    with_unauthorized: bool = True,
    launch_env: dict[str, str] | None = None,
) -> _T06Session:
    """Start the SSH forward and gateway, then authenticate over loopback."""
    local_port = _t06_free_port()
    tunnel = _TailProcess(
        _t06_tunnel_argv(target, local_port),
        label="gateway-tunnel",
        stdin_pipe=False,
    )
    tunnel.start()
    deadlines = time.monotonic() + T06_START_TIMEOUT_S
    ready = False
    while time.monotonic() < deadlines:
        if tunnel.poll() is not None:
            break
        try:
            with socket.create_connection(("127.0.0.1", local_port), timeout=1.0):
                ready = True
                break
        except OSError:
            time.sleep(0.1)
    if not ready:
        tail = tunnel.stderr_tail()
        if _T06_FORWARD_REFUSED_RE.search(tail):
            reason = "sshd-refused-forwarding"
        elif tunnel.poll() is not None:
            reason = "tunnel-exited"
        else:
            reason = "tunnel-timeout"
        evidence.record(
            stage,
            "gateway-tunnel-failed",
            ["ssh", "-N", "-L", f"127.0.0.1:<port>:127.0.0.1:{T06_GATEWAY_PORT}"],
            tunnel.poll(),
            _t06_sanitize(f"reason={reason}\nstderr:\n{tail}", target, release, token),
        )
        tunnel.stop()
        raise _T06Fallback(reason)

    occupier = ""
    try:
        with socket.create_connection(("127.0.0.1", local_port), timeout=2.0) as probe:
            probe.settimeout(1.0)
            try:
                data = probe.recv(1)
                occupier = "open" if data else ""
            except socket.timeout:
                occupier = "listening"
    except OSError:
        occupier = ""
    if occupier:
        messages = {
            "listening": "guest port 127.0.0.1:8765 is already listened on",
            "open": "guest port 127.0.0.1:8765 answered unexpectedly",
        }
        evidence.record(
            stage,
            "gateway-port-occupied",
            ["ssh", "-L", f"127.0.0.1:<port>:127.0.0.1:{T06_GATEWAY_PORT}"],
            None,
            _t06_sanitize(
                f"reason=port-in-use\n{messages[occupier]}", target, release, token
            ),
        )
        tunnel.stop()
        raise _T06Fallback("port-in-use")

    server = _TailProcess(
        _ssh_argv(
            target,
            _t06_gateway_command(release, stdio=False, launch_env=launch_env),
        ),
        label="gateway-server",
        stdin_pipe=True,
    )
    try:
        server.start()
    except _Blocked:
        tunnel.stop()
        raise _T06Fallback("gateway-start-failed") from None
    try:
        server.write((token + "\n").encode("ascii"))
    except _Failed:
        tail = server.stderr_tail()
        server.stop()
        tunnel.stop()
        evidence.record(
            stage,
            "gateway-start-failed",
            ["ssh", T06_GATEWAY, "--listen", f"127.0.0.1:{T06_GATEWAY_PORT}"],
            None,
            _t06_sanitize(tail, target, release, token),
        )
        raise _T06Fallback("gateway-stdin-failed") from None

    startup_deadline = time.monotonic() + 1.0
    while server.poll() is None and time.monotonic() < startup_deadline:
        time.sleep(0.05)
    if server.poll() is not None:
        code = server.poll()
        tail = server.stderr_tail()
        server.stop()
        tunnel.stop()
        evidence.record(
            stage,
            "gateway-start-failed",
            ["ssh", T06_GATEWAY, "--listen", f"127.0.0.1:{T06_GATEWAY_PORT}"],
            code,
            _t06_sanitize(f"stderr:\n{tail}", target, release, token),
        )
        raise _T06Fallback("gateway-exited") from None

    try:
        unauthorized = (
            _t06_tcp_unauthorized(evidence, target, release, token, local_port)
            if with_unauthorized
            else None
        )
        client = host_gateway.GatewayClient(
            host_gateway.TcpTransport(port=local_port), token, read_timeout=10.0
        )
        try:
            _t06_connect(client, T06_CONNECT_TIMEOUT_S)
        except host_gateway.GatewayUnauthorized:
            client.close()
            if server.poll() is not None:
                code = server.poll()
                tail = server.stderr_tail()
                server.stop()
                tunnel.stop()
                evidence.record(
                    "T06",
                    "gateway-start-failed",
                    ["ssh", T06_GATEWAY, "--listen", f"127.0.0.1:{T06_GATEWAY_PORT}"],
                    code,
                    _t06_sanitize(f"stderr:\n{tail}", target, release, token),
                )
                raise _T06Fallback("gateway-exited") from None
            raise _Failed("gateway rejected the host token") from None
        except (host_gateway.GatewayConnectionLost, host_gateway.GatewayTimeout):
            client.close()
            raise
    except _Failed:
        server.stop()
        tunnel.stop()
        raise
    except (host_gateway.GatewayConnectionLost, host_gateway.GatewayTimeout):
        tail = server.stderr_tail()
        tunnel_tail = tunnel.stderr_tail()
        code = server.poll()
        server.stop()
        tunnel.stop()
        refused = bool(_T06_FORWARD_REFUSED_RE.search(tunnel_tail))
        evidence.record(
            stage,
            "gateway-unready",
            ["ssh", T06_GATEWAY, "--listen", f"127.0.0.1:{T06_GATEWAY_PORT}"],
            code,
            _t06_sanitize(
                f"stderr:\n{tail}\ntunnel_stderr:\n{tunnel_tail}", target, release, token
            ),
        )
        raise _T06Fallback(
            "sshd-refused-forwarding" if refused else "gateway-unready"
        ) from None
    except host_gateway.GatewayError:
        server.stop()
        tunnel.stop()
        raise

    return _T06Session(
        transport="tcp-forward",
        client=client,
        local_port=local_port,
        tunnel=tunnel,
        server=server,
        unauthorized=unauthorized,
    )


def _t06_capture_supervisor_log(
    evidence: Evidence,
    target: _Target,
    release: str,
    run_id: str,
    scp_mode: str,
    token: str,
) -> str | None:
    """Download and scrub the fixed supervisor log of one known run on failure."""
    directory = evidence.root / T04_RUNS / run_id
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    destination = directory / "supervisor.log"
    if destination.exists() or _is_link(destination):
        return None
    try:
        run, _ = _scp_transfer(
            evidence,
            target,
            f"{target.alias}:{release}/runs/{run_id}.supervisor.log",
            str(destination),
            label="t06-supervisor-log",
            legacy=scp_mode == "legacy",
            release=release,
        )
    except (OSError, RuntimeError):
        return None
    if run.timed_out or run.code != 0 or not destination.is_file():
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    try:
        if destination.stat().st_size > 65_536:
            destination.unlink(missing_ok=True)
            return None
        text = destination.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    finally:
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass
    return evidence.record(
        "T06",
        "supervisor-log-diagnostic",
        ["scp", f"runs/<run_id>.supervisor.log"],
        run.code,
        _t06_sanitize(text, target, release, token),
    )


def _t06_force_reconnect(
    evidence: Evidence,
    target: _Target,
    release: str,
    token: str,
    session: _T06Session,
    stream: host_gateway.GatewayEventStream,
    hello: host_contracts.HelloAck,
) -> dict[str, Any]:
    """Close the live client connection mid-run and resume from the cursor."""
    cursor = stream.cursor
    evidence.record(
        "T06",
        "gateway-forced-disconnect",
        ["close", "gateway-client"],
        None,
        _t06_sanitize(
            f"cursor={cursor}\nsession={hello.session_id}", target, release, token
        ),
    )
    session.client.close()
    if session.transport == "tcp-forward":
        client = host_gateway.GatewayClient(
            host_gateway.TcpTransport(port=session.local_port), token, read_timeout=10.0
        )
        _t06_connect(client, T06_CONNECT_TIMEOUT_S)
        if client.hello is None or client.hello.boot_id != hello.boot_id:
            client.close()
            raise _Failed("gateway process changed across the TCP reconnect")
        session.client = client
    else:
        session.close()
        replacement = _t06_open_stdio(
            evidence,
            target,
            release,
            token,
            with_unauthorized=False,
            prefix="t06-reconnect",
        )
        session.client = replacement.client
        session.server = replacement.server
        session.tunnel = replacement.tunnel
    stream.rebind(session.client)
    after = session.client.hello
    detail = {
        "cursor": cursor,
        "boot_id": hello.boot_id,
        "session_before": hello.session_id,
        "session_after": after.session_id if after is not None else None,
        "process_changed": after is None or after.boot_id != hello.boot_id,
        "transport": session.transport,
    }
    evidence.record(
        "T06",
        "gateway-reconnect",
        ["HELLO", "GET_EVENTS", "resume-from-cursor"],
        0,
        _t06_sanitize(
            f"cursor={cursor}\nsession_after={detail['session_after']}", target, release, token
        ),
    )
    return detail


def prepare_live_target(
    evidence: Evidence,
    config: dict[str, str],
    manifest: dict[str, Any],
) -> LiveTargetSpec:
    """Verify the deployed build and return the fixed live connection spec."""
    build_id, files, build_path = _checked_build(evidence, manifest)
    deployed = _read_deployed(evidence)
    _validate_deployed_build(deployed, build_id, files)
    target = _audit(evidence, config)
    release = _validate_deployed_target(deployed, target, build_id, files)
    verify_mode, scp_mode = _verify_remote_hashes(
        evidence,
        target,
        release,
        build_id,
        files,
        label_prefix="t08-prepare",
        scp_mode=deployed["scp_mode"],
    )
    receipt = _receipt_path(evidence, build_id)
    spec = LiveTargetSpec(
        build_id=build_id,
        source_revision=manifest["source_revision"],
        files=files,
        release=release,
        target=target,
        scp_mode=scp_mode,
        receipt=str(receipt.relative_to(evidence.root)),
        receipt_sha256=_sha256_file(receipt),
        remote_verify=verify_mode,
    )
    evidence.record(
        "T08",
        "live-target-prepared",
        ["rl.py", "prepare-live-target"],
        0,
        f"build_id={build_id}\nrelease={release}\n"
        f"remote_verify={verify_mode}\nscp_mode={scp_mode}",
    )
    return spec


def _space_failure_reason(run: Run, target: _Target, release: str) -> str:
    """Return a bounded, scrubbed LOW_DISK reason for a failed df probe."""
    if run.timed_out:
        return "LOW_DISK: deployment data path df probe timed out"
    detail = _scrub(run.stderr.strip() or run.stdout.strip(), target, release)
    detail = " ".join(detail.split())[:160]
    suffix = f": {detail}" if detail else ""
    return (
        "LOW_DISK: deployment data path df probe failed with exit "
        f"{run.code}{suffix}"
    )


def _probe_selection(stdout: str, target: _Target) -> tuple[str, str]:
    """Return the displayed probe path and layout label from the fixed marker."""
    raw = ""
    for line in stdout.splitlines():
        if line.startswith(SPACE_PROBE_PREFIX):
            raw = line[len(SPACE_PROBE_PREFIX) :].strip()
            break
    if not raw:
        raise LiveTargetError(
            "SPACE_CHECK_FAILED",
            "LOW_DISK: df probe did not report the deployment data path",
        )
    if raw == f"{target.workdir}/bin":
        return "<target-workdir>/bin", "bin"
    if raw == target.workdir:
        return "<target-workdir>", "workdir"
    raise LiveTargetError(
        "SPACE_CHECK_FAILED",
        "LOW_DISK: df probe reported an unexpected deployment data path",
    )


def _parse_df_data(
    stdout: str,
    *,
    required_kb: int = T08_RUN_BUDGET_KB,
    probe_path: str = "deployment data path",
    probe_label: str | None = None,
    expected_device: str | None = None,
) -> LiveSpace:
    """Parse one QNX ``df -k`` probe output without inventing a value."""
    for line in reversed(stdout.splitlines()):
        tokens = line.split()
        percent_index = next(
            (index for index, item in enumerate(tokens) if re.fullmatch(r"\d+%", item)),
            None,
        )
        if percent_index is None or percent_index < 3:
            continue
        try:
            total = int(tokens[percent_index - 3])
            used = int(tokens[percent_index - 2])
            available = int(tokens[percent_index - 1])
            percent = int(tokens[percent_index].rstrip("%"))
        except ValueError:
            continue
        if total <= 0 or used + available != total:
            continue
        if expected_device and (
            percent_index != 4 or tokens[0] != expected_device
            or len(tokens) <= percent_index + 1 or not tokens[percent_index + 1].startswith("/")
        ):
            raise LiveTargetError(
                "STORAGE_DEVICE_MISMATCH",
                "deployment data path is not on the pinned mounted partition",
                retryable=False,
            )
        need = max(required_kb - available, 0)
        reason = None
        if available < required_kb:
            reason = (
                f"LOW_DISK: {probe_path} has {available} KiB free but "
                f"{required_kb} KiB is required; free at least {need} KiB by "
                "deleting project-owned old releases or run directories only "
                "with explicit user approval"
            )
        return LiveSpace(
            ok=available >= required_kb,
            total_kb=total,
            used_kb=used,
            available_kb=available,
            percent=percent,
            reason=reason,
            path=probe_path,
            probe=probe_label,
            required_kb=required_kb,
        )
    return LiveSpace(
        False,
        None,
        None,
        None,
        None,
        f"LOW_DISK: {probe_path} df output has no usable row",
        path=probe_path,
        probe=probe_label,
        required_kb=required_kb,
    )


def _read_data_space(
    evidence: Evidence,
    target: _Target,
    release: str,
    *,
    stage: str,
    required_kb: int = T08_RUN_BUDGET_KB,
) -> LiveSpace:
    """Probe the deployment data path and record the actual disk snapshot.

    ``bin`` is used when it exists and the audited work directory otherwise.
    A failed command, a missing path marker, or an unexpected path is a
    closed failure; malformed ``df`` rows become a non-OK snapshot.
    """
    run = _run_remote(
        evidence,
        target,
        _space_probe_script(target),
        stage=stage,
        label="df-data",
        release=release,
        timeout=30,
    )
    if run.timed_out or run.code != 0:
        reason = _space_failure_reason(run, target, release)
        evidence.record(
            stage,
            "disk-preflight",
            ["df", "-k", "<target-workdir>"],
            run.code,
            f"ok=false\nprobe=unavailable\npath=<target-workdir>\n"
            f"required_kb={required_kb}\nreason={reason}",
            timed_out=run.timed_out,
        )
        raise LiveTargetError("SPACE_CHECK_FAILED", reason)
    path = probe = "unexpected"
    try:
        path, probe = _probe_selection(run.stdout, target)
        space = _parse_df_data(
            run.stdout,
            required_kb=required_kb,
            probe_path=path,
            probe_label=probe,
            expected_device=target.data_device,
        )
    except LiveTargetError as exc:
        evidence.record(
            stage,
            "disk-preflight",
            ["df", "-k", "<target-workdir>"],
            3,
            f"ok=false\nprobe={probe}\npath={path}\nerror_code={exc.code}\n"
            f"required_kb={required_kb}\nreason={exc}",
        )
        raise
    evidence.record(
        stage,
        "disk-preflight",
        ["df", "-k", path],
        0 if space.ok else 3,
        f"ok={str(space.ok).lower()}\nprobe={probe}\npath={path}\n"
        f"required_kb={required_kb}\navailable_kb={space.available_kb}\n"
        f"used_kb={space.used_kb}\ntotal_kb={space.total_kb}\n"
        f"percent={space.percent}\nreason={space.reason or 'none'}",
    )
    return space


def check_live_space(
    evidence: Evidence,
    spec: LiveTargetSpec,
    *,
    stage: str = "T08",
) -> dict[str, Any]:
    """Require the per-run reserve before a live run starts."""
    space = _read_data_space(
        evidence, spec.target, spec.release, stage=stage
    )
    if not space.ok:
        raise LiveTargetError(
            "LOW_DISK",
            space.reason or "deployment data path free space is below the run budget",
            retryable=False,
        )
    return space.to_dict()


def require_live_space(
    evidence: Evidence,
    target: _Target,
    release: str,
    *,
    stage: str,
    required_kb: int = T08_RUN_BUDGET_KB,
) -> dict[str, Any]:
    """Return BLOCKED instead of a fake run failure when the budget is short."""
    try:
        space = _read_data_space(
            evidence, target, release, stage=stage, required_kb=required_kb
        )
    except LiveTargetError as exc:
        raise _Blocked(str(exc)) from None
    if not space.ok:
        raise _Blocked(
            space.reason or "deployment data path free space is below the run budget"
        )
    return space.to_dict()


def _require_deploy_space(
    evidence: Evidence,
    target: _Target,
    base: Path,
    release: str,
    *,
    stage: str = STAGE,
) -> dict[str, Any]:
    """Admit a deployment only when the verified payload plus reserve fits."""
    bundle_kb = _verified_bundle_kb(base)
    required_kb = bundle_kb + DEPLOY_SAFETY_RESERVE_KB
    evidence.record(
        stage,
        "deploy-space-budget",
        ["verify", "verified bundle size"],
        0,
        f"bundle_kb={bundle_kb}\nreserve_kb={DEPLOY_SAFETY_RESERVE_KB}\n"
        f"required_kb={required_kb}",
    )
    try:
        space = _read_data_space(
            evidence, target, release, stage=stage, required_kb=required_kb
        )
    except LiveTargetError as exc:
        raise _Blocked(str(exc)) from None
    if not space.ok:
        raise _Blocked(
            space.reason
            or "deployment data path free space is below the verified bundle budget"
        )
    return space.to_dict()


def sanitize_live_text(text: str, token: str) -> str:
    """Remove the runtime token and control bytes from captured text."""
    cleaned = text.replace(token, "<redacted-token>") if token else text
    cleaned = _CONTROL_RE.sub(" ", cleaned)
    return cleaned[:T06_LOG_LIMIT]


def open_live_gateway(
    evidence: Evidence,
    spec: LiveTargetSpec,
    token: str,
    *,
    stage: str = "T08",
    launch_env: dict[str, str] | None = None,
) -> _T06Session:
    """Open one TCP-forward gateway session for host orchestration.

    Sequential runs can overlap the previous gateway's listener for a few
    seconds while its supervisor reaches the local deadline.  Retry only that
    bounded transport window; a real failure still ends as unavailable.
    """
    last: _T06Fallback | None = None
    for attempt in range(8):
        try:
            return _t06_open_tcp(
                evidence,
                spec.target,
                spec.release,
                token,
                stage=stage,
                prefix=stage.lower(),
                with_unauthorized=False,
                launch_env=launch_env,
            )
        except _T06Fallback as exc:
            last = exc
            if attempt == 7:
                break
            time.sleep(2.0)
        except _Blocked as exc:
            raise LiveTargetError("TRANSPORT_BLOCKED", str(exc)) from None
        except host_gateway.GatewayError as exc:
            raise LiveTargetError(
                "GATEWAY_UNAVAILABLE", f"gateway failure: {type(exc).__name__}"
            ) from None
    raise LiveTargetError(
        "TRANSPORT_UNAVAILABLE",
        f"gateway transport unavailable: {last}",
    )


def drop_live_tunnel(session: _T06Session) -> None:
    """Close only the local SSH forward, leaving the guest gateway running."""
    if session.tunnel is not None:
        session.tunnel.stop()
    session.client.close()


def kill_live_gateway(session: _T06Session) -> None:
    """Stop the gateway through its launcher channel; the guest run continues.

    The local forward is closed as well: leaving it listening makes a later
    reconnect hang on a forwarded port whose guest listener is gone.
    """
    session.client.close()
    if session.tunnel is not None:
        session.tunnel.stop()
    if session.server is not None:
        session.server.stop()


def reconnect_live_gateway(
    evidence: Evidence,
    spec: LiveTargetSpec,
    session: _T06Session,
    token: str,
    *,
    stage: str = "T08",
) -> dict[str, Any]:
    """Restart the local forward and resume the same gateway process."""
    old_hello = session.client.hello
    old_port = session.local_port
    session.client.close()
    if session.tunnel is not None:
        session.tunnel.stop()
    local_port = _t06_free_port()
    tunnel = _TailProcess(
        _t06_tunnel_argv(spec.target, local_port),
        label="gateway-tunnel-reconnect",
        stdin_pipe=False,
    )
    tunnel.start()
    deadline = time.monotonic() + 5.0
    ready = False
    while time.monotonic() < deadline:
        if tunnel.poll() is not None:
            break
        try:
            with socket.create_connection(("127.0.0.1", local_port), timeout=1.0):
                ready = True
                break
        except OSError:
            time.sleep(0.1)
    if not ready:
        tail = sanitize_live_text(tunnel.stderr_tail(), token)
        tunnel.stop()
        evidence.record(
            stage,
            "gateway-reconnect-failed",
            ["ssh", "-N", "-L", f"127.0.0.1:<port>:127.0.0.1:{T06_GATEWAY_PORT}"],
            tunnel.poll(),
            f"reason=tunnel-unready\nstderr:\n{tail}",
        )
        raise LiveTargetError(
            "RECONNECT_FAILED", "the local gateway forward could not be restored"
        )
    client = host_gateway.GatewayClient(
        host_gateway.TcpTransport(port=local_port), token, read_timeout=10.0
    )
    try:
        _t06_connect(client, 5.0)
    except host_gateway.GatewayError as exc:
        client.close()
        tunnel.stop()
        evidence.record(
            stage,
            "gateway-reconnect-failed",
            ["HELLO", "GET_EVENTS", "resume-from-cursor"],
            None,
            f"reason={type(exc).__name__}\nlocal_port={local_port}",
        )
        raise LiveTargetError(
            "RECONNECT_FAILED", f"gateway did not answer after reconnect: {type(exc).__name__}"
        ) from None
    new_hello = client.hello
    if (
        old_hello is not None
        and new_hello is not None
        and old_hello.boot_id != new_hello.boot_id
    ):
        client.close()
        tunnel.stop()
        raise LiveTargetError(
            "SESSION_CHANGED", "gateway process changed across reconnect", retryable=False
        )
    session.client = client
    session.local_port = local_port
    session.tunnel = tunnel
    detail = {
        "old_local_port": old_port,
        "local_port": local_port,
        "boot_id": new_hello.boot_id if new_hello is not None else None,
        "session_id": new_hello.session_id if new_hello is not None else None,
    }
    evidence.record(
        stage,
        "gateway-reconnected",
        ["HELLO", "GET_EVENTS", "resume-from-cursor"],
        0,
        f"old_local_port={old_port}\nlocal_port={local_port}\n"
        f"boot_id={detail['boot_id']}\nsession_id={detail['session_id']}",
    )
    return detail


def download_live_events(
    evidence: Evidence,
    spec: LiveTargetSpec,
    run_id: str,
    destination: Path,
    *,
    stage: str = "T08",
) -> Path:
    """Download one run's guest NDJSON without deleting anything remotely."""
    destination = Path(destination)
    if destination.exists() or _is_link(destination):
        raise LiveTargetError(
            "RAW_EVIDENCE_EXISTS", "raw evidence path already exists", retryable=False
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    run, _ = _scp_transfer(
        evidence,
        spec.target,
        f"{spec.target.alias}:{spec.release}/runs/{run_id}/events.ndjson",
        str(destination),
        label=f"{stage.lower()}-download-events",
        legacy=spec.scp_mode == "legacy",
        release=spec.release,
    )
    if run.timed_out or run.code is None:
        raise LiveTargetError("RAW_EVIDENCE_TIMEOUT", "event download timed out")
    if run.code == 255:
        raise LiveTargetError(
            "RAW_EVIDENCE_TRANSPORT", "SCP transport failed during event download"
        )
    if run.code != 0:
        raise LiveTargetError("RAW_EVIDENCE_UNAVAILABLE", "event download failed")
    _assert_regular(destination, "downloaded event log")
    size = destination.stat().st_size
    if size < 1 or size > T04_EVENTS_LIMIT:
        raise LiveTargetError(
            "RAW_EVIDENCE_INVALID", "downloaded event log is outside the 50 MiB bound",
            retryable=False,
        )
    return destination



def _t08_result(run: Run) -> dict[str, Any]:
    """Parse the final machine-readable CLI result line."""
    lines = [line for line in run.stdout.splitlines() if line.startswith("RL_RESULT ")]
    if len(lines) != 1:
        raise _Failed("CLI did not print exactly one RL_RESULT line")
    try:
        value = json.loads(lines[0][len("RL_RESULT ") :])
    except ValueError:
        raise _Failed("CLI RL_RESULT line is not valid JSON") from None
    if not isinstance(value, dict):
        raise _Failed("CLI RL_RESULT line is not an object")
    return value


def _t08_cli(
    evidence: Evidence,
    arguments: list[str],
    *,
    label: str,
    timeout: int,
) -> tuple[Run, dict[str, Any]]:
    """Run one host CLI action as a real subprocess and parse its result."""
    run = evidence.run(
        "T08",
        label,
        [sys.executable, "-m", "resiliencelab.cli", *arguments],
        cwd=_ROOT,
        timeout=timeout,
        command=["python", "-m", "resiliencelab.cli", *arguments],
    )
    if run.timed_out or run.code is None:
        raise _Failed(f"{label} timed out")
    return run, _t08_result(run)


def _t08_verify_report(
    evidence: Evidence,
    run_id: str,
    experiment: Any,
    mode: str,
) -> dict[str, Any]:
    """Require report metrics and verdict to equal ``evidence.verify_run``."""
    directory = evidence.root / T04_RUNS / run_id
    report_path = directory / "report.json"
    events_path = directory / "events.ndjson"
    html_path = directory / "report.html"
    for path in (report_path, events_path, html_path):
        if not path.is_file():
            raise _Failed(f"missing T08 artifact {path.name}")
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise _Failed("T08 report JSON is unavailable") from None
    raw = events_path.read_bytes()
    verification = verify_t04_evidence(raw, experiment, mode)
    if verification.verdict is not host_contracts.Verdict.PASS:
        codes = ",".join(reason.code for reason in verification.reasons)
        raise _Failed(f"T08 verifier {verification.verdict.value} ({codes})")
    if report.get("verdict") != verification.verdict.value:
        raise _Failed("T08 report verdict does not match the verifier")
    aliases = {
        "derived.control_deadline_miss_rate": "control.deadline_miss_rate",
        "derived.control_valid_output_rate": "control.valid_output_rate",
        "derived.recovery_duration_ms": "recovery.duration_ms",
        "derived.telemetry_required_dropped": "telemetry.required_dropped",
    }
    for metric, value in verification.metrics.items():
        metrics = report.get("metrics", {})
        reported = metrics.get(metric)
        if reported is None and metric in aliases:
            reported = metrics.get(aliases[metric])
        try:
            left = None if reported is None else Decimal(str(reported))
            right = None if value is None else Decimal(str(value))
        except Exception:  # noqa: BLE001
            raise _Failed(f"T08 metric {metric} is not decimal") from None
        if left != right:
            raise _Failed(f"T08 metric {metric} does not match the verifier")
    return {
        "run_id": run_id,
        "verdict": report["verdict"],
        "report_sha256": _sha256_file(report_path),
        "html_sha256": _sha256_file(html_path),
        "events_sha256": verification.events_sha256,
        "events": verification.event_count,
        "metrics": verification.metrics,
    }


def _t08_wait_api(port: int, timeout_s: float = 20.0) -> None:
    """Wait until the in-process API answers health on loopback."""
    import httpx

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with httpx.Client(timeout=1.0) as client:
                response = client.get(f"http://127.0.0.1:{port}/api/v1/health")
                if response.status_code == 200:
                    return
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.2)
    raise _Blocked("the in-process API did not become ready")


def _t08_invalid_replay(evidence: Evidence, run_id: str, experiment: Any) -> dict[str, Any]:
    """HOST_ONLY: unknown schema and missing telemetry must be INVALID."""
    directory = evidence.root / T04_RUNS / run_id
    raw = (directory / "events.ndjson").read_bytes()
    documents = [json.loads(line) for line in raw.splitlines() if line]
    results: dict[str, Any] = {}

    unknown = [dict(item) for item in documents]
    unknown[0]["schema_version"] = 2
    unknown_raw = b"\n".join(
        json.dumps(item, sort_keys=True, separators=(",", ":")).encode("utf-8")
        for item in unknown
    ) + b"\n"
    results["unknown_schema"] = verify_t04_evidence(
        unknown_raw, experiment, "protected"
    ).verdict.value

    missing = [
        item
        for item in documents
        if not (
            item.get("kind") == "SOURCE_SUMMARY"
            and item.get("source_id") == "control"
        )
    ]
    missing_raw = b"\n".join(
        json.dumps(item, sort_keys=True, separators=(",", ":")).encode("utf-8")
        for item in missing
    ) + b"\n"
    results["missing_telemetry"] = verify_t04_evidence(
        missing_raw, experiment, "protected"
    ).verdict.value
    if results["unknown_schema"] != "INVALID" or results["missing_telemetry"] != "INVALID":
        raise _Failed("replayed unknown/missing evidence was not INVALID")
    return results


def _run_t08_e2e(
    evidence: Evidence,
    config: dict[str, str],
    manifest: dict[str, Any],
    summary: dict[str, Any],
) -> None:
    """Run the live T08 YAML -> CLI -> Gateway -> QNX -> report acceptance."""
    import contextlib
    import threading

    import httpx
    import uvicorn

    from resiliencelab import api as host_api
    from resiliencelab import orchestrator as host_orchestrator
    from resiliencelab.live import LiveBackend, UnavailableBackend

    build_id, files, build_path = _checked_build(evidence, manifest)
    summary.update(
        build_id=build_id,
        source_revision=manifest["source_revision"],
        build_manifest=(build_path / "manifest.json").relative_to(evidence.root).as_posix(),
        files=files,
    )
    experiment_path = evidence.root / T04_EXPERIMENT
    try:
        experiment = host_contracts.load_experiment_yaml(experiment_path.read_bytes())
    except (OSError, host_contracts.ContractError):
        raise _Failed("frozen fusion-crash experiment is unavailable")
    if (
        experiment.name != "fusion-crash"
        or host_contracts.config_hash(experiment) != T04_PROTECTED_HASH
    ):
        raise _Failed("fusion-crash experiment is not the frozen preset")

    spec = prepare_live_target(evidence, config, manifest)
    try:
        space = _read_data_space(
            evidence,
            spec.target,
            spec.release,
            stage="T08",
            required_kb=T08_E2E_REQUIRED_KB,
        )
    except LiveTargetError as exc:
        raise _Blocked(str(exc)) from None
    summary["space"] = space.to_dict()
    if not space.ok:
        raise _Blocked(
            space.reason
            or "deployment data path free space is below the t08-e2e run budget"
        )

    cases: list[dict[str, Any]] = []
    summary["cases"] = cases
    backend = LiveBackend(spec, evidence, sys.modules[__name__])
    manager = host_orchestrator.RunManager(evidence.root, backend)
    port = int(config.get("HOST_API_PORT", str(T08_E2E_API_PORT_FALLBACK)))
    app = host_api.create_app(manager=manager)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
        )
    )
    server_thread = threading.Thread(
        target=server.run, name="t08-api", daemon=True
    )
    cli_run_id: str | None = None
    api_run_id: str | None = None
    unprotected_run_id: str | None = None
    try:
        # (a) real CLI -> live QNX -> report
        run, result = _t08_cli(
            evidence,
            [
                "run",
                "--config",
                "experiments/fusion-crash.yaml",
                "--mode",
                "protected",
            ],
            label="t08-cli-run",
            timeout=180,
        )
        if run.code != 0 or result.get("verdict") != "PASS":
            raise _Failed(
                f"T08 CLI live run exited {run.code} with verdict "
                f"{result.get('verdict')}"
            )
        cli_run_id = result.get("run_id")
        if not isinstance(cli_run_id, str):
            raise _Failed("T08 CLI live run returned no run_id")
        verified = _t08_verify_report(
            evidence, cli_run_id, experiment, "protected"
        )
        cases.append(
            {
                "case": "cli-live-crash",
                "mode": "live",
                "result": "PASS",
                "detail": verified,
            }
        )
        summary["cli_run"] = verified

        # (b) in-process API server -> POST /runs -> SSE -> report
        server_thread.start()
        _t08_wait_api(port)
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60.0) as client:
            health = client.get("/api/v1/health").json()
            if health.get("data_mode") != "live":
                raise _Failed("API health did not report data_mode=live")
            created = client.post(
                "/api/v1/runs",
                json={"scenario_id": "fusion-delay", "mode": "protected"},
            )
            if created.status_code != 202:
                raise _Failed(f"POST /runs returned {created.status_code}")
            api_run_id = created.json()["run_id"]
            duplicate = client.post(
                "/api/v1/runs",
                json={"scenario_id": "fusion-delay", "mode": "protected"},
            )
            if duplicate.status_code != 409:
                raise _Failed("duplicate POST /runs was not rejected with 409")
            cases.append(
                {
                    "case": "duplicate-post-busy",
                    "mode": "live",
                    "result": "PASS",
                    "detail": {"status": 409},
                }
            )

            run_event_count = 0
            end_state: dict[str, Any] | None = None
            try:
                with client.stream(
                    "GET", f"/api/v1/runs/{api_run_id}/stream"
                ) as response:
                    if response.status_code != 200:
                        raise _Failed("SSE stream did not return 200")
                    for line in response.iter_lines():
                        if line.startswith("event: run_event"):
                            run_event_count += 1
                        elif line.startswith("data: ") and end_state is None:
                            try:
                                payload = json.loads(line[6:])
                            except ValueError:
                                continue
                            if isinstance(payload, dict) and payload.get("state") in {
                                "COMPLETED",
                                "ABORTED",
                                "ERROR",
                            }:
                                end_state = payload
                        elif line.startswith("event: end"):
                            break
            except httpx.HTTPError as exc:
                raise _Failed(f"SSE transport failed: {type(exc).__name__}") from None
            if end_state is None or end_state.get("state") != "COMPLETED":
                raise _Failed("SSE run did not complete")
            view = client.get(f"/api/v1/runs/{api_run_id}").json()
            if view.get("verdict") != "PASS":
                raise _Failed("API delay run verdict is not PASS")
            report_response = client.get(
                f"/api/v1/runs/{api_run_id}/report?format=json"
            )
            if report_response.status_code != 200:
                raise _Failed("API report download failed")
            html_response = client.get(
                f"/api/v1/runs/{api_run_id}/report?format=html"
            )
            if html_response.status_code != 200:
                raise _Failed("API HTML report download failed")
            delay_experiment = host_contracts.load_experiment_yaml(
                (evidence.root / T04_DELAY_EXPERIMENT).read_bytes()
            )
            verified = _t08_verify_report(
                evidence, api_run_id, delay_experiment, "protected"
            )
            cases.append(
                {
                    "case": "api-live-delay-sse",
                    "mode": "live",
                    "result": "PASS",
                    "detail": {
                        "run_id": api_run_id,
                        "events_on_stream": run_event_count,
                        "report": verified,
                    },
                }
            )

            # (c) compare the new protected run with a stored real pair
            stored = [
                item
                for item in manager.list_runs(limit=50)
                if item.get("scenario_id") == "fusion-delay"
                and item.get("mode") == "unprotected"
                and item.get("state") == "COMPLETED"
                and item.get("verdict") == "PASS"
            ]
            if not stored:
                raise _Failed("no stored unprotected delay run is available")
            unprotected_run_id = stored[0]["run_id"]
            comparison = client.post(
                "/api/v1/comparisons",
                json={
                    "run_ids": [api_run_id, unprotected_run_id],
                    "rounds": 1,
                },
            )
            if comparison.status_code != 202:
                raise _Failed("POST /comparisons run_ids failed")
            comparison_id = comparison.json()["comparison_id"]
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                comparison_view = client.get(
                    f"/api/v1/comparisons/{comparison_id}"
                ).json()
                if comparison_view.get("state") in {"COMPLETED", "ERROR"}:
                    break
                time.sleep(0.1)
            if (
                comparison_view.get("state") != "COMPLETED"
                or comparison_view.get("overall_verdict") != "PASS"
            ):
                raise _Failed("live comparison did not complete with PASS")
            cases.append(
                {
                    "case": "api-live-comparison",
                    "mode": "live",
                    "result": "PASS",
                    "detail": {
                        "comparison_id": comparison_id,
                        "run_ids": [api_run_id, unprotected_run_id],
                        "rounds": len(comparison_view.get("round_rows", [])),
                        "aggregates": comparison_view.get("aggregates"),
                    },
                }
            )

            # (d1) gateway killed mid-run -> ERROR/INVALID with a reason
            created = client.post(
                "/api/v1/runs",
                json={"scenario_id": "fusion-delay", "mode": "protected"},
            )
            if created.status_code != 202:
                raise _Failed("gateway-kill run was not accepted")
            kill_run_id = created.json()["run_id"]
            killed = False
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                view = client.get(f"/api/v1/runs/{kill_run_id}").json()
                session = manager._sessions.get(kill_run_id)
                if not killed and session is not None and len(session.events) > 50:
                    session._connection.kill_gateway()
                    killed = True
                if view.get("state") in {"COMPLETED", "ABORTED", "ERROR"}:
                    break
                time.sleep(0.1)
            if not killed:
                raise _Failed("gateway kill was not exercised")
            if view.get("state") not in {"ERROR", "ABORTED"} or view.get(
                "verdict"
            ) != "INVALID":
                raise _Failed("gateway kill did not end ERROR/INVALID")
            if not view.get("reasons"):
                raise _Failed("gateway kill ended without a reason")
            cases.append(
                {
                    "case": "api-live-gateway-kill",
                    "mode": "live",
                    "result": "PASS",
                    "detail": {
                        "run_id": kill_run_id,
                        "state": view["state"],
                        "verdict": view["verdict"],
                        "reasons": view["reasons"],
                    },
                }
            )

            # Let the killed gateway's supervisor reach its local deadline.
            time.sleep(13)
            # (d2) Host-side timeout through the CLI
            timeout_run, timeout_result = _t08_cli(
                evidence,
                [
                    "run",
                    "--config",
                    "experiments/fusion-delay.yaml",
                    "--timeout-seconds",
                    "2",
                ],
                label="t08-cli-timeout",
                timeout=90,
            )
            if timeout_run.code != 2:
                raise _Failed("Host-side timeout did not exit 2")
            if timeout_result.get("state") != "ABORTED":
                raise _Failed("Host-side timeout did not end ABORTED")
            if not any(
                "HOST_TIMEOUT" in reason
                for reason in timeout_result.get("reasons", [])
            ):
                raise _Failed("Host-side timeout has no HOST_TIMEOUT reason")
            cases.append(
                {
                    "case": "cli-live-host-timeout",
                    "mode": "live",
                    "result": "PASS",
                    "detail": {
                        "run_id": timeout_result.get("run_id"),
                        "state": timeout_result.get("state"),
                        "reasons": timeout_result.get("reasons"),
                    },
                }
            )

            # (d3) illegal requests start no fault
            before = len(client.get("/api/v1/runs").json()["runs"])
            illegal_status = []
            for payload in (
                {"scenario_id": "no-such-scenario"},
                {"scenario_id": "fusion-crash", "mode": "invalid"},
                {"config": "x" * 65_537},
            ):
                response = client.post("/api/v1/runs", json=payload)
                illegal_status.append(response.status_code)
                if response.status_code != 400:
                    raise _Failed("illegal request was not rejected with 400")
            after = len(client.get("/api/v1/runs").json()["runs"])
            if after != before:
                raise _Failed("illegal request created a run")
            cases.append(
                {
                    "case": "api-illegal-request",
                    "mode": "live",
                    "result": "PASS",
                    "detail": {"statuses": illegal_status, "runs_before": before, "runs_after": after},
                }
            )

        # (d4) target unreachable -> 503, HOST_ONLY closed-forward simulation
        unreachable_manager = host_orchestrator.RunManager(
            evidence.root,
            UnavailableBackend("simulated-closed-forward"),
            db_path=":memory:",
        )
        unreachable_app = host_api.create_app(manager=unreachable_manager)
        from starlette.testclient import TestClient

        with TestClient(unreachable_app) as test_client:
            unreachable = test_client.post(
                "/api/v1/runs", json={"scenario_id": "fusion-crash"}
            )
            if unreachable.status_code != 503:
                raise _Failed("unreachable target did not return 503")
            cases.append(
                {
                    "case": "api-target-unreachable",
                    "mode": "host_only",
                    "result": "PASS",
                    "detail": {
                        "status": 503,
                        "note": "simulated closed local forward; no guest contact",
                    },
                }
            )

        # (d5) replay of the stored real CLI run
        replay = host_orchestrator.replay_run(manager, cli_run_id)
        if not replay.get("identical"):
            raise _Failed("replay did not reproduce the report hash")
        cases.append(
            {
                "case": "replay-stored-live-run",
                "mode": "host_only",
                "result": "PASS",
                "detail": replay,
            }
        )

        # (d6) missing telemetry / unknown schema -> INVALID
        invalid = _t08_invalid_replay(
            evidence, cli_run_id, experiment
        )
        cases.append(
            {
                "case": "replay-invalid-evidence",
                "mode": "host_only",
                "result": "PASS",
                "detail": invalid,
            }
        )
        summary.update(result="PASS", exit_code=0, utc=_utc())
        write_json(evidence.log_dir / f"integration-{summary['case']}.json", summary)
        evidence.record(
            "T08",
            "integration-result",
            ["rl.py", "integration", "--case", T08_E2E_CASE],
            0,
            f"result=PASS\nbuild_id={build_id}\ncli_run={cli_run_id}\n"
            f"api_run={api_run_id}\n"
            f"cases={','.join(str(item['case']) for item in cases)}",
        )
    finally:
        server.should_exit = True
        server_thread.join(timeout=10)
        manager.close()


# ---------------------------------------------------------------------------
# FIX-008: repeated real gateway-kill trials through the Host API


def _fix008_remote_state(
    evidence: Evidence,
    spec: LiveTargetSpec,
    *,
    label: str,
    stage: str = "FIX008",
) -> dict[str, Any]:
    """Read-only guest project state: rl-* processes and the runs listing."""
    command = (
        f"cd {_sh_quote(spec.release)} || exit 69; "
        "processes=$(pidin 2>/dev/null) || exit 69; "
        "if printf '%s\\n' \"$processes\" | grep -E "
        "'rl-(sensor|fusion|control|supervisor|gateway)' >/dev/null 2>&1; then "
        "echo RL_BUSY; else echo RL_IDLE; fi; "
        "if [ -d runs ]; then echo RL_RUNS; ls runs; fi"
    )
    run = _run_remote(
        evidence,
        spec.target,
        command,
        stage=stage,
        label=label,
        release=spec.release,
        timeout=60,
    )
    if run.timed_out or run.code != 0:
        raise _Failed("the guest project-state probe did not complete")
    lines = [line.strip() for line in run.stdout.splitlines() if line.strip()]
    if "RL_BUSY" in lines:
        busy, idle = True, False
    elif "RL_IDLE" in lines:
        busy, idle = False, True
    else:
        raise _Failed("the guest project-state probe returned no idle/busy marker")
    runs: list[str] = []
    if "RL_RUNS" in lines:
        runs = lines[lines.index("RL_RUNS") + 1 :]
    return {
        "busy": busy,
        "idle": idle,
        "runs": runs,
        "exit_code": run.code,
        "evidence": run.path,
    }


def _fix008_wait_idle(
    evidence: Evidence,
    spec: LiveTargetSpec,
    *,
    prefix: str,
    timeout: float = FIX008_IDLE_TIMEOUT_S,
    stage: str = "FIX008",
) -> dict[str, Any]:
    """Wait until no rl-* process remains; return the final guest state."""
    started = time.monotonic()
    attempt = 0
    while True:
        attempt += 1
        state = _fix008_remote_state(
            evidence, spec, label=f"{prefix}-idle-{attempt}", stage=stage
        )
        if state["idle"] and not state["busy"]:
            state["waited_ms"] = round((time.monotonic() - started) * 1000)
            return state
        if time.monotonic() - started >= timeout:
            raise _Failed(
                "guest rl-* processes did not exit within the bounded deadline"
            )
        time.sleep(1.0)


def _fix008_download_supervisor(
    evidence: Evidence,
    spec: LiveTargetSpec,
    run_id: str,
    destination: Path,
    *,
    stage: str = "FIX008",
) -> Path:
    """Download one run's supervisor log without deleting anything remotely."""
    if destination.exists() or _is_link(destination):
        raise _Failed("supervisor log destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    run, _ = _scp_transfer(
        evidence,
        spec.target,
        f"{spec.target.alias}:{spec.release}/runs/{run_id}.supervisor.log",
        str(destination),
        label=f"{stage.lower()}-download-supervisor",
        legacy=spec.scp_mode == "legacy",
        release=spec.release,
    )
    if run.timed_out or run.code != 0:
        raise _Failed("supervisor log download failed")
    _assert_regular(destination, "downloaded supervisor log")
    return destination


def _fix008_all_runs(client: Any) -> list[dict[str, Any]]:
    """Read the complete stored-run list, paging past the default limit."""
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = client.get(
            "/api/v1/runs", params={"limit": 100, "offset": offset}
        ).json()["runs"]
        rows.extend(page)
        if len(page) < 100:
            return rows
        offset += len(page)


def _fix008_sequence_gap(events: list[Any]) -> str | None:
    """Return the first per-source sequence gap, if any."""
    expected: dict[tuple[str, int], int] = {}
    for event in events:
        key = (event.source_id.value, event.generation)
        wanted = expected.get(key, 1)
        if event.seq != wanted:
            return f"{key[0]}/{key[1]} expected {wanted}, got {event.seq}"
        expected[key] = wanted + 1
    return None


def _fix008_trial(
    evidence: Evidence,
    spec: LiveTargetSpec,
    client: Any,
    manager: Any,
    index: int,
    known_runs: set[str],
) -> tuple[dict[str, Any], bool]:
    """Run one gateway-kill trial and return ``(record, fatal)``."""
    trial: dict[str, Any] = {
        "trial": index,
        "started_utc": _utc(),
        "scenario": "fusion-delay",
        "mode": "protected",
    }
    problems: list[str] = []
    fatal = False
    run_id: str | None = None
    killed = False
    kill_mono: float | None = None
    terminal_seen = False
    view: dict[str, Any] = {}
    before: dict[str, Any] | None = None

    def check(condition: bool, detail: str) -> None:
        if not condition:
            problems.append(detail)

    try:
        space = _read_data_space(
            evidence,
            spec.target,
            spec.release,
            stage="FIX008",
            required_kb=T08_E2E_REQUIRED_KB,
        )
        trial["space_before_kb"] = space.available_kb
        if not space.ok:
            problems.append(space.reason or "guest free space is below the trial budget")
            return trial, True
        before = _fix008_remote_state(
            evidence, spec, label=f"trial-{index}-before"
        )
        check(
            before["idle"] and not before["busy"],
            "guest rl-* processes were not idle before the trial",
        )
        trial["guest_runs_before"] = len(before["runs"])
        if problems:
            return trial, True
        created = client.post(
            "/api/v1/runs",
            json={"scenario_id": "fusion-delay", "mode": "protected"},
        )
        if created.status_code != 202:
            problems.append(f"POST /runs returned {created.status_code}")
            return trial, True
        created_body = created.json()
        run_id = created_body["run_id"]
        trial["run_id"] = run_id
        trial["created_state"] = created_body.get("state")
        prefix = f"/api/v1/runs/{run_id}"
        deadline = time.monotonic() + FIX008_RUN_TIMEOUT_S
        while True:
            response = client.get(prefix)
            view = response.json()
            session = manager._sessions.get(run_id)
            if not killed and session is not None and len(session.events) > 50:
                connection = session._connection
                if connection is None:
                    problems.append("the active run had no live connection to kill")
                    return trial, True
                inner = getattr(connection, "_session", None)
                server = getattr(inner, "server", None)
                tunnel = getattr(inner, "tunnel", None)
                kill_mono = time.monotonic()
                trial["events_at_kill"] = len(session.events)
                trial["kill"] = {
                    "utc": _utc(),
                    "events_at_kill": len(session.events),
                }
                connection.kill_gateway()
                killed = True
                trial["kill"].update(
                    local_gateway_exit=(
                        server.returncode if server is not None else None
                    ),
                    local_tunnel_exit=(
                        tunnel.returncode if tunnel is not None else None
                    ),
                )
            if view.get("state") in {"COMPLETED", "ABORTED", "ERROR"}:
                terminal_seen = True
                break
            if time.monotonic() >= deadline:
                trial["trial_result"] = "timeout"
                problems.append("the host did not reach a terminal state")
                break
            time.sleep(0.1)
        if not killed:
            problems.append("the gateway kill was never exercised")
            fatal = True
        if terminal_seen and kill_mono is not None:
            trial["latency"] = {
                "host_terminal_ms": round((time.monotonic() - kill_mono) * 1000, 1)
            }
    except Exception as exc:  # noqa: BLE001 - one trial must not lose its record
        problems.append(f"trial aborted: {type(exc).__name__}: {exc}")
        fatal = True

    trial["state"] = view.get("state")
    trial["verdict"] = view.get("verdict")
    trial["reasons"] = list(view.get("reasons") or [])

    if run_id is not None and killed:
        try:
            idle = _fix008_wait_idle(
                evidence, spec, prefix=f"fix008-trial-{index}"
            )
        except _Failed as exc:
            problems.append(str(exc))
            trial["trial_result"] = "FAIL"
            trial["problems"] = problems
            return trial, True
        latency = trial.setdefault("latency", {})
        if kill_mono is not None:
            latency["guest_idle_ms"] = round(
                (time.monotonic() - kill_mono) * 1000, 1
            )
        expected_runs = set(known_runs) | {
            run_id,
            run_id + ".supervisor.log",
        }
        actual_runs = set(idle["runs"])
        runs_consistent = (
            actual_runs == expected_runs
            and len(idle["runs"]) == len(expected_runs)
        )
        trial["cleanup"] = {
            "guest_idle": idle["idle"] and not idle["busy"],
            "idle_waited_ms": idle["waited_ms"],
            "guest_runs_after": len(idle["runs"]),
            "runs_consistent": runs_consistent,
            "runs_expected_entries": sorted(expected_runs - set(known_runs)),
        }
        check(runs_consistent, "the guest runs directory did not change as expected")
        try:
            after_space = _read_data_space(
                evidence,
                spec.target,
                spec.release,
                stage="FIX008",
                required_kb=T08_MIN_FREE_KB,
            )
            trial["space_after_kb"] = after_space.available_kb
        except LiveTargetError as exc:
            problems.append(f"post-trial space probe failed: {exc}")

        run_dir = evidence.root / T04_RUNS / run_id
        try:
            metadata = json.loads(
                (run_dir / "run.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            metadata = {}
            problems.append("host run metadata is unavailable")
        trial["host_metadata"] = {
            "state": metadata.get("state"),
            "verdict": metadata.get("verdict"),
            "error_code": metadata.get("error_code"),
            "finished_at": metadata.get("finished_at"),
        }
        check(metadata.get("state") in {"ERROR", "ABORTED"}, "host state is not ERROR/ABORTED")
        check(metadata.get("verdict") == "INVALID", "host verdict is not INVALID")
        check(
            metadata.get("error_code") == "TARGET_UNAVAILABLE",
            "host error code is not TARGET_UNAVAILABLE",
        )
        check(bool(view.get("reasons")), "the host run has no reason")
        check(
            not (run_dir / "events.ndjson").exists()
            and not (run_dir / "report.json").exists(),
            "an interrupted host run kept final evidence",
        )

        raw_destination = run_dir / "events.guest.ndjson"
        try:
            download_live_events(
                evidence, spec, run_id, raw_destination, stage="FIX008"
            )
            raw = raw_destination.read_bytes()
            raw_events = [
                host_contracts.parse_event(line)
                for line in raw.splitlines()
                if line
            ]
        except (LiveTargetError, host_contracts.ContractError, ValueError) as exc:
            raw_events = []
            problems.append(f"guest raw evidence is unavailable: {type(exc).__name__}")
        if raw_events:
            run_starts = sum(1 for event in raw_events if event.kind == "RUN_START")
            run_ends = sum(1 for event in raw_events if event.kind == "RUN_END")
            faults = sum(1 for event in raw_events if event.kind == "FAULT_APPLIED")
            gap = _fix008_sequence_gap(raw_events)
            end = raw_events[-1]
            unique_ids = len({event.event_id for event in raw_events}) == len(raw_events)
            trial["guest_events"] = {
                "path": raw_destination.relative_to(evidence.root).as_posix(),
                "sha256": _sha256_file(raw_destination),
                "bytes": len(raw),
                "count": len(raw_events),
                "run_start": run_starts,
                "run_end": run_ends,
                "fault_applied": faults,
                "unique_ids": unique_ids,
                "sequence_ok": gap is None,
                "sequence_gap": gap,
                "last_kind": end.kind,
                "last_status": getattr(end.data, "status", None).value
                if end.kind == "RUN_END"
                else None,
                "cleanup_ok": bool(getattr(end.data, "cleanup_ok", False))
                if end.kind == "RUN_END"
                else False,
            }
            check(run_starts == 1, "guest raw log does not have exactly one RUN_START")
            check(run_ends == 1, "guest raw log does not have exactly one RUN_END")
            check(faults == 1, "guest raw log does not have exactly one FAULT_APPLIED")
            check(unique_ids, "guest raw log repeats an event id")
            check(gap is None, f"guest raw log has a sequence gap: {gap}")
            check(
                end.kind == "RUN_END"
                and getattr(end.data, "cleanup_ok", False)
                and getattr(end.data, "status", None) is host_contracts.RunState.COMPLETED,
                "the guest supervisor did not complete locally with cleanup",
            )
            try:
                live_bytes = (run_dir / "events.live.ndjson").read_bytes()
                live_events = [
                    host_contracts.parse_event(line)
                    for line in live_bytes.splitlines()
                    if line
                ]
            except (OSError, host_contracts.ContractError, ValueError):
                live_events = []
            prefix_ok = len(live_events) <= len(raw_events) and all(
                a.model_dump(mode="json", by_alias=True)
                == b.model_dump(mode="json", by_alias=True)
                for a, b in zip(live_events, raw_events)
            )
            trial["host_stream"] = {
                "count": len(live_events),
                "prefix_of_guest": prefix_ok,
            }
            check(prefix_ok, "the host live stream is not a prefix of the guest raw log")

        log_destination = run_dir / "supervisor.guest.log"
        try:
            _fix008_download_supervisor(
                evidence, spec, run_id, log_destination
            )
            log_text = log_destination.read_text(
                encoding="utf-8", errors="replace"
            )
            completed = "T04 run result=COMPLETED" in log_text
            trial["supervisor"] = {
                "path": log_destination.relative_to(evidence.root).as_posix(),
                "completed": completed,
            }
            check(completed, "the guest supervisor log does not report COMPLETED")
        except (_Failed, OSError) as exc:
            problems.append(f"supervisor log check failed: {exc}")

    trial["trial_result"] = "PASS" if not problems else (
        trial.get("trial_result") if trial.get("trial_result") == "timeout" else "FAIL"
    )
    trial["problems"] = problems
    trial["finished_utc"] = _utc()
    return trial, fatal


def _run_fix008(
    evidence: Evidence,
    config: dict[str, str],
    manifest: dict[str, Any],
    summary: dict[str, Any],
) -> None:
    """Run ten serial real gateway kills through the Host API/orchestrator."""
    import threading

    import httpx
    import uvicorn

    from resiliencelab import api as host_api
    from resiliencelab import orchestrator as host_orchestrator
    from resiliencelab.live import LiveBackend

    build_id, files, build_path = _checked_build(evidence, manifest)
    summary.update(
        build_id=build_id,
        source_revision=manifest["source_revision"],
        files=files,
    )
    experiment = host_contracts.load_experiment_yaml(
        (evidence.root / T04_DELAY_EXPERIMENT).read_bytes()
    )
    if (
        experiment.name != "fusion-delay"
        or host_contracts.config_hash(experiment) != T04_DELAY_PROTECTED_HASH
    ):
        raise _Failed("fusion-delay experiment is not the frozen preset")
    spec = prepare_live_target(evidence, config, manifest)
    try:
        require_live_space(
            evidence,
            spec.target,
            spec.release,
            stage="FIX008",
            required_kb=T08_E2E_REQUIRED_KB,
        )
    except LiveTargetError as exc:
        raise _Blocked(str(exc)) from None
    backend = LiveBackend(spec, evidence, sys.modules[__name__])
    manager = host_orchestrator.RunManager(evidence.root, backend)
    port = _t06_free_port()
    app = host_api.create_app(manager=manager)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
        )
    )
    server_thread = threading.Thread(
        target=server.run, name="fix008-api", daemon=True
    )
    started_utc = _utc()
    trials: list[dict[str, Any]] = []
    baseline_runs: list[str] = []
    baseline_history: list[dict[str, Any]] = []
    fatal: str | None = None
    try:
        server_thread.start()
        _t08_wait_api(port)
        # Each /health probe opens and closes a short-lived gateway.  Let the
        # readiness probe finish before starting another one.
        _fix008_wait_idle(
            evidence, spec, prefix="startup-settle", timeout=30.0
        )
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}", timeout=60.0
        ) as client:
            health = client.get("/api/v1/health").json()
            if health.get("data_mode") != "live":
                raise _Failed("API health did not report data_mode=live")
            initial = _fix008_wait_idle(
                evidence, spec, prefix="health-settle", timeout=30.0
            )
            baseline_history = _fix008_all_runs(client)
            baseline_ids = {item["run_id"] for item in baseline_history}
            baseline_runs = list(initial["runs"])
            known_runs = set(baseline_runs)
            for index in range(1, FIX008_TRIALS + 1):
                trial, stop = _fix008_trial(
                    evidence,
                    spec,
                    client,
                    manager,
                    index,
                    known_runs,
                )
                trials.append(trial)
                if trial.get("run_id"):
                    known_runs |= {
                        trial["run_id"],
                        trial["run_id"] + ".supervisor.log",
                    }
                evidence.record(
                    "FIX008",
                    f"trial-{index:02d}",
                    ["fix008-gateway-kill", f"trial={index}"],
                    0 if trial["trial_result"] == "PASS" else 2,
                    json.dumps(trial, indent=2, sort_keys=True),
                )
                if stop:
                    fatal = f"trial {index} could not complete cleanly"
                    break
            final = _fix008_wait_idle(evidence, spec, prefix="fix008-final")
            final_runs = list(final["runs"])
            summary["final_guest_runs"] = len(final_runs)
            history_after = _fix008_all_runs(client)
            history_ids_after = {item["run_id"] for item in history_after}
            missing_history = sorted(baseline_ids - history_ids_after)
            summary["history"] = {
                "before": len(baseline_history),
                "after": len(history_after),
                "missing": missing_history,
            }
            if missing_history:
                fatal = fatal or "stored historical runs disappeared after the trials"
    finally:
        server.should_exit = True
        server_thread.join(timeout=10)
        manager.close()

    counts = {
        "PASS": sum(1 for item in trials if item["trial_result"] == "PASS"),
        "FAIL": sum(1 for item in trials if item["trial_result"] == "FAIL"),
        "INVALID": sum(1 for item in trials if item.get("verdict") == "INVALID"),
        "timeout": sum(1 for item in trials if item["trial_result"] == "timeout"),
    }
    aggregate = {
        "trials_requested": FIX008_TRIALS,
        "trials_recorded": len(trials),
        "PASS": counts["PASS"],
        "FAIL": counts["FAIL"],
        "INVALID": counts["INVALID"],
        "timeout": counts["timeout"],
        "host_states": {
            state: sum(1 for item in trials if item.get("state") == state)
            for state in ("COMPLETED", "ABORTED", "ERROR")
        },
        "all_supervisors_completed_locally": all(
            (item.get("supervisor") or {}).get("completed")
            for item in trials
        )
        and len(trials) == FIX008_TRIALS,
        "all_cleanups_verified": all(
            (item.get("cleanup") or {}).get("runs_consistent")
            and (item.get("cleanup") or {}).get("guest_idle")
            for item in trials
        )
        and len(trials) == FIX008_TRIALS,
    }
    receipt = {
        "case": FIX008_CASE,
        "session": evidence.session,
        "build_id": build_id,
        "source_revision": manifest["source_revision"],
        "started_utc": started_utc,
        "finished_utc": _utc(),
        "trials": trials,
        "baseline_runs": baseline_runs,
        "aggregate": aggregate,
        "earlier_failures": [
            {
                "session": "20261205T171620Z-d46b10b3",
                "reason": "gateway kill did not end ERROR/INVALID",
                "symptom": "guest port 8765 already listened; gateway-port-occupied",
            },
            {
                "session": "20261205T171928Z-ce81f4dc",
                "reason": "gateway kill did not end ERROR/INVALID",
                "symptom": "guest port 8765 already listened; gateway-port-occupied",
            },
        ],
        "symptom_reproduced": any(
            "port" in problem.lower()
            for item in trials
            for problem in item.get("problems", [])
        ),
        "failure": fatal,
    }
    receipt["result"] = (
        "PASS"
        if counts["PASS"] == FIX008_TRIALS
        and counts["FAIL"] == 0
        and counts["timeout"] == 0
        and aggregate["all_supervisors_completed_locally"]
        and aggregate["all_cleanups_verified"]
        and fatal is None
        else "FAIL"
    )
    write_json(evidence.root / FIX008_RECEIPT, receipt)
    summary.update(
        result=receipt["result"],
        trials=len(trials),
        aggregate=aggregate,
        failure=fatal,
    )
    write_json(evidence.log_dir / f"integration-{FIX008_CASE}.json", summary)
    evidence.record(
        "FIX008",
        "integration-result",
        ["rl.py", "integration", "--case", FIX008_CASE],
        0 if receipt["result"] == "PASS" else 2,
        f"result={receipt['result']}\n"
        f"aggregate={json.dumps(aggregate, sort_keys=True, default=str)}",
    )
    if receipt["result"] != "PASS":
        raise _Failed(
            f"gateway-kill repetition was not clean: {fatal or counts}"
        )


def _fix003_gateway_loss_trial(
    evidence: Evidence,
    spec: LiveTargetSpec,
    client: Any,
    manager: Any,
    known_runs: set[str],
    experiment: Any,
) -> tuple[dict[str, Any], list[str]]:
    """Start one real run through the gateway, kill it, prove local completion.

    The run is created through the Host API and served by a real ``rl-gateway``
    over the pinned SSH forward.  Killing that control connection must end the
    host run as ``ERROR``/``INVALID``/``TARGET_UNAVAILABLE`` while the guest
    Supervisor finishes locally, reaps its children and leaves a consistent run
    directory whose raw NDJSON the independent verifier re-checks.
    """
    trial: dict[str, Any] = {
        "trial": "A",
        "started_utc": _utc(),
        "scenario": "fusion-delay",
        "mode": "protected",
        "description": (
            "A run is started through the Host API and the guest rl-gateway; the "
            "Gateway/host control connection is killed mid-run, so the Supervisor "
            "must finish locally."
        ),
    }
    problems: list[str] = []
    run_id: str | None = None
    killed = False

    def check(condition: bool, detail: str) -> None:
        if not condition:
            problems.append(detail)

    try:
        before = _fix008_remote_state(
            evidence, spec, label="fix003-trial-a-before", stage="FIX003"
        )
        check(
            before["idle"] and not before["busy"],
            "guest rl-* processes were not idle before the trial",
        )
        trial["guest_runs_before"] = len(before["runs"])
        known_runs = set(known_runs) | set(before["runs"])
        if problems:
            trial["trial_result"] = "FAIL"
            trial["problems"] = problems
            trial["finished_utc"] = _utc()
            return trial, problems
        created = client.post(
            "/api/v1/runs",
            json={"scenario_id": "fusion-delay", "mode": "protected"},
        )
        if created.status_code != 202:
            problems.append(f"POST /runs returned {created.status_code}")
            trial["trial_result"] = "FAIL"
            trial["problems"] = problems
            trial["finished_utc"] = _utc()
            return trial, problems
        body = created.json()
        run_id = body["run_id"]
        trial["run_id"] = run_id
        trial["created_state"] = body.get("state")
        prefix = f"/api/v1/runs/{run_id}"
        deadline = time.monotonic() + FIX003_RUN_TIMEOUT_S
        view: dict[str, Any] = {}
        while True:
            view = client.get(prefix).json()
            session = manager._sessions.get(run_id)
            if (
                not killed
                and session is not None
                and len(session.events) > FIX003_KILL_AFTER_EVENTS
            ):
                connection = session._connection
                if connection is None:
                    problems.append("the active run had no live connection to kill")
                    trial["trial_result"] = "FAIL"
                    trial["problems"] = problems
                    trial["finished_utc"] = _utc()
                    return trial, problems
                inner = getattr(connection, "_session", None)
                gateway_server = getattr(inner, "server", None)
                tunnel = getattr(inner, "tunnel", None)
                trial["kill"] = {
                    "utc": _utc(),
                    "events_at_kill": len(session.events),
                }
                connection.kill_gateway()
                killed = True
                trial["kill"].update(
                    local_gateway_exit=(
                        gateway_server.returncode
                        if gateway_server is not None
                        else None
                    ),
                    local_tunnel_exit=(
                        tunnel.returncode if tunnel is not None else None
                    ),
                )
            if view.get("state") in {"COMPLETED", "ABORTED", "ERROR"}:
                break
            if time.monotonic() >= deadline:
                problems.append("the host did not reach a terminal state")
                break
            time.sleep(0.1)
        trial["state"] = view.get("state")
        trial["verdict"] = view.get("verdict")
        trial["reasons"] = list(view.get("reasons") or [])
        if not killed:
            problems.append("the gateway kill was never exercised")
    except Exception as exc:  # noqa: BLE001 - one trial must not lose its record
        problems.append(f"trial aborted: {type(exc).__name__}: {exc}")

    if run_id is None or not killed:
        trial["trial_result"] = "FAIL"
        trial["problems"] = problems
        trial["finished_utc"] = _utc()
        return trial, problems

    try:
        idle = _fix008_wait_idle(
            evidence,
            spec,
            prefix="fix003-trial-a",
            timeout=FIX003_IDLE_TIMEOUT_S,
            stage="FIX003",
        )
    except _Failed as exc:
        problems.append(str(exc))
        trial["trial_result"] = "FAIL"
        trial["problems"] = problems
        trial["finished_utc"] = _utc()
        return trial, problems

    expected_new = {run_id, run_id + ".supervisor.log"}
    expected_runs = set(known_runs) | expected_new
    actual_runs = set(idle["runs"])
    runs_consistent = (
        actual_runs == expected_runs and len(idle["runs"]) == len(expected_runs)
    )
    trial["cleanup"] = {
        "guest_idle": idle["idle"] and not idle["busy"],
        "idle_waited_ms": idle["waited_ms"],
        "guest_runs_after": len(idle["runs"]),
        "runs_consistent": runs_consistent,
        "runs_expected_new": sorted(expected_new),
    }
    check(runs_consistent, "the guest runs directory did not change as expected")
    check(trial["cleanup"]["guest_idle"], "guest rl-* processes remained after the trial")

    run_dir = evidence.root / T04_RUNS / run_id
    try:
        metadata = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        metadata = {}
        problems.append("host run metadata is unavailable")
    trial["host_metadata"] = {
        "state": metadata.get("state"),
        "verdict": metadata.get("verdict"),
        "error_code": metadata.get("error_code"),
        "finished_at": metadata.get("finished_at"),
    }
    check(metadata.get("state") in {"ERROR", "ABORTED"}, "host state is not ERROR/ABORTED")
    check(metadata.get("verdict") == "INVALID", "host verdict is not INVALID")
    check(
        metadata.get("error_code") == "TARGET_UNAVAILABLE",
        "host error code is not TARGET_UNAVAILABLE",
    )
    check(bool(trial["reasons"]), "the host run has no reason")
    check(
        not (run_dir / "events.ndjson").exists()
        and not (run_dir / "report.json").exists(),
        "an interrupted host run kept final evidence",
    )

    raw_destination = run_dir / "events.guest.ndjson"
    raw_bytes = b""
    try:
        download_live_events(evidence, spec, run_id, raw_destination, stage="FIX003")
        raw_bytes = raw_destination.read_bytes()
    except (LiveTargetError, OSError) as exc:
        problems.append(f"guest raw evidence is unavailable: {type(exc).__name__}")

    if raw_bytes:
        try:
            raw_events = [
                host_contracts.parse_event(line)
                for line in raw_bytes.splitlines()
                if line
            ]
        except (host_contracts.ContractError, ValueError):
            raw_events = []
            problems.append("guest raw evidence could not be parsed")
        if raw_events:
            kinds = [event.kind for event in raw_events]
            end = raw_events[-1]
            gap = _fix008_sequence_gap(raw_events)
            trial["guest_events"] = {
                "path": raw_destination.relative_to(evidence.root).as_posix(),
                "sha256": _sha256_file(raw_destination),
                "bytes": len(raw_bytes),
                "count": len(raw_events),
                "run_start": kinds.count("RUN_START"),
                "run_end": kinds.count("RUN_END"),
                "fault_applied": kinds.count("FAULT_APPLIED"),
                "unique_ids": len({event.event_id for event in raw_events})
                == len(raw_events),
                "sequence_ok": gap is None,
                "sequence_gap": gap,
                "last_kind": end.kind,
                "last_status": (
                    getattr(end.data, "status", None).value
                    if end.kind == "RUN_END"
                    else None
                ),
                "cleanup_ok": (
                    bool(getattr(end.data, "cleanup_ok", False))
                    if end.kind == "RUN_END"
                    else False
                ),
            }
            check(
                kinds.count("RUN_START") == 1,
                "guest raw log does not have exactly one RUN_START",
            )
            check(
                kinds.count("RUN_END") == 1,
                "guest raw log does not have exactly one RUN_END",
            )
            check(
                kinds.count("FAULT_APPLIED") == 1,
                "guest raw log does not have exactly one FAULT_APPLIED",
            )
            check(
                trial["guest_events"]["unique_ids"],
                "guest raw log repeats an event id",
            )
            check(gap is None, f"guest raw log has a sequence gap: {gap}")
            check(
                end.kind == "RUN_END"
                and getattr(end.data, "cleanup_ok", False)
                and getattr(end.data, "status", None)
                is host_contracts.RunState.COMPLETED,
                "the guest supervisor did not complete locally with cleanup",
            )
        verification = verify_t04_evidence(raw_bytes, experiment, "protected")
        trial["verification"] = verification.to_dict()
        trial["verdict_independent"] = verification.verdict.value
        check(
            verification.verdict is host_contracts.Verdict.PASS,
            f"independent verdict is {verification.verdict.value}",
        )

        try:
            log_destination = run_dir / "supervisor.guest.log"
            _fix008_download_supervisor(
                evidence, spec, run_id, log_destination, stage="FIX003"
            )
            log_text = log_destination.read_text(
                encoding="utf-8", errors="replace"
            )
            completed = "T04 run result=COMPLETED" in log_text
            trial["supervisor"] = {
                "path": log_destination.relative_to(evidence.root).as_posix(),
                "completed": completed,
            }
            check(completed, "the guest supervisor log does not report COMPLETED")
        except (_Failed, OSError) as exc:
            problems.append(f"supervisor log check failed: {exc}")

    try:
        after_space = _read_data_space(
            evidence,
            spec.target,
            spec.release,
            stage="FIX003",
            required_kb=T08_MIN_FREE_KB,
        )
        trial["space_after_kb"] = after_space.available_kb
    except LiveTargetError as exc:
        problems.append(f"post-trial space probe failed: {exc}")

    trial["trial_result"] = "PASS" if not problems else "FAIL"
    trial["problems"] = problems
    trial["finished_utc"] = _utc()
    return trial, problems


def _fix003_watchdog_loss_trial(
    evidence: Evidence,
    spec: LiveTargetSpec,
    backend: Any,
    known_runs: set[str],
) -> tuple[dict[str, Any], list[str]]:
    """Fire the fixed 60 s watchdog while a real gateway control link is killed."""
    trial: dict[str, Any] = {
        "trial": "B",
        "started_utc": _utc(),
        "description": (
            "The fixed default-watchdog diagnostic runs while a fresh authenticated "
            "rl-gateway control connection is killed inside the 60 s barrier; the "
            "unchanged default watchdog must still fire and reap all three children."
        ),
    }
    problems: list[str] = []
    kill_state: dict[str, Any] = {}

    def check(condition: bool, detail: str) -> None:
        if not condition:
            problems.append(detail)

    control = None
    try:
        control = backend.open(str(uuid4()))
        trial["control_connection"] = {
            "opened": True,
            "transport": "ssh-tcp-forward",
        }
    except Exception as exc:  # noqa: BLE001
        problems.append(
            f"the gateway control connection could not be opened: {type(exc).__name__}"
        )
        trial["trial_result"] = "FAIL"
        trial["problems"] = problems
        trial["finished_utc"] = _utc()
        return trial, problems

    def kill_control() -> None:
        kill_state["mono"] = time.monotonic()
        try:
            control.kill_gateway()
            kill_state["ok"] = True
        except Exception as exc:  # noqa: BLE001
            kill_state["ok"] = False
            kill_state["error"] = type(exc).__name__

    watchdog_run_id = str(uuid4())
    trial["watchdog_run_id"] = watchdog_run_id
    started = time.monotonic()
    timer = threading.Timer(FIX003_WATCHDOG_KILL_AFTER_S, kill_control)
    run = None
    try:
        timer.start()
        run = _supervisor_run(
            evidence,
            spec.target,
            spec.release,
            "watchdog-check",
            watchdog_run_id,
            WATCHDOG_TIMEOUT_S,
        )
    finally:
        timer.cancel()
        try:
            control.close()
        except Exception:  # noqa: BLE001 - cleanup must not mask the record
            pass
    wall_s = time.monotonic() - started
    if run is None:
        problems.append("the watchdog diagnostic did not run")
        trial["trial_result"] = "FAIL"
        trial["problems"] = problems
        trial["finished_utc"] = _utc()
        return trial, problems

    trial["run"] = _run_record(evidence, run, watchdog_run_id)
    trial["wall_s"] = round(wall_s, 3)
    trial["gateway_kill"] = {
        "after_s": FIX003_WATCHDOG_KILL_AFTER_S,
        "occurred": "mono" in kill_state,
        "ok": bool(kill_state.get("ok")),
        "error": kill_state.get("error"),
        "elapsed_before_fire_s": (
            round(kill_state["mono"] - started, 3)
            if "mono" in kill_state
            else None
        ),
    }
    check(bool(kill_state.get("ok")), "the gateway control connection was not killed")
    if "mono" in kill_state:
        check(
            kill_state["mono"] - started < WATCHDOG_MIN_WALL_S,
            "the gateway was killed after the watchdog deadline",
        )
    if run.timed_out:
        problems.append("the watchdog diagnostic exceeded the bounded host timeout")
    elif run.code is None:
        problems.append("the watchdog diagnostic did not report an exit status")
    elif run.code == 255:
        problems.append("SSH transport failed during the watchdog diagnostic")
    elif run.code == 3:
        problems.append("the watchdog diagnostic reported a permission blocker")
    elif run.code != 2:
        problems.append(f"the watchdog diagnostic exited with status {run.code}")
    else:
        check(
            wall_s >= WATCHDOG_MIN_WALL_S,
            "the watchdog fired before the 60 s deadline",
        )
        try:
            trial["marker"] = _check_watchdog_evidence(
                run.stdout, run.stderr, watchdog_run_id
            )
        except _Failed as exc:
            problems.append(str(exc))

    try:
        _require_no_project_workload(
            evidence,
            spec.target,
            spec.release,
            label="fix003-watchdog-idle-after",
            before=False,
        )
        trial["no_leftover_processes"] = True
    except (_Failed, _Blocked) as exc:
        trial["no_leftover_processes"] = False
        problems.append(str(exc))

    try:
        after = _fix008_remote_state(
            evidence, spec, label="fix003-trial-b-after", stage="FIX003"
        )
        trial["runs_unchanged"] = set(after["runs"]) == known_runs
        trial["guest_runs_after"] = len(after["runs"])
        check(
            trial["runs_unchanged"],
            "the watchdog diagnostic changed the guest runs directory",
        )
    except _Failed as exc:
        problems.append(str(exc))

    trial["trial_result"] = "PASS" if not problems else "FAIL"
    trial["problems"] = problems
    trial["finished_utc"] = _utc()
    return trial, problems


def _run_fix003(
    evidence: Evidence,
    config: dict[str, str],
    manifest: dict[str, Any],
    summary: dict[str, Any],
) -> None:
    """Combine a real gateway kill with the unchanged default 60 s watchdog."""
    import httpx
    import uvicorn

    from resiliencelab import api as host_api
    from resiliencelab import orchestrator as host_orchestrator
    from resiliencelab.live import LiveBackend

    build_id, files, build_path = _checked_build(evidence, manifest)
    summary.update(
        build_id=build_id,
        source_revision=manifest["source_revision"],
        build_manifest=(build_path / "manifest.json")
        .relative_to(evidence.root)
        .as_posix(),
        files=files,
    )
    experiment = host_contracts.load_experiment_yaml(
        (evidence.root / T04_DELAY_EXPERIMENT).read_bytes()
    )
    if (
        experiment.name != "fusion-delay"
        or host_contracts.config_hash(experiment) != T04_DELAY_PROTECTED_HASH
    ):
        raise _Failed("fusion-delay experiment is not the frozen preset")
    spec = prepare_live_target(evidence, config, manifest)
    try:
        space_before = require_live_space(
            evidence,
            spec.target,
            spec.release,
            stage="FIX003",
            required_kb=T08_E2E_REQUIRED_KB,
        )
    except LiveTargetError as exc:
        raise _Blocked(str(exc)) from None
    backend = LiveBackend(spec, evidence, sys.modules[__name__])
    manager = host_orchestrator.RunManager(evidence.root, backend)
    port = _t06_free_port()
    app = host_api.create_app(manager=manager)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
        )
    )
    server_thread = threading.Thread(
        target=server.run, name="fix003-api", daemon=True
    )
    started_utc = _utc()
    trial_a: dict[str, Any] = {}
    trial_b: dict[str, Any] = {}
    problems: list[str] = []
    try:
        server_thread.start()
        _t08_wait_api(port)
        _fix008_wait_idle(
            evidence, spec, prefix="fix003-startup-settle", timeout=30.0,
            stage="FIX003",
        )
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}", timeout=60.0
        ) as client:
            health = client.get("/api/v1/health").json()
            if health.get("data_mode") != "live":
                raise _Failed("API health did not report data_mode=live")
            settled = _fix008_wait_idle(
                evidence, spec, prefix="fix003-health-settle", timeout=30.0,
                stage="FIX003",
            )
            known_runs = set(settled["runs"])
            trial_a, problems_a = _fix003_gateway_loss_trial(
                evidence, spec, client, manager, known_runs, experiment
            )
            problems.extend(problems_a)
            after_a = _fix008_wait_idle(
                evidence,
                spec,
                prefix="fix003-between-trials",
                timeout=FIX003_IDLE_TIMEOUT_S,
                stage="FIX003",
            )
            trial_b, problems_b = _fix003_watchdog_loss_trial(
                evidence, spec, backend, set(after_a["runs"])
            )
            problems.extend(problems_b)
    finally:
        server.should_exit = True
        server_thread.join(timeout=10)
        manager.close()

    result = "PASS" if not problems else "FAIL"
    receipt = {
        "case": FIX003_CASE,
        "session": evidence.session,
        "build_id": build_id,
        "source_revision": manifest["source_revision"],
        "started_utc": started_utc,
        "finished_utc": _utc(),
        "space_before": space_before,
        "trial_a_gateway_loss": trial_a,
        "trial_b_watchdog_under_gateway_loss": trial_b,
        "problems": problems,
        "result": result,
    }
    write_json(evidence.root / FIX003_RECEIPT, receipt)
    summary.update(
        result=result, trial_a=trial_a, trial_b=trial_b, problems=problems
    )
    write_json(evidence.log_dir / f"integration-{FIX003_CASE}.json", summary)
    evidence.record(
        "FIX003",
        "integration-result",
        ["rl.py", "integration", "--case", FIX003_CASE],
        0 if result == "PASS" else 2,
        f"result={result}\n"
        f"run_id={trial_a.get('run_id')}\n"
        f"host_state={trial_a.get('state')}\n"
        f"host_verdict={trial_a.get('verdict')}\n"
        f"independent_verdict={trial_a.get('verdict_independent')}\n"
        f"watchdog_elapsed_ns={(trial_b.get('marker') or {}).get('elapsed_ns')}\n"
        f"problems={len(problems)}",
    )
    if result != "PASS":
        raise _Failed(
            f"host/gateway-loss watchdog case was not clean: {problems[0]}"
        )


def _run_fix004(
    evidence: Evidence,
    config: dict[str, str],
    manifest: dict[str, Any],
    summary: dict[str, Any],
) -> None:
    """Controlled native telemetry loss through the real Host API path."""
    import threading

    import httpx
    import uvicorn

    from resiliencelab import api as host_api
    from resiliencelab import orchestrator as host_orchestrator
    from resiliencelab.live import LiveBackend

    build_id, files, build_path = _checked_build(evidence, manifest)
    summary.update(
        build_id=build_id,
        source_revision=manifest["source_revision"],
        files=files,
    )
    experiment = host_contracts.load_experiment_yaml(
        (evidence.root / T04_DELAY_EXPERIMENT).read_bytes()
    )
    if (
        experiment.name != "fusion-delay"
        or host_contracts.config_hash(experiment) != T04_DELAY_PROTECTED_HASH
    ):
        raise _Failed("fusion-delay experiment is not the frozen preset")
    spec = prepare_live_target(evidence, config, manifest)
    try:
        require_live_space(
            evidence,
            spec.target,
            spec.release,
            stage="FIX004",
            required_kb=T08_E2E_REQUIRED_KB,
        )
    except LiveTargetError as exc:
        raise _Blocked(str(exc)) from None
    backend = LiveBackend(
        spec,
        evidence,
        sys.modules[__name__],
        launch_env={"RL_TEST_TELEMETRY_DROP": str(FIX004_TEST_DROP)},
    )
    manager = host_orchestrator.RunManager(evidence.root, backend)
    port = _t06_free_port()
    app = host_api.create_app(manager=manager)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
        )
    )
    server_thread = threading.Thread(
        target=server.run, name="fix004-api", daemon=True
    )
    run_id: str | None = None
    view: dict[str, Any] = {}
    integrity: dict[str, Any] = {}
    try:
        server_thread.start()
        _t08_wait_api(port)
        _fix008_wait_idle(
            evidence,
            spec,
            prefix="fix004-startup-settle",
            timeout=30.0,
            stage="FIX004",
        )
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}", timeout=60.0
        ) as client:
            health = client.get("/api/v1/health").json()
            if health.get("data_mode") != "live":
                raise _Failed("API health did not report data_mode=live")
            _fix008_wait_idle(
                evidence,
                spec,
                prefix="fix004-health-settle",
                timeout=30.0,
                stage="FIX004",
            )
            created = client.post(
                "/api/v1/runs",
                json={"scenario_id": "fusion-delay", "mode": "protected"},
            )
            if created.status_code != 202:
                raise _Failed(f"POST /runs returned {created.status_code}")
            run_id = created.json()["run_id"]
            deadline = time.monotonic() + 90.0
            while True:
                view = client.get(f"/api/v1/runs/{run_id}").json()
                if view.get("state") in {"COMPLETED", "ABORTED", "ERROR"}:
                    break
                if time.monotonic() >= deadline:
                    raise _Failed("the controlled loss run did not finish")
                time.sleep(0.15)
            integrity = client.get(
                f"/api/v1/runs/{run_id}/integrity"
            ).json()
    finally:
        server.should_exit = True
        server_thread.join(timeout=10)
        manager.close()

    if run_id is None:
        raise _Failed("the controlled loss run never started")
    run_dir = evidence.root / T04_RUNS / run_id
    if view.get("state") != "COMPLETED":
        raise _Failed("the controlled loss run did not complete locally")
    if view.get("verdict") == "PASS":
        raise _Failed("a run with dropped telemetry was reported PASS")
    if view.get("verdict") != "INVALID":
        raise _Failed("the controlled loss run verdict is not INVALID")
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    verification = json.loads(
        (run_dir / "verification.json").read_text(encoding="utf-8")
    )
    if report.get("verdict") != "INVALID":
        raise _Failed("the stored report did not keep the INVALID verdict")
    if verification.get("verdict") != "INVALID":
        raise _Failed("the independent verifier did not mark the run INVALID")
    reason_codes = {
        item.get("code") for item in verification.get("reasons", [])
    }
    for required in ("TELEMETRY_DROPPED", "SEQ_GAP"):
        if required not in reason_codes:
            raise _Failed(f"the verifier did not report {required}")
    service_codes = {
        code
        for code in reason_codes
        if code in {
            "UNEXPECTED_PROCESS_EXIT",
            "FUSION_GENERATION_COUNT",
            "CLEANUP_INCOMPLETE",
            "STATUS_NOT_COMPLETED",
            "RECOVERY_FAILED",
        }
    }
    if service_codes:
        raise _Failed(
            "telemetry loss was misreported as a service failure: "
            + ",".join(sorted(service_codes))
        )
    raw_path = run_dir / "events.raw.ndjson"
    raw = raw_path.read_bytes()
    events = [
        host_contracts.parse_event(line)
        for line in raw.splitlines()
        if line
    ]
    drops = [event for event in events if event.kind == "TELEMETRY_DROPPED"]
    dropped_total = sum(int(event.data.count) for event in drops)
    dropped_reasons = {event.data.reason for event in drops}
    if dropped_total < FIX004_TEST_DROP:
        raise _Failed(
            f"only {dropped_total} dropped records were recorded; "
            f"{FIX004_TEST_DROP} were requested"
        )
    if "ring_full" not in dropped_reasons:
        raise _Failed("the raw log has no ring_full drop notification")
    expected: dict[tuple[str, int], int] = {}
    missing_total = 0
    for event in events:
        key = (event.source_id.value, event.generation)
        wanted = expected.get(key, 1)
        if event.seq > wanted:
            missing_total += event.seq - wanted
        expected[key] = event.seq + 1
    if missing_total < FIX004_TEST_DROP:
        raise _Failed("the raw log has no observable sequence gap")
    control_summaries = [
        event
        for event in events
        if event.kind == "SOURCE_SUMMARY"
        and event.source_id.value == "control"
    ]
    control_dropped = int(control_summaries[-1].data.dropped) if control_summaries else 0
    if control_dropped < FIX004_TEST_DROP:
        raise _Failed("the Control source summary does not account for the loss")
    end = events[-1]
    if (
        end.kind != "RUN_END"
        or end.data.status is not host_contracts.RunState.COMPLETED
        or not end.data.cleanup_ok
    ):
        raise _Failed("the supervisor did not complete locally with cleanup")
    if any(
        event.kind == "PROCESS_EXITED" and event.data.exit_status != 0
        for event in events
    ):
        raise _Failed("a workload process exited abnormally during telemetry loss")
    if any(event.kind == "RECOVERY_FAILED" for event in events):
        raise _Failed("a recovery failure was recorded during telemetry loss")
    guest_destination = run_dir / "events.guest.ndjson"
    download_live_events(
        evidence, spec, run_id, guest_destination, stage="FIX004"
    )
    if guest_destination.read_bytes() != raw:
        raise _Failed("the guest raw log differs from the host raw download")
    log_destination = run_dir / "supervisor.guest.log"
    _fix008_download_supervisor(
        evidence, spec, run_id, log_destination, stage="FIX004"
    )
    log_text = log_destination.read_text(encoding="utf-8", errors="replace")
    if "T04 run result=COMPLETED" not in log_text:
        raise _Failed("the guest supervisor log does not report COMPLETED")
    if integrity.get("status") != "INCOMPLETE" or integrity.get("complete") is not False:
        raise _Failed("the report integrity endpoint did not report INCOMPLETE")
    if int((integrity.get("dropped_records") or {}).get("total") or 0) < FIX004_TEST_DROP:
        raise _Failed("the integrity document does not count the dropped records")
    if ((integrity.get("report") or {}).get("verdict")) != "INVALID":
        raise _Failed("the integrity document did not keep the INVALID report verdict")
    warning_codes = {
        item.get("code") for item in integrity.get("warnings", [])
    }
    if "DROPPED_RECORDS" not in warning_codes:
        raise _Failed("the integrity document has no DROPPED_RECORDS warning")
    receipt = {
        "case": FIX004_CASE,
        "session": evidence.session,
        "build_id": build_id,
        "source_revision": manifest["source_revision"],
        "run_id": run_id,
        "scenario": "fusion-delay",
        "mode": "protected",
        "test_knob": {"name": "RL_TEST_TELEMETRY_DROP", "value": FIX004_TEST_DROP},
        "state": view.get("state"),
        "verdict": view.get("verdict"),
        "reasons": list(view.get("reasons") or []),
        "verification": {
            "verdict": verification.get("verdict"),
            "codes": sorted(code for code in reason_codes if code),
            "metrics": verification.get("metrics"),
        },
        "report": {
            "path": (T04_RUNS / run_id / "report.json").as_posix(),
            "verdict": report.get("verdict"),
        },
        "events": {
            "path": raw_path.relative_to(evidence.root).as_posix(),
            "guest_path": guest_destination.relative_to(evidence.root).as_posix(),
            "bytes": len(raw),
            "count": len(events),
            "sha256": _sha256_file(raw_path),
            "dropped_total": dropped_total,
            "drop_notifications": len(drops),
            "drop_reasons": sorted(dropped_reasons),
            "sequence_missing_total": missing_total,
            "control_summary_dropped": control_dropped,
            "run_end_status": end.data.status.value,
            "cleanup_ok": bool(end.data.cleanup_ok),
        },
        "integrity": {
            "status": integrity.get("status"),
            "complete": integrity.get("complete"),
            "dropped_total": (integrity.get("dropped_records") or {}).get("total"),
            "sequence_gaps": (integrity.get("sequence") or {}).get("gap_count"),
            "warnings": sorted(code for code in warning_codes if code),
            "report_verdict": (integrity.get("report") or {}).get("verdict"),
        },
        "supervisor_log": {
            "path": log_destination.relative_to(evidence.root).as_posix(),
            "completed": True,
        },
        "result": "PASS",
        "utc": _utc(),
    }
    write_json(evidence.root / FIX004_RECEIPT, receipt)
    summary.update(
        result="PASS",
        run_id=run_id,
        events_count=len(events),
        dropped_total=dropped_total,
    )
    write_json(evidence.log_dir / f"integration-{FIX004_CASE}.json", summary)
    evidence.record(
        "FIX004",
        "integration-result",
        ["rl.py", "integration", "--case", FIX004_CASE],
        0,
        f"result=PASS\nrun_id={run_id}\ndropped={dropped_total}\n"
        f"verdict={view.get('verdict')}\nintegrity={integrity.get('status')}",
    )


# ---------------------------------------------------------------------------
# P1-07: observability overhead benchmark


_P1_07_RATE_METRICS = frozenset(
    {
        "control.deadline_miss_rate",
        "control.valid_output_rate",
    }
)
_P1_07_CROSS_CHECK_METRICS = (
    "control.latency_p50_us",
    "control.latency_p95_us",
    "control.latency_p99_us",
    "control.latency_max_us",
    "control.jitter_abs_p50_us",
    "control.jitter_abs_p95_us",
    "control.jitter_abs_p99_us",
    "control.deadline_miss_rate",
    "control.valid_output_rate",
    "control.expected_cycles",
    "control.completed_cycles",
    "control.skipped_cycles",
    "control.missing_cycles",
)
_P1_07_AGGREGATE_METRICS = (
    *_P1_07_CROSS_CHECK_METRICS,
    "telemetry.required_dropped",
)


def _p1_decimal(value: Any) -> Decimal | None:
    """Return one canonical decimal, or ``None`` for null/invalid values."""
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _p1_nearest_rank(ordered: list[int], percentile: int) -> int | None:
    """Return the nearest-rank percentile over an already sorted list."""
    if not ordered:
        return None
    index = -(-percentile * len(ordered) // 100) - 1
    return ordered[max(0, min(index, len(ordered) - 1))]


def _p1_cycle_rows(text: str, run_id: str) -> dict[str, dict[int, _CycleRow]]:
    """Parse the fixed T02 per-cycle rows emitted by the workload processes."""
    rows: dict[str, dict[int, _CycleRow]] = {
        service: {} for service in _CYCLE_SPECS
    }
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("T02 cycle "):
            continue
        match = _CYCLE_RE.fullmatch(line)
        if match is None:
            raise _Failed("P1-07 cycle line is malformed")
        if match["run_id"] != run_id:
            raise _Failed("P1-07 cycle line belongs to a different run")
        row = _cycle_row(match)
        expected = _CYCLE_SPECS[row.service][0]
        if row.index >= expected or row.index in rows[row.service]:
            raise _Failed("P1-07 cycle coverage is duplicated or out of range")
        _check_cycle_row(row)
        rows[row.service][row.index] = row
    return rows


def _p1_stdout_metrics(text: str, run_id: str) -> dict[str, Any]:
    """Compute window metrics from the control cycle rows in one stdout capture.

    The definitions match ``resiliencelab.metrics.compute_metrics``: the 2000 ms
    warmup removes the first 200 cycles at a 10 ms period; skipped or missing
    cycles count as deadline misses and supply no latency sample.
    """
    rows = _p1_cycle_rows(text, run_id)
    total = _CYCLE_SPECS["control"][0]
    if set(rows["control"]) != set(range(total)):
        raise _Failed("P1-07 control cycle rows are incomplete")
    first = 2_000_000 // _CYCLE_SPECS["control"][1]
    window = [rows["control"][index] for index in range(first, total)]
    completed = [row for row in window if row.state != "SKIP"]
    skipped = sum(row.state == "SKIP" for row in window)
    missing = len(window) - len(completed) - skipped
    late = sum(
        row.finish_us > row.release_us + _CONTROL_DEADLINE_US
        for row in completed
    )
    misses = skipped + missing + late
    expected = len(window)
    latencies = sorted(
        row.finish_us - row.release_us for row in completed
    )
    jitters = sorted(abs(row.start_us - row.release_us) for row in completed)
    deadline_rate = Decimal(misses) / Decimal(expected) if expected else None
    valid_rate = Decimal(len(completed)) / Decimal(expected) if expected else None
    return {
        "control.expected_cycles": expected,
        "control.completed_cycles": len(completed),
        "control.skipped_cycles": skipped,
        "control.missing_cycles": missing,
        "control.deadline_misses": misses,
        "control.deadline_miss_rate": host_metrics.decimal_text(deadline_rate),
        "control.valid_output_rate": host_metrics.decimal_text(valid_rate),
        "control.latency_p50_us": _p1_nearest_rank(latencies, 50),
        "control.latency_p95_us": _p1_nearest_rank(latencies, 95),
        "control.latency_p99_us": _p1_nearest_rank(latencies, 99),
        "control.latency_max_us": latencies[-1] if latencies else None,
        "control.jitter_abs_p50_us": _p1_nearest_rank(jitters, 50),
        "control.jitter_abs_p95_us": _p1_nearest_rank(jitters, 95),
        "control.jitter_abs_p99_us": _p1_nearest_rank(jitters, 99),
        "telemetry.required_dropped": None,
    }


def _p1_flatten_metrics(metrics: Any) -> dict[str, Any]:
    """Flatten the verifier's typed metrics into the benchmark's stable keys."""
    latency = metrics.latency
    jitter = metrics.start_jitter_abs_us
    return {
        "control.expected_cycles": metrics.expected_cycles,
        "control.completed_cycles": metrics.completed_cycles,
        "control.skipped_cycles": metrics.skipped_cycles,
        "control.missing_cycles": metrics.missing_cycles,
        "control.deadline_miss_rate": host_metrics.decimal_text(
            metrics.deadline_miss_rate
        ),
        "control.valid_output_rate": host_metrics.decimal_text(
            metrics.valid_output_rate
        ),
        "control.latency_p50_us": latency.p50_us,
        "control.latency_p95_us": latency.p95_us,
        "control.latency_p99_us": latency.p99_us,
        "control.latency_max_us": latency.max_us,
        "control.jitter_abs_p50_us": jitter[0],
        "control.jitter_abs_p95_us": jitter[1],
        "control.jitter_abs_p99_us": jitter[2],
        "telemetry.required_dropped": metrics.required_dropped,
    }


def _p1_event_metrics(raw: bytes, experiment: Any) -> tuple[dict[str, Any], Any]:
    """Parse one real NDJSON stream and recompute the verifier's metrics."""
    events = []
    for line in raw.splitlines():
        if not line:
            continue
        try:
            events.append(host_contracts.parse_event(line))
        except (host_contracts.ContractError, ValueError) as exc:
            raise _Failed("P1-07 event stream is not valid v1 NDJSON") from exc
    if not events:
        raise _Failed("P1-07 event stream is empty")
    try:
        metrics = host_metrics.compute_metrics(events, experiment)
    except host_metrics.MetricsError as exc:
        raise _Failed("P1-07 metrics could not be computed") from exc
    if not metrics.valid:
        detail = "; ".join(metrics.invalid_reasons[:3])
        raise _Failed(f"P1-07 metrics are invalid ({detail})")
    return _p1_flatten_metrics(metrics), metrics


def _p1_metric_equal(name: str, left: Any, right: Any) -> bool:
    """Compare one metric field using its canonical numeric meaning."""
    if left is None or right is None:
        return left is right or left == right
    if name in _P1_07_RATE_METRICS:
        first = _p1_decimal(left)
        second = _p1_decimal(right)
        return first is not None and second is not None and first == second
    try:
        return int(left) == int(right)
    except (TypeError, ValueError):
        return str(left) == str(right)


def _p1_cross_check(
    stdout_metrics: dict[str, Any], event_metrics: dict[str, Any]
) -> list[str]:
    """Return every field where stdout and event derivations disagree."""
    differences = []
    for name in _P1_07_CROSS_CHECK_METRICS:
        if not _p1_metric_equal(
            name, stdout_metrics.get(name), event_metrics.get(name)
        ):
            differences.append(
                f"{name}: stdout={stdout_metrics.get(name)!r} "
                f"events={event_metrics.get(name)!r}"
            )
    return differences


def _p1_stats(values: list[Any]) -> dict[str, Any]:
    """Return n, median, nearest-rank p95, min and max for one metric."""
    numbers = [decimal for value in values if (decimal := _p1_decimal(value)) is not None]
    if not numbers:
        return {"n": 0, "median": None, "p95": None, "min": None, "max": None}
    ordered = sorted(numbers)
    middle = len(ordered) // 2
    median = (
        ordered[middle]
        if len(ordered) % 2
        else (ordered[middle - 1] + ordered[middle]) / 2
    )
    p95 = ordered[
        max(0, min(-(-95 * len(ordered) // 100) - 1, len(ordered) - 1))
    ]
    return {
        "n": len(ordered),
        "median": host_metrics.decimal_text(median),
        "p95": host_metrics.decimal_text(p95),
        "min": host_metrics.decimal_text(ordered[0]),
        "max": host_metrics.decimal_text(ordered[-1]),
    }


def _p1_float_median(values: list[float]) -> float:
    """Return the arithmetic median of a non-empty float list."""
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _p1_bootstrap_difference(
    baseline: list[float],
    treatment: list[float],
    *,
    seed: int,
) -> dict[str, Any]:
    """Bootstrap the run-level median difference; zero inside noise is unknown."""
    if not baseline or not treatment:
        return {
            "n_baseline": len(baseline),
            "n_treatment": len(treatment),
            "median_difference": None,
            "ci95_low": None,
            "ci95_high": None,
            "distinguishable": False,
            "note": "not distinguishable: no complete samples",
        }
    rng = random.Random(seed)
    differences = []
    for _ in range(P1_07_BOOTSTRAP_ITERATIONS):
        left = [
            baseline[rng.randrange(len(baseline))] for _ in range(len(baseline))
        ]
        right = [
            treatment[rng.randrange(len(treatment))]
            for _ in range(len(treatment))
        ]
        differences.append(
            _p1_float_median(right) - _p1_float_median(left)
        )
    ordered = sorted(differences)
    low = ordered[int(0.025 * len(ordered))]
    high = ordered[max(0, int(0.975 * len(ordered)) - 1)]
    distinguishable = low > 0.0 or high < 0.0
    if not distinguishable:
        note = (
            "not distinguishable inside run-to-run noise "
            "(95% bootstrap CI includes 0)"
        )
    elif low > 0.0:
        note = (
            "distinguishable higher treatment median on this VM sample; "
            "not a hard real-time guarantee"
        )
    else:
        note = (
            "distinguishable lower treatment median on this VM sample; "
            "not a hard real-time guarantee"
        )
    return {
        "n_baseline": len(baseline),
        "n_treatment": len(treatment),
        "median_difference": round(_p1_float_median(treatment) - _p1_float_median(baseline), 6),
        "ci95_low": round(low, 6),
        "ci95_high": round(high, 6),
        "distinguishable": distinguishable,
        "note": note,
    }


class _P1SSEConsumer(threading.Thread):
    """One real dashboard SSE subscription with bounded counters."""

    def __init__(self, url: str, index: int) -> None:
        super().__init__(daemon=True, name=f"p1-07-sse-{index}")
        self.url = url
        self.index = index
        self.status: int | None = None
        self.events = 0
        self.end_seen = False
        self.error: str | None = None
        self.attached_ms: int | None = None
        self.finished_ms: int | None = None

    def run(self) -> None:
        import httpx

        started = time.monotonic()
        try:
            with httpx.Client(timeout=None) as client:
                with client.stream("GET", self.url) as response:
                    self.status = response.status_code
                    if response.status_code != 200:
                        self.error = f"HTTP_{response.status_code}"
                        return
                    self.attached_ms = round(
                        (time.monotonic() - started) * 1000
                    )
                    for line in response.iter_lines():
                        if line.startswith("event: run_event"):
                            self.events += 1
                        elif line.startswith("event: end"):
                            self.end_seen = True
                            break
        except Exception as exc:  # noqa: BLE001 - consumer keeps its own record
            self.error = type(exc).__name__
        finally:
            self.finished_ms = round((time.monotonic() - started) * 1000)

    def to_dict(self) -> dict[str, Any]:
        """Return the bounded per-client view without the URL."""
        return {
            "index": self.index,
            "status": self.status,
            "events": self.events,
            "end_seen": self.end_seen,
            "error": self.error,
            "attached_ms": self.attached_ms,
            "finished_ms": self.finished_ms,
        }


def _p1_record_base(round_index: int, position: int, config: str) -> dict[str, Any]:
    """Return one empty run record that runners fill incrementally."""
    return {
        "round": round_index + 1,
        "position": position + 1,
        "config": config,
        "run_id": None,
        "utc": _utc(),
        "wall_s": None,
        "metrics": None,
        "event": None,
        "telemetry": None,
        "verification": None,
        "stream": None,
        "api": None,
        "cross_check": None,
        "result": "FAIL",
        "problems": [],
    }


def _p1_run_local_off(
    evidence: Evidence,
    spec: LiveTargetSpec,
    record: dict[str, Any],
) -> dict[str, Any]:
    """Run the fixed T02 baseline preset: the compiled telemetry-off path."""
    run_id = str(uuid4())
    record["run_id"] = run_id
    command = (
        f"cd {_sh_quote(spec.release)} && exec ./rl-supervisor "
        f"--preset baseline --run-id {_sh_quote(run_id)}"
    )
    started = time.monotonic()
    run = _run_remote(
        evidence,
        spec.target,
        command,
        stage="P1-07",
        label=f"p1-07-off-r{record['round']}",
        release=spec.release,
        timeout=P1_07_TIMEOUT_S,
    )
    record["wall_s"] = round(time.monotonic() - started, 3)
    _require_remote_run(run, "P1-07 telemetry-off run")
    parsed = parse_t02_evidence(run.stdout, run_id)
    metrics = _p1_stdout_metrics(run.stdout, run_id)
    record["metrics"] = metrics
    record["telemetry"] = {
        "active": False,
        "path": "preset baseline (T02 mode 0; telemetry and notices unused)",
        "event_stream": False,
    }
    record["verification"] = {
        "kind": "T02 stdout marker and per-cycle rows",
        "marker": parsed["marker"],
        "cycle_counts": parsed["cycles"]["counts"],
        "timing": parsed["cycles"]["timing"],
    }
    record["result"] = "PASS"
    return record


def _p1_run_local_events(
    evidence: Evidence,
    spec: LiveTargetSpec,
    experiment: Any,
    record: dict[str, Any],
) -> dict[str, Any]:
    """Run baseline-events directly over SSH with no stream consumer."""
    run_id = str(uuid4())
    record["run_id"] = run_id
    started = time.monotonic()
    run = _run_remote(
        evidence,
        spec.target,
        _t04_command(spec.release, "baseline-events", "protected", run_id),
        stage="P1-07",
        label=f"p1-07-on-r{record['round']}",
        release=spec.release,
        timeout=P1_07_TIMEOUT_S,
    )
    record["wall_s"] = round(time.monotonic() - started, 3)
    _require_remote_run(run, "P1-07 telemetry-on run")
    marker = _check_t04_marker(run.stdout, run_id, "protected")
    destination = _download_t04_events(
        evidence,
        spec.target,
        spec.release,
        run_id,
        spec.scp_mode,
        label=f"p1-07-on-download-r{record['round']}",
    )
    raw = destination.read_bytes()
    if (
        len(raw) != marker["bytes"]
        or raw.count(b"\n") != marker["events"]
        or _sha256_file(destination) != marker["sha256"]
    ):
        raise _Failed("P1-07 downloaded events do not match the terminal marker")
    verification = verify_t04_evidence(raw, experiment, "protected")
    if verification.verdict is not host_contracts.Verdict.PASS:
        codes = ",".join(reason.code for reason in verification.reasons)
        raise _Failed(f"P1-07 independent verdict is {verification.verdict.value} ({codes})")
    metrics, _computed = _p1_event_metrics(raw, experiment)
    stdout_metrics = _p1_stdout_metrics(run.stdout, run_id)
    differences = _p1_cross_check(stdout_metrics, metrics)
    if differences:
        raise _Failed("P1-07 stdout and event metrics disagree")
    record["metrics"] = metrics
    record["event"] = {
        "path": destination.relative_to(evidence.root).as_posix(),
        "count": marker["events"],
        "bytes": marker["bytes"],
        "sha256": marker["sha256"],
        "required_dropped": metrics["telemetry.required_dropped"],
    }
    record["telemetry"] = {
        "active": True,
        "path": "preset baseline-events (v1 collector and workload telemetry)",
        "event_stream": True,
    }
    record["verification"] = {
        "kind": "independent verifier on downloaded guest NDJSON",
        "verdict": verification.verdict.value,
        "cycles": {
            "completed": verification.completed_cycles,
            "skipped": verification.skipped_cycles,
            "expected": verification.expected_cycles,
        },
        "assertions": [item.__dict__ for item in verification.assertions],
    }
    record["cross_check"] = {
        "stdout_vs_events": "identical",
        "differences": [],
        "stdout_metrics": stdout_metrics,
    }
    record["config_hash"] = host_contracts.config_hash(experiment)
    record["result"] = "PASS"
    return record


def _p1_run_gateway(
    evidence: Evidence,
    spec: LiveTargetSpec,
    experiment: Any,
    record: dict[str, Any],
) -> dict[str, Any]:
    """Run through rl-gateway while a real stream consumer polls every event."""
    run_id = str(uuid4())
    record["run_id"] = run_id
    token = secrets.token_hex(32)
    session = open_live_gateway(evidence, spec, token, stage="P1-07")
    terminal = False
    started = time.monotonic()
    try:
        hello = session.client.hello
        ack = session.client.start_run(run_id, experiment)
        if ack.status in host_contracts.TERMINAL_STATES:
            raise _Failed("P1-07 gateway ended the run during START_RUN")
        stream = host_gateway.GatewayEventStream(
            session.client, run_id, limit=200
        )
        stream.poll_until_terminal(timeout_s=P1_07_TIMEOUT_S)
        terminal = True
        record["wall_s"] = round(time.monotonic() - started, 3)
        record["stream"] = {
            "transport": "ssh-tcp-forward",
            "gateway_session_id": hello.session_id if hello is not None else None,
            "batches": stream.batches,
            "events_consumed": stream.events_seen,
            "duplicates": stream.duplicates,
            "invalid": stream.invalid,
            "invalid_reason": stream.invalid_reason,
            "cursor_bytes": stream.cursor,
        }
        if stream.status is not host_contracts.RunState.COMPLETED:
            raise _Failed(
                f"P1-07 gateway run ended {getattr(stream.status, 'value', stream.status)}"
            )
        if stream.invalid:
            raise _Failed("P1-07 gateway stream reported a sequence gap")
    finally:
        if not terminal:
            try:
                session.client.stop_run(run_id, retry=False)
            except host_gateway.GatewayError:
                pass
        session.close()
    destination = download_live_events(
        evidence,
        spec,
        run_id,
        evidence.root / T04_RUNS / run_id / "events.ndjson",
        stage="P1-07",
    )
    raw = destination.read_bytes()
    verification = verify_t04_evidence(raw, experiment, "protected")
    if verification.verdict is not host_contracts.Verdict.PASS:
        codes = ",".join(reason.code for reason in verification.reasons)
        raise _Failed(f"P1-07 independent verdict is {verification.verdict.value} ({codes})")
    metrics, _computed = _p1_event_metrics(raw, experiment)
    log_destination = evidence.root / T04_RUNS / run_id / "supervisor.log"
    _fix008_download_supervisor(
        evidence, spec, run_id, log_destination, stage="P1-07"
    )
    stdout_metrics = _p1_stdout_metrics(
        log_destination.read_text(encoding="utf-8", errors="replace"), run_id
    )
    differences = _p1_cross_check(stdout_metrics, metrics)
    if differences:
        raise _Failed("P1-07 supervisor-log and event metrics disagree")
    record["metrics"] = metrics
    record["event"] = {
        "path": destination.relative_to(evidence.root).as_posix(),
        "count": verification.event_count,
        "bytes": verification.bytes_read,
        "sha256": verification.events_sha256,
        "required_dropped": metrics["telemetry.required_dropped"],
    }
    record["telemetry"] = {
        "active": True,
        "path": "gateway-mapped baseline-events preset",
        "event_stream": True,
    }
    record["verification"] = {
        "kind": "independent verifier on downloaded guest NDJSON",
        "verdict": verification.verdict.value,
        "cycles": {
            "completed": verification.completed_cycles,
            "skipped": verification.skipped_cycles,
            "expected": verification.expected_cycles,
        },
        "assertions": [item.__dict__ for item in verification.assertions],
    }
    record["cross_check"] = {
        "stdout_vs_events": "identical",
        "differences": [],
        "supervisor_log": log_destination.relative_to(evidence.root).as_posix(),
    }
    record["config_hash"] = host_contracts.config_hash(experiment)
    record["result"] = "PASS"
    return record


def _p1_run_api(
    evidence: Evidence,
    spec: LiveTargetSpec,
    experiment: Any,
    record: dict[str, Any],
    client: Any,
    manager: Any,
    *,
    sse_clients: int,
) -> dict[str, Any]:
    """Run the frozen baseline scenario through the Host API and real SSE."""
    started = time.monotonic()
    created = client.post(
        "/api/v1/runs",
        json={"scenario_id": "baseline", "mode": "protected"},
    )
    if created.status_code != 202:
        raise _Failed(f"P1-07 POST /runs returned {created.status_code}")
    run_id = created.json()["run_id"]
    record["run_id"] = run_id
    prefix = f"/api/v1/runs/{run_id}"
    consumers = [
        _P1SSEConsumer(f"http://127.0.0.1:{client.base_url.port}{prefix}/stream", index)
        for index in range(sse_clients)
    ]
    for consumer in consumers:
        consumer.start()
    terminal = False
    try:
        deadline = time.monotonic() + P1_07_TIMEOUT_S
        view: dict[str, Any] = {}
        while True:
            view = client.get(prefix).json()
            if view.get("state") in {"COMPLETED", "ABORTED", "ERROR"}:
                terminal = True
                break
            if time.monotonic() >= deadline:
                raise _Failed("P1-07 API run did not reach a terminal state")
            time.sleep(P1_07_API_POLL_S)
        record["wall_s"] = round(time.monotonic() - started, 3)
        for consumer in consumers:
            consumer.join(timeout=30.0)
        sse = [consumer.to_dict() for consumer in consumers]
        record["api"] = {
            "post_status": created.status_code,
            "state": view.get("state"),
            "verdict": view.get("verdict"),
            "reasons": list(view.get("reasons") or []),
            "sse_clients": sse_clients,
            "sse": sse,
        }
        for consumer in consumers:
            if (
                consumer.status != 200
                or consumer.error is not None
                or consumer.events < 1
                or not consumer.end_seen
            ):
                raise _Failed("P1-07 SSE client did not consume the run")
        if view.get("state") != "COMPLETED" or view.get("verdict") != "PASS":
            raise _Failed(
                f"P1-07 API run ended {view.get('state')}/{view.get('verdict')}"
            )
    finally:
        if not terminal:
            try:
                manager.request_stop(run_id)
            except Exception:  # noqa: BLE001 - best-effort cancellation
                pass
    active_deadline = time.monotonic() + 5.0
    while manager._active is not None and time.monotonic() < active_deadline:
        time.sleep(0.02)
    if manager._active is not None:
        raise _Failed("P1-07 API manager kept an active run after terminal")

    run_dir = evidence.root / T04_RUNS / run_id
    try:
        metadata = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _Failed("P1-07 API run metadata is unavailable") from exc
    reasons = list(metadata.get("reasons") or [])
    if reasons:
        raise _Failed("P1-07 API run recorded reasons")
    if (
        metadata.get("state") != "COMPLETED"
        or metadata.get("verdict") != "PASS"
        or metadata.get("config_hash") != P1_07_BASELINE_HASH
    ):
        raise _Failed("P1-07 API metadata is not the completed frozen config")
    raw_path = run_dir / "events.raw.ndjson"
    if not raw_path.is_file():
        raise _Failed("P1-07 API run has no downloaded guest raw evidence")
    raw = raw_path.read_bytes()
    stream_path = run_dir / "events.ndjson"
    if not stream_path.is_file():
        raise _Failed("P1-07 API run has no final event stream")
    expected_sha = (metadata.get("events") or {}).get("sha256")
    if expected_sha != _sha256_file(stream_path):
        raise _Failed("P1-07 API final event stream hash does not match metadata")
    verification = verify_t04_evidence(raw, experiment, "protected")
    if verification.verdict is not host_contracts.Verdict.PASS:
        codes = ",".join(reason.code for reason in verification.reasons)
        raise _Failed(f"P1-07 independent verdict is {verification.verdict.value} ({codes})")
    metrics, _computed = _p1_event_metrics(raw, experiment)
    record["metrics"] = metrics
    record["event"] = {
        "path": raw_path.relative_to(evidence.root).as_posix(),
        "count": verification.event_count,
        "bytes": verification.bytes_read,
        "sha256": verification.events_sha256,
        "required_dropped": metrics["telemetry.required_dropped"],
    }
    record["telemetry"] = {
        "active": True,
        "path": "Host API -> gateway -> baseline-events preset",
        "event_stream": True,
    }
    record["verification"] = {
        "kind": "independent verifier on downloaded guest NDJSON",
        "verdict": verification.verdict.value,
        "cycles": {
            "completed": verification.completed_cycles,
            "skipped": verification.skipped_cycles,
            "expected": verification.expected_cycles,
        },
        "assertions": [item.__dict__ for item in verification.assertions],
    }
    record["config_hash"] = metadata.get("config_hash")
    record["result"] = "PASS"
    return record


def _p1_metric_float(value: Any) -> float | None:
    """Return a metric as float for resampling, or ``None``."""
    decimal = _p1_decimal(value)
    return float(decimal) if decimal is not None else None


def _p1_environment(evidence: Evidence, spec: LiveTargetSpec) -> dict[str, Any]:
    """Record the real guest identity plus the documented VM context."""
    environment: dict[str, Any] = {
        "guest_vm_context": (
            "VMware QNX 8.0.0 x86_64 guest, two CPUs and 2047 MB guest RAM "
            "(docs/environment.md E02); project-owned isolated VM"
        ),
        "host_platform": platform.platform(),
        "host_python": platform.python_version(),
        "host_cpu_count": os.cpu_count(),
        "build_id": spec.build_id,
        "source_revision": spec.source_revision,
        "guest_uname": None,
    }
    run = _run_remote(
        evidence,
        spec.target,
        "uname -a",
        stage="P1-07",
        label="p1-07-uname",
        release=spec.release,
        timeout=15,
    )
    if run.code == 0:
        lines = [line.strip() for line in run.stdout.splitlines() if line.strip()]
        environment["guest_uname"] = lines[0][:240] if lines else None
    return environment


def _p1_expected_guest_entries(runs: list[dict[str, Any]]) -> set[str]:
    """Return the guest run-directory entries the planned runs must create."""
    expected: set[str] = set()
    for run in runs:
        run_id = run.get("run_id")
        config = run.get("config")
        if not run_id or config == P1_07_CONFIG_OFF:
            continue
        expected.add(run_id)
        if config in {
            P1_07_CONFIG_GATEWAY,
            P1_07_CONFIG_API_0,
            P1_07_CONFIG_API_3,
        }:
            expected.add(f"{run_id}.supervisor.log")
    return expected


def _p1_aggregates(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-run metrics and wall time for every configuration."""
    aggregates: dict[str, Any] = {}
    for config in P1_07_CONFIGS:
        selected = [run for run in runs if run.get("config") == config]
        metric_values: dict[str, dict[str, Any]] = {}
        for name in _P1_07_AGGREGATE_METRICS:
            values = [
                (run.get("metrics") or {}).get(name)
                for run in selected
                if run.get("metrics")
            ]
            metric_values[name] = _p1_stats(values)
        aggregates[config] = {
            "runs_recorded": len(selected),
            "runs_passed": sum(run.get("result") == "PASS" for run in selected),
            "wall_s": _p1_stats([run.get("wall_s") for run in selected]),
            "metrics": metric_values,
        }
    return aggregates


def _p1_comparisons(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Return deterministic bootstrap comparisons for the three toggles."""
    comparisons: dict[str, Any] = {}
    for index, (label, baseline_config, treatment_config) in enumerate(
        P1_07_COMPARISONS
    ):
        baseline = [
            run
            for run in runs
            if run.get("config") == baseline_config
            and run.get("result") == "PASS"
            and run.get("metrics")
        ]
        treatment = [
            run
            for run in runs
            if run.get("config") == treatment_config
            and run.get("result") == "PASS"
            and run.get("metrics")
        ]
        metrics: dict[str, Any] = {}
        for name in P1_07_COMPARISON_METRICS:
            left = [
                value
                for run in baseline
                if (
                    value := _p1_metric_float(
                        (run.get("metrics") or {}).get(name)
                    )
                )
                is not None
            ]
            right = [
                value
                for run in treatment
                if (
                    value := _p1_metric_float(
                        (run.get("metrics") or {}).get(name)
                    )
                )
                is not None
            ]
            metrics[name] = _p1_bootstrap_difference(
                left, right, seed=P1_07_BOOTSTRAP_SEED + index
            )
        comparisons[label] = {
            "baseline_config": baseline_config,
            "treatment_config": treatment_config,
            "baseline_runs": len(baseline),
            "treatment_runs": len(treatment),
            "metrics": metrics,
        }
    return comparisons


def _p1_checks(
    runs: list[dict[str, Any]],
    rounds: int,
    *,
    delta: set[str],
    expected_delta: set[str],
    idle_ok: bool,
    space_after_ok: bool,
) -> dict[str, bool]:
    """Return every hard acceptance condition for the benchmark receipt."""
    event_runs = [
        run for run in runs if run.get("config") in P1_07_EVENT_CONFIGS
    ]
    api_runs = [
        run
        for run in runs
        if run.get("config") in {P1_07_CONFIG_API_0, P1_07_CONFIG_API_3}
    ]
    off_ids = {
        run.get("run_id")
        for run in runs
        if run.get("config") == P1_07_CONFIG_OFF
    }
    counts = {
        config: sum(run.get("config") == config for run in runs)
        for config in P1_07_CONFIGS
    }
    return {
        "planned_runs_recorded": len(runs) == rounds * len(P1_07_CONFIGS),
        "sample_count_per_config": all(
            count == rounds for count in counts.values()
        ),
        "all_runs_passed": all(run.get("result") == "PASS" for run in runs),
        "all_event_verifications_pass": all(
            (run.get("verification") or {}).get("verdict") == "PASS"
            for run in event_runs
        ),
        "all_stdout_event_cross_checks_identical": all(
            (run.get("cross_check") or {}).get("stdout_vs_events")
            == "identical"
            for run in event_runs
            if run.get("config") != P1_07_CONFIG_API_0
            and run.get("config") != P1_07_CONFIG_API_3
        ),
        "all_event_config_hashes_match": all(
            run.get("config_hash") == P1_07_BASELINE_HASH
            for run in event_runs
        ),
        "all_api_runs_completed": all(
            (run.get("api") or {}).get("state") == "COMPLETED"
            and (run.get("api") or {}).get("verdict") == "PASS"
            and not (run.get("api") or {}).get("reasons")
            for run in api_runs
        ),
        "telemetry_off_left_no_guest_run_directory": not (delta & off_ids),
        "guest_run_delta_exact": delta == expected_delta,
        "no_guest_evidence_removed": True,
        "guest_idle_after": idle_ok,
        "space_after_ok": space_after_ok,
    }


def _run_p1_overhead(
    evidence: Evidence,
    config: dict[str, str],
    manifest: dict[str, Any],
    summary: dict[str, Any],
    *,
    rounds: int = P1_07_ROUNDS,
    receipt_path: Path = P1_07_RECEIPT,
) -> None:
    """Run the serial, interleaved P1-07 observability overhead benchmark."""
    import httpx
    import uvicorn

    from resiliencelab import api as host_api
    from resiliencelab import orchestrator as host_orchestrator
    from resiliencelab.live import LiveBackend

    started_utc = _utc()
    build_id, files, build_path = _checked_build(evidence, manifest)
    summary.update(
        build_id=build_id,
        source_revision=manifest["source_revision"],
        build_manifest=(build_path / "manifest.json").relative_to(evidence.root).as_posix(),
        files=files,
    )
    experiment_path = evidence.root / P1_07_BASELINE_EXPERIMENT
    try:
        experiment = host_contracts.load_experiment_yaml(
            experiment_path.read_bytes()
        )
    except (OSError, host_contracts.ContractError):
        raise _Failed("P1-07 frozen baseline experiment is unavailable") from None
    if (
        experiment.name != "baseline"
        or host_contracts.config_hash(experiment) != P1_07_BASELINE_HASH
    ):
        raise _Failed("P1-07 baseline experiment is not the frozen config")
    spec = prepare_live_target(evidence, config, manifest)
    summary.update(
        deployment_receipt=spec.receipt,
        deployment_receipt_sha256=spec.receipt_sha256,
        remote_verify=spec.remote_verify,
        scp_mode=spec.scp_mode,
    )
    summary["space_before"] = require_live_space(
        evidence,
        spec.target,
        spec.release,
        stage="P1-07",
        required_kb=P1_07_REQUIRED_KB,
    )
    before_state = _fix008_remote_state(
        evidence, spec, label="p1-07-state-before", stage="P1-07"
    )
    if not (before_state["idle"] and not before_state["busy"]):
        try:
            before_state = _fix008_wait_idle(
                evidence,
                spec,
                prefix="p1-07-before",
                timeout=30.0,
                stage="P1-07",
            )
        except _Failed as exc:
            raise _Blocked(str(exc)) from None
    environment = _p1_environment(evidence, spec)

    plan = [
        (
            list(P1_07_CONFIGS)
            if index % 2 == 0
            else list(reversed(P1_07_CONFIGS))
        )
        for index in range(rounds)
    ]
    runs: list[dict[str, Any]] = []
    api_health: dict[str, Any] = {}
    manager: Any = None
    server: Any = None
    thread: threading.Thread | None = None
    client: Any = None
    try:
        backend = LiveBackend(spec, evidence, sys.modules[__name__])
        manager = host_orchestrator.RunManager(evidence.root, backend)
        port = _t06_free_port()
        app = host_api.create_app(manager=manager)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                log_level="warning",
                access_log=False,
            )
        )
        thread = threading.Thread(
            target=server.run, name="p1-07-api", daemon=True
        )
        thread.start()
        _t08_wait_api(port)
        client = httpx.Client(
            base_url=f"http://127.0.0.1:{port}", timeout=90.0
        )
        api_health = client.get("/api/v1/health").json()
        if api_health.get("data_mode") != "live":
            raise _Failed("P1-07 host API did not report data_mode=live")
        for round_index, order in enumerate(plan):
            for position, config_name in enumerate(order):
                record = _p1_record_base(round_index, position, config_name)
                try:
                    if config_name == P1_07_CONFIG_OFF:
                        _p1_run_local_off(evidence, spec, record)
                    elif config_name == P1_07_CONFIG_ON:
                        _p1_run_local_events(
                            evidence, spec, experiment, record
                        )
                    elif config_name == P1_07_CONFIG_GATEWAY:
                        _p1_run_gateway(
                            evidence, spec, experiment, record
                        )
                    elif config_name == P1_07_CONFIG_API_0:
                        _p1_run_api(
                            evidence,
                            spec,
                            experiment,
                            record,
                            client,
                            manager,
                            sse_clients=0,
                        )
                    elif config_name == P1_07_CONFIG_API_3:
                        _p1_run_api(
                            evidence,
                            spec,
                            experiment,
                            record,
                            client,
                            manager,
                            sse_clients=P1_07_SSE_CLIENTS,
                        )
                    else:
                        raise _Failed("P1-07 unknown configuration")
                except Exception as exc:  # noqa: BLE001 - retain the failed run
                    record["result"] = "FAIL"
                    record["problems"].append(
                        f"{type(exc).__name__}: {exc}"[:300]
                    )
                record["utc_finished"] = _utc()
                runs.append(record)
                print(
                    f"P1-07 {config_name} round {round_index + 1}/{rounds}: "
                    f"{record['result']}"
                    + (
                        f" p50={record['metrics']['control.latency_p50_us']}us"
                        if record.get("metrics")
                        else ""
                    ),
                    flush=True,
                )
    finally:
        if client is not None:
            client.close()
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=10)
        if manager is not None:
            manager.close()

    idle_error = None
    try:
        after_state = _fix008_wait_idle(
            evidence,
            spec,
            prefix="p1-07-after",
            timeout=30.0,
            stage="P1-07",
        )
    except _Failed as exc:
        after_state = None
        idle_error = str(exc)
    before_runs = set(before_state.get("runs") or [])
    after_runs = set(after_state.get("runs") or []) if after_state else set()
    delta = after_runs - before_runs
    removed = before_runs - after_runs
    expected_delta = _p1_expected_guest_entries(runs)
    try:
        space_after = _read_data_space(
            evidence,
            spec.target,
            spec.release,
            stage="P1-07",
            required_kb=T08_MIN_FREE_KB,
        ).to_dict()
    except LiveTargetError as exc:
        space_after = {"ok": False, "reason": str(exc)}
    checks = _p1_checks(
        runs,
        rounds,
        delta=delta,
        expected_delta=expected_delta,
        idle_ok=bool(after_state and after_state["idle"] and not after_state["busy"]),
        space_after_ok=bool(space_after.get("ok")),
    )
    checks["no_guest_evidence_removed"] = not removed
    result = "PASS" if all(checks.values()) else "FAIL"
    aggregates = _p1_aggregates(runs)
    comparisons = _p1_comparisons(runs)
    receipt = {
        "schema_version": 1,
        "task": "P1-07",
        "case": P1_07_CASE,
        "classification": "LIVE_QNX",
        "session": evidence.session,
        "started_utc": started_utc,
        "finished_utc": _utc(),
        "build_id": build_id,
        "source_revision": manifest["source_revision"],
        "deployment": {
            "receipt": spec.receipt,
            "receipt_sha256": spec.receipt_sha256,
            "remote_verify": spec.remote_verify,
            "scp_mode": spec.scp_mode,
        },
        "environment": environment,
        "protocol": {
            "rounds": rounds,
            "configs": list(P1_07_CONFIGS),
            "plan": plan,
            "interleaving": (
                "one run per configuration per round; forward order on even "
                "rounds and reverse order on odd rounds"
            ),
            "workload": {
                "experiment": P1_07_BASELINE_EXPERIMENT.as_posix(),
                "config_hash": P1_07_BASELINE_HASH,
                "duration_ms": 12000,
                "warmup_ms": 2000,
                "period_us": 10000,
                "deadline_us": 10000,
                "seed": 42,
                "mode": "protected for event paths; preset baseline (mode 0) "
                "for the compiled telemetry-off path",
            },
            "telemetry_toggle": {
                "off": "rl-supervisor --preset baseline (T02 mode 0; telemetry "
                "and supervisor notices unused)",
                "on": "RL_EXPERIMENT_MODE=1 rl-supervisor --preset "
                "baseline-events --mode protected",
                "confound": (
                    "The shipped baseline preset also leaves the protected-mode "
                    "heartbeat/notice plumbing inactive; the telemetry comparison "
                    "therefore measures the combined observability-enabled path, "
                    "not collector cost alone."
                ),
            },
            "metric_definitions": {
                "control.latency_*_us": "control cycle finish_us - release_us",
                "control.jitter_abs_*_us": "abs(control cycle start_us - release_us)",
                "control.deadline_miss_rate": "late finishes + skipped + missing "
                "window cycles / 1000 expected window cycles",
                "control.valid_output_rate": "completed normal/degraded window "
                "cycles / 1000 expected window cycles",
                "window": "2000 ms warmup removed; 1000 control cycles at 10 ms",
            },
            "statistics": {
                "per_run": "nearest-rank p50/p95/p99 over 1000 control cycles",
                "across_runs": "n, arithmetic median, nearest-rank p95 "
                "(equals max at n=8), min and max",
                "comparison": (
                    f"{P1_07_BOOTSTRAP_ITERATIONS}-iteration bootstrap over "
                    "run-level medians, 95% percentile CI, seed "
                    f"{P1_07_BOOTSTRAP_SEED}; not distinguishable when the CI "
                    "includes zero"
                ),
            },
            "api_server_running_during_all_configurations": True,
            "kernel_trace": "NOT_RUN",
        },
        "api_health": api_health,
        "guest_state": {
            "before_runs": len(before_runs),
            "before_idle": bool(before_state.get("idle")),
            "after_runs": len(after_runs) if after_state else None,
            "after_idle": bool(after_state and after_state["idle"]),
            "idle_error": idle_error,
            "delta": sorted(delta),
            "expected_delta": sorted(expected_delta),
            "missing_delta": sorted(expected_delta - delta),
            "unexpected_delta": sorted(delta - expected_delta),
            "removed": sorted(removed),
        },
        "space": {
            "before": summary["space_before"],
            "after": space_after,
        },
        "runs": runs,
        "aggregates": aggregates,
        "comparisons": comparisons,
        "checks": checks,
        "limitations": [
            "VM wall-clock and scheduler timing is not a hard real-time guarantee; "
            "differences inside run-to-run noise are reported as not distinguishable.",
            "The compiled telemetry-off path is the T02 baseline preset, which also "
            "leaves protected-mode heartbeat/notice plumbing inactive; the telemetry "
            "delta is not a collector-only measurement.",
            "N=8 runs per configuration; the across-run nearest-rank p95 equals the "
            "observed maximum at this sample size.",
            "Dashboard SSE consumers run on the same host as the runner and gateway; "
            "the measured metrics are guest control-loop metrics only.",
            "Kernel tracing was not available for this case and is NOT_RUN.",
        ],
        "result": result,
    }
    try:
        write_json(evidence.root / receipt_path, receipt)
    except OSError as exc:
        raise _Blocked("P1-07 receipt could not be written") from exc
    failed = sorted(name for name, value in checks.items() if not value)
    summary.update(
        result=result,
        exit_code=0 if result == "PASS" else 2,
        utc=_utc(),
        receipt=receipt_path.as_posix(),
        rounds=rounds,
        configs=list(P1_07_CONFIGS),
        aggregates={
            config_name: aggregate["metrics"]
            for config_name, aggregate in aggregates.items()
        },
        checks=checks,
    )
    write_json(evidence.log_dir / f"integration-{P1_07_CASE}.json", summary)
    code = 0 if result == "PASS" else 2
    evidence.record(
        "P1-07",
        "integration-result",
        ["rl.py", "integration", "--case", P1_07_CASE],
        code,
        f"result={result}\nbuild_id={build_id}\nrounds={rounds}\n"
        f"runs={len(runs)}\nreceipt={receipt_path.as_posix()}\n"
        f"failed_checks={','.join(failed) if failed else 'none'}",
    )
    if result != "PASS":
        raise _Failed(
            "P1-07 benchmark checks failed: "
            + ", ".join(failed)
        )


def _run_t06(
    evidence: Evidence,
    config: dict[str, str],
    manifest: dict[str, Any],
    summary: dict[str, Any],
) -> None:
    """Run the live T06 gateway slice against the deployed release."""
    build_id, files, build_path = _checked_build(evidence, manifest)
    if T06_GATEWAY not in files:
        raise _Blocked("verified build does not contain rl-gateway")
    summary.update(
        build_id=build_id,
        source_revision=manifest["source_revision"],
        build_manifest=(build_path / "manifest.json").relative_to(evidence.root).as_posix(),
        files=files,
    )
    configured_port = config.get("TARGET_GATEWAY_PORT")
    if configured_port not in (None, "", str(T06_GATEWAY_PORT)):
        raise _Blocked("TARGET_GATEWAY_PORT must remain 8765 for t06-gateway")

    experiment_path = evidence.root / T06_EXPERIMENT
    try:
        experiment = host_contracts.load_experiment_yaml(experiment_path.read_bytes())
    except (OSError, host_contracts.ContractError):
        raise _Failed("frozen fusion-crash experiment is unavailable")
    if (
        experiment.name != "fusion-crash"
        or host_contracts.config_hash(experiment) != T06_EXPERIMENT_HASH
    ):
        raise _Failed("fusion-crash experiment is not the frozen preset")
    summary["experiment"] = {
        "path": T06_EXPERIMENT.as_posix(),
        "config_hash": host_contracts.config_hash(experiment),
        "mode": experiment.run.mode.value,
    }

    deployed = _read_deployed(evidence)
    _validate_deployed_build(deployed, build_id, files)
    target = _audit(evidence, config)
    release = _validate_deployed_target(deployed, target, build_id, files)
    verify_mode, scp_mode = _verify_remote_hashes(
        evidence,
        target,
        release,
        build_id,
        files,
        label_prefix="integration",
        scp_mode=deployed["scp_mode"],
    )
    receipt_path = _receipt_path(evidence, build_id)
    summary.update(
        deployment_receipt=receipt_path.relative_to(evidence.root).as_posix(),
        deployment_receipt_sha256=_sha256_file(receipt_path),
        remote_verify=verify_mode,
        scp_mode=scp_mode,
    )
    summary["space"] = require_live_space(
        evidence, target, release, stage="T06", required_kb=T08_RUN_BUDGET_KB
    )

    token = secrets.token_hex(32)
    evidence.add_private(token)
    run_id = str(uuid4())
    summary["run_id"] = run_id
    requested_transport = os.environ.get("RL_T06_TRANSPORT", "tcp-forward").strip().lower()
    if requested_transport not in {"tcp-forward", "stdio"}:
        requested_transport = "tcp-forward"
    session: _T06Session | None = None
    fallback_reason: str | None = None
    try:
        if requested_transport == "stdio":
            fallback_reason = "forced-stdio"
            session = _t06_open_stdio(
                evidence, target, release, token, with_unauthorized=True, prefix="t06"
            )
        else:
            try:
                session = _t06_open_tcp(evidence, target, release, token)
            except _T06Fallback as exc:
                fallback_reason = str(exc)
                session = _t06_open_stdio(
                    evidence, target, release, token, with_unauthorized=True, prefix="t06"
                )
        summary["transport"] = {
            "requested": requested_transport,
            "selected": session.transport,
            "fallback_reason": fallback_reason,
            "local_port": session.local_port,
            "remote_port": T06_GATEWAY_PORT,
        }
        hello = session.client.hello
        if hello is None:
            raise _Failed("gateway session is not authenticated")
        summary["hello"] = {
            "client_id": session.client.client_id,
            "session_id": hello.session_id,
            "boot_id": hello.boot_id,
            "qnx_version": hello.qnx_version,
            "capabilities": list(hello.capabilities),
        }
        if session.unauthorized is None:
            raise _Failed("wrong-token rejection was not exercised")

        client = session.client
        if client.ping().type != "PONG":
            raise _Failed("gateway PING did not return PONG")

        start_request_id = str(uuid4())
        try:
            first = client.start_run(run_id, experiment, request_id=start_request_id)
        except host_gateway.GatewayError:
            summary["gateway_stderr"] = _t06_sanitize(
                session.client.stderr_tail(), target, release, token
            )
            summary["supervisor_log"] = _t06_capture_supervisor_log(
                evidence, target, release, run_id, scp_mode, token
            )
            raise
        if first.status in host_contracts.TERMINAL_STATES:
            raise _Failed("run became terminal immediately after START_RUN")
        replay = client.start_run(run_id, experiment, request_id=start_request_id)
        if replay != first:
            raise _Failed("replayed START_RUN did not return the cached ACK")
        duplicate = client.start_run(run_id, experiment)
        if duplicate.run_id != run_id or duplicate.status is not first.status:
            raise _Failed("duplicate START_RUN did not return the original run ACK")

        other_run = str(uuid4())
        try:
            client.start_run(other_run, experiment)
        except host_gateway.GatewayRemoteError as exc:
            if exc.code != "BUSY":
                raise _Failed(f"second START_RUN returned {exc.code}, expected BUSY") from None
        else:
            client.stop_run(other_run)
            raise _Failed("gateway accepted a second run while one was active")
        try:
            client.get_status(other_run)
        except host_gateway.GatewayRemoteError as exc:
            if exc.code != "NOT_FOUND":
                raise _Failed(f"rejected run is unexpectedly known: {exc.code}") from None
        else:
            raise _Failed("rejected second run is known to the gateway")

        status_running = client.get_status(run_id)
        if status_running.status in host_contracts.TERMINAL_STATES:
            raise _Failed("run became terminal before event polling")

        collected: list[host_contracts.Event] = []
        stream = host_gateway.GatewayEventStream(
            client, run_id, limit=200, on_event=collected.append
        )
        disconnect: dict[str, Any] | None = None
        deadline = time.monotonic() + T06_RUN_TIMEOUT_S
        while True:
            if time.monotonic() >= deadline:
                raise _Failed("run did not reach a terminal state in time")
            if disconnect is None and stream.cursor > 0 and not stream.terminal:
                hello_before = session.client.hello
                if hello_before is None:
                    raise _Failed("gateway session was lost before reconnect")
                disconnect = _t06_force_reconnect(
                    evidence, target, release, token, session, stream, hello_before
                )
                client = session.client
                continue
            batch = stream.poll_once()
            if batch.has_more:
                time.sleep(T06_POLL_S)
                continue
            status = client.get_status(run_id)
            stream.status = status.status
            if status.status in host_contracts.TERMINAL_STATES:
                break
            time.sleep(T06_POLL_S)
        if disconnect is None:
            raise _Failed("the forced disconnect scenario was not exercised")
        if stream.invalid:
            raise _Failed(f"gateway event stream is INVALID: {stream.invalid_reason}")
        if stream.duplicates != 0:
            raise _Failed("gateway replayed duplicate events")

        stop_first = client.stop_run(run_id)
        stop_second = client.stop_run(run_id)
        if not stop_first.ok or not stop_second.ok:
            raise _Failed("STOP_RUN after completion was not acknowledged")
        if stop_first.status is not stop_second.status:
            raise _Failed("repeated STOP_RUN changed the terminal status")

        destination = _download_t04_events(
            evidence, target, release, run_id, scp_mode, label="t06-download-events"
        )
        data = destination.read_bytes()
        digest = _sha256_file(destination)
        lines = [line for line in data.splitlines() if line]
        try:
            file_events = [host_contracts.parse_event(line) for line in lines]
        except host_contracts.ContractError:
            raise _Failed("downloaded guest events are not valid v1 events") from None
        if file_events != collected:
            raise _Failed("gateway event stream does not match the guest events file")
        if stream.cursor != len(data):
            raise _Failed("gateway cursor does not match the events file size")
        kinds = [event.kind for event in file_events]
        if kinds.count("RUN_START") != 1 or kinds.count("RUN_END") != 1:
            raise _Failed("expected exactly one RUN_START and one RUN_END event")
        verification = verify_t04_evidence(data, experiment, "protected")
        summary["events"] = {
            "path": destination.relative_to(evidence.root).as_posix(),
            "sha256": digest,
            "bytes": len(data),
            "count": len(file_events),
        }
        summary["verification"] = verification.to_dict()
        if verification.verdict is not host_contracts.Verdict.PASS:
            codes = ",".join(reason.code for reason in verification.reasons)
            raise _Failed(
                f"T06 verdict {verification.verdict.value}"
                + (f" ({codes})" if codes else "")
            )
        summary["protocol"] = {
            "ping": "PONG",
            "unauthorized": session.unauthorized,
            "start_status": first.status.value,
            "cached_replay": True,
            "duplicate_run_status": duplicate.status.value,
            "busy_rejected": "BUSY",
            "status_during_run": status_running.status.value,
            "terminal_status": status.status.value,
            "stop_first": stop_first.status.value,
            "stop_second": stop_second.status.value,
            "cursor": stream.cursor,
            "batches": stream.batches,
            "duplicates": stream.duplicates,
            "invalid": stream.invalid,
            "disconnect": disconnect,
        }

        print(
            f"T06 gateway result=PASS run_id={run_id} transport={session.transport} "
            f"events={len(file_events)} bytes={len(data)} events_sha256={digest}"
        )
        summary.update(result="PASS", exit_code=0, utc=_utc())
        write_json(evidence.log_dir / f"integration-{summary['case']}.json", summary)
        evidence.record(
            "T06",
            "integration-result",
            ["rl.py", "integration", "--case", T06_CASE],
            0,
            _t06_sanitize(
                f"result=PASS\nbuild_id={build_id}\nrun_id={run_id}\n"
                f"transport={session.transport}\nfallback_reason={fallback_reason}\n"
                f"events={len(file_events)}\nbytes={len(data)}\n"
                f"events_sha256={digest}\nverdict={verification.verdict.value}",
                target,
                release,
                token,
            ),
        )
    finally:
        if session is not None:
            session.close()
            server_code = (
                session.server.returncode if session.server is not None else None
            )
            tunnel_code = (
                session.tunnel.returncode if session.tunnel is not None else None
            )
            try:
                evidence.record(
                    "T06",
                    "gateway-cleanup",
                    ["close", "gateway-session"],
                    server_code,
                    _t06_sanitize(
                        f"closed=true\nserver_exit={server_code}\n"
                        f"tunnel_exit={tunnel_code}",
                        target,
                        release,
                        token,
                    ),
                )
            except OSError:
                print("T06 cleanup evidence could not be written", file=sys.stderr)


def _integration_failure(evidence: Evidence, payload: dict[str, Any], code: int, reason: str) -> None:
    """Persist a bounded failure record without printing target-private values."""
    case = payload["case"]
    payload.update(result=_smoke_label(code), exit_code=code, reason=reason, utc=_utc())
    try:
        write_json(evidence.log_dir / f"integration-{case}.json", payload)
    except OSError:
        print("integration: failure evidence could not be written", file=sys.stderr)
    _record_action(evidence, "integration", code, reason)


def integration(
    evidence: Evidence, config: dict[str, str], manifest: dict[str, Any], case: str
) -> int:
    """Run one fixed integration case and return its documented status.

    Args:
        evidence: Session evidence sink.
        config: Validated runner configuration.
        manifest: Parent-verified build manifest with ``build_id`` and ``files``.
        case: Fixed integration case name; ``t02-baseline``, ``t02-watchdog``,
            ``t03-contract``, ``t04-crash-protected``,
            ``t04-crash-unprotected``, ``t04-delay-protected``,
            ``t04-delay-unprotected``, ``t12-cpu-load-protected``,
            ``t12-cpu-load-unprotected``, ``t12-sensor-fault-protected``,
            ``t12-sensor-fault-unprotected``, ``t06-gateway``,
            ``fix003-watchdog-hostloss``, ``fix008-gateway-kill``,
            ``fix004-live-overflow``, ``t08-e2e``, or ``p1-07-overhead``.

    Returns:
        ``0`` on success, ``2`` on a verification failure, ``3`` when blocked,
        or ``64`` for an unsupported case.
    """
    runners = {
        T02_CASE: _run_t02_baseline,
        WATCHDOG_CASE: _run_t02_watchdog,
        T03_CASE: _run_t03_contract,
        T04_PROTECTED_CASE: lambda evidence, config, manifest, summary: _run_t04(
            evidence,
            config,
            manifest,
            summary,
            "fusion-crash",
            T04_EXPERIMENT,
            T04_PROTECTED_HASH,
            "protected",
        ),
        T04_UNPROTECTED_CASE: lambda evidence, config, manifest, summary: _run_t04(
            evidence,
            config,
            manifest,
            summary,
            "fusion-crash",
            T04_EXPERIMENT,
            T04_PROTECTED_HASH,
            "unprotected",
        ),
        T04_DELAY_PROTECTED_CASE: lambda evidence, config, manifest, summary: _run_t04(
            evidence,
            config,
            manifest,
            summary,
            "fusion-delay",
            T04_DELAY_EXPERIMENT,
            T04_DELAY_PROTECTED_HASH,
            "protected",
        ),
        T04_DELAY_UNPROTECTED_CASE: lambda evidence, config, manifest, summary: _run_t04(
            evidence,
            config,
            manifest,
            summary,
            "fusion-delay",
            T04_DELAY_EXPERIMENT,
            T04_DELAY_PROTECTED_HASH,
            "unprotected",
        ),
        T12_CPU_PROTECTED_CASE: lambda evidence, config, manifest, summary: _run_t04(
            evidence,
            config,
            manifest,
            summary,
            "cpu-load",
            T12_CPU_EXPERIMENT,
            T12_CPU_HASH,
            "protected",
        ),
        T12_CPU_UNPROTECTED_CASE: lambda evidence, config, manifest, summary: _run_t04(
            evidence,
            config,
            manifest,
            summary,
            "cpu-load",
            T12_CPU_EXPERIMENT,
            T12_CPU_HASH,
            "unprotected",
        ),
        T12_SENSOR_PROTECTED_CASE: lambda evidence, config, manifest, summary: _run_t04(
            evidence,
            config,
            manifest,
            summary,
            "sensor-fault",
            T12_SENSOR_EXPERIMENT,
            T12_SENSOR_HASH,
            "protected",
        ),
        T12_SENSOR_UNPROTECTED_CASE: lambda evidence, config, manifest, summary: _run_t04(
            evidence,
            config,
            manifest,
            summary,
            "sensor-fault",
            T12_SENSOR_EXPERIMENT,
            T12_SENSOR_HASH,
            "unprotected",
        ),
        T06_CASE: _run_t06,
        T08_E2E_CASE: _run_t08_e2e,
        FIX003_CASE: _run_fix003,
        FIX008_CASE: _run_fix008,
        FIX004_CASE: _run_fix004,
        P1_07_CASE: _run_p1_overhead,
    }
    runner = runners.get(case)
    if runner is None:
        print("integration: unsupported case", file=sys.stderr)
        return 64
    summary = {"case": case, "session": evidence.session}
    try:
        runner(evidence, config, manifest, summary)
    except _Blocked as exc:
        reason = str(exc)
        _integration_failure(evidence, summary, 3, reason)
        print(f"integration {case}: BLOCKED - {reason}", file=sys.stderr)
        return 3
    except _Failed as exc:
        reason = str(exc)
        _integration_failure(evidence, summary, 2, reason)
        print(f"integration {case}: FAIL - {reason}", file=sys.stderr)
        return 2
    except host_gateway.GatewayError as exc:
        reason = f"gateway protocol failure: {exc}"
        _integration_failure(evidence, summary, 2, reason)
        print(f"integration {case}: FAIL - {reason}", file=sys.stderr)
        return 2
    except OSError:
        reason = "local evidence or filesystem I/O failure"
        _integration_failure(evidence, summary, 3, reason)
        print(f"integration {case}: BLOCKED - {reason}", file=sys.stderr)
        return 3
    if case in EVENT_CASES:
        events = summary["events"]
        print(
            f"integration {case}: PASS (build {summary['build_id']}, "
            f"verdict=PASS, events={events['count']} bytes={events['bytes']})"
        )
        return 0
    if case == T03_CASE:
        marker = summary["contract"]["marker"]
        print(
            f"integration {case}: PASS (build {summary['build_id']}, "
            f"cases={marker['cases']} accepted={marker['accepted']} "
            f"rejected={marker['rejected']})"
        )
        return 0
    if case == T06_CASE:
        events = summary["events"]
        print(
            f"integration {case}: PASS (build {summary['build_id']}, "
            f"transport={summary['transport']['selected']}, "
            f"events={events['count']} bytes={events['bytes']})"
        )
        return 0
    if case == T08_E2E_CASE:
        print(
            f"integration {case}: PASS (build {summary['build_id']}, "
            f"live_cases={sum(1 for item in summary['cases'] if item['mode'] == 'live')}, "
            f"host_only_cases={sum(1 for item in summary['cases'] if item['mode'] == 'host_only')})"
        )
        return 0
    if case == FIX008_CASE:
        aggregate = summary["aggregate"]
        print(
            f"integration {case}: PASS (build {summary['build_id']}, "
            f"trials={aggregate['trials_recorded']} "
            f"PASS={aggregate['PASS']} FAIL={aggregate['FAIL']} "
            f"INVALID={aggregate['INVALID']} timeout={aggregate['timeout']})"
        )
        return 0
    if case == FIX003_CASE:
        trial_a = summary["trial_a"]
        trial_b = summary["trial_b"]
        marker = trial_b.get("marker") or {}
        print(
            f"integration {case}: PASS (build {summary['build_id']}, "
            f"run={trial_a.get('run_id')}, "
            f"host={trial_a.get('state')}/{trial_a.get('verdict')}, "
            f"independent={trial_a.get('verdict_independent')}, "
            f"watchdog_elapsed_ns={marker.get('elapsed_ns')}, reaped=3)"
        )
        return 0
    if case == FIX004_CASE:
        print(
            f"integration {case}: PASS (build {summary['build_id']}, "
            f"run={summary['run_id']} events={summary['events_count']} "
            f"dropped={summary['dropped_total']} verdict=INVALID)"
        )
        return 0
    if case == P1_07_CASE:
        aggregate = summary["aggregates"]
        telemetry = aggregate[P1_07_CONFIG_OFF]["control.latency_p50_us"]
        print(
            f"integration {case}: PASS (build {summary['build_id']}, "
            f"rounds={summary['rounds']}, runs={summary['rounds'] * len(P1_07_CONFIGS)}, "
            f"off_p50_median={telemetry['median']}us, "
            f"on_p50_median={aggregate[P1_07_CONFIG_ON]['control.latency_p50_us']['median']}us, "
            f"receipt={summary['receipt']})"
        )
        return 0
    if case == WATCHDOG_CASE:
        marker = summary["watchdog"]["marker"]
        print(
            f"integration {case}: PASS (build {summary['build_id']}, "
            f"elapsed_ns={marker['elapsed_ns']}, reaped=3, survivors=0)"
        )
        return 0
    if case == T02_CASE:
        marker = summary["baseline"]["marker"]
        print(
            f"integration {case}: PASS (build {summary['build_id']}, "
            f"completed={marker['completed']} skipped={marker['skipped']} "
            f"rpc_ok={marker['rpc_ok']} normal={marker['normal']} "
            f"degraded={marker['degraded']} misses={marker['misses']})"
        )
        return 0
    raise AssertionError(f"integration case {case!r} has no summary branch")


def deploy(evidence: Evidence, config: dict[str, str], manifest: dict[str, Any]) -> int:
    """Deploy one verified build to the authenticated target.

    Args:
        evidence: Session evidence sink.
        config: Validated runner configuration.
        manifest: Parent-verified build manifest with ``build_id`` and ``files``.

    Returns:
        ``0`` on success, ``2`` on a checked failure, or ``3`` when blocked.
    """
    try:
        build_id, files, base = _checked_build(evidence, manifest)
        target = _audit(evidence, config)
        release = target.release_dir(build_id)
        _require_deploy_space(evidence, target, base, release)
        _archive_previous_deploy(evidence)
        _create_release(evidence, target, release)
        scp_mode = _upload(evidence, target, base, release, target.scp_mode)
        _chmod_binaries(evidence, target, release)
        verify_mode, scp_mode = _verify_remote_hashes(
            evidence,
            target,
            release,
            build_id,
            files,
            label_prefix="deploy",
            scp_mode=scp_mode,
        )
        record = {
            "build_id": build_id,
            "files": files,
            "release_dir": release,
            "scp_mode": scp_mode,
            "remote_verify": verify_mode,
            "target": _target_record(target),
            "session": evidence.session,
            "utc": _utc(),
        }
        write_json(_receipt_path(evidence, build_id), record)
        write_json(evidence.root / DEPLOYED_PATH, record)
        evidence.record(
            STAGE,
            "deploy-result",
            ["rl.py", "target-deploy"],
            0,
            f"build_id={build_id}\nfiles={len(files)}\nscp_mode={scp_mode}\n"
            f"remote_verify={verify_mode}\nresult=PASS",
        )
        print(
            f"target-deploy: PASS (build {build_id}, {len(files)} files, "
            f"verify {verify_mode})"
        )
        return 0
    except _Blocked as exc:
        reason = str(exc)
        _record_action(evidence, "target-deploy", 3, reason)
        print(f"target-deploy: BLOCKED - {reason}", file=sys.stderr)
        return 3
    except _Failed as exc:
        reason = str(exc)
        _record_action(evidence, "target-deploy", 2, reason)
        print(f"target-deploy: FAIL - {reason}", file=sys.stderr)
        return 2
    except OSError:
        reason = "local evidence or filesystem I/O failure"
        _record_action(evidence, "target-deploy", 3, reason)
        print(f"target-deploy: BLOCKED - {reason}", file=sys.stderr)
        return 3


def smoke(evidence: Evidence, config: dict[str, str], manifest: dict[str, Any]) -> int:
    """Run the fixed P00-P07 probes against the authenticated deployment.

    Args:
        evidence: Session evidence sink.
        config: Validated runner configuration.
        manifest: Parent-verified build manifest with ``build_id`` and ``files``.

    Returns:
        ``0`` when every probe passes, ``2`` on a probe failure, or ``3`` when
        target identity, transport, or an external permission blocks the run.
    """
    probes = [_probe_entry(probe_id) for probe_id in _PROBE_IDS]
    by_id = {entry["id"]: entry for entry in probes}
    try:
        build_id, files, _base = _checked_build(evidence, manifest)
        deployed = _read_deployed(evidence)
        _validate_deployed_build(deployed, build_id, files)
        target = _audit(evidence, config)
        release = _validate_deployed_target(deployed, target, build_id, files)
        _verify_mode, _effective = _verify_remote_hashes(
            evidence,
            target,
            release,
            build_id,
            files,
            label_prefix="smoke",
            scp_mode=deployed["scp_mode"],
        )

        for probe_id, binary, arguments in _PROBES:
            entry = by_id[probe_id]
            run = _run_remote(
                evidence,
                target,
                _probe_command(release, binary, arguments),
                stage=probe_id,
                label="run",
                release=release,
            )
            entry["evidence"] = [run.path]
            entry["exit_code"] = run.code
            if run.timed_out or run.code is None:
                entry["result"] = "BLOCKED"
                entry["detail"] = "SSH transport failed; remaining probes not executed."
                break
            if run.code == 255:
                entry["result"] = "BLOCKED"
                entry["detail"] = "SSH transport failed; remaining probes not executed."
                break
            if run.code == 0:
                entry["result"] = "PASS"
                entry["detail"] = "probe completed"
            elif probe_id in _BLOCKED_PROBES and run.code == 3:
                entry["result"] = "BLOCKED"
                if probe_id == "P06":
                    entry["detail"] = "rt_priority=BLOCKED (probe reported EPERM/EACCES)"
                else:
                    entry["detail"] = (
                        "channel_permission=BLOCKED (probe reported EPERM/EACCES)"
                    )
            else:
                entry["result"] = "FAIL"
                entry["detail"] = "probe reported failure"
        return _finish_smoke(evidence, probes)
    except _Blocked as exc:
        return _finish_smoke(evidence, probes, forced=3, reason=str(exc))
    except _Failed as exc:
        return _finish_smoke(evidence, probes, forced=2, reason=str(exc))
    except OSError:
        return _finish_smoke(
            evidence,
            probes,
            forced=3,
            reason="local evidence or filesystem I/O failure",
        )


def _record_action(evidence: Evidence, action: str, code: int, detail: str) -> None:
    """Best-effort action summary evidence for a deploy failure."""
    try:
        evidence.record(
            STAGE,
            f"{action}-result",
            ["rl.py", action],
            code,
            f"result={_smoke_label(code)}\n{detail}",
        )
    except OSError:
        print(f"{action}: result evidence could not be written", file=sys.stderr)


__all__ = [
    "T02_CASE",
    "T03_CASE",
    "T04_CASES",
    "T04_PROTECTED_CASE",
    "T04_UNPROTECTED_CASE",
    "WATCHDOG_CASE",
    "FIX003_CASE",
    "deploy",
    "integration",
    "parse_t02_evidence",
    "smoke",
]
