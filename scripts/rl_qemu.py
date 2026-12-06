"""Build, boot and verify the separate QEMU QNX 8.0 target.

This module is intentionally independent of the VMware target in
``rl_target.py``.  It uses the SDK's own ``mkqnximage`` to build an x86_64 QEMU
image below the git-ignored ``tools/qemu-images`` directory, boots it with
QEMU user-mode networking bound to loopback, and records the first SSH host
key as an owner-approval item.  No SSH authentication is attempted until a
matching approval file exists.

The existing VMware receipt, VMX audit, alias configuration and deployment
paths are never modified by this module.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from rl_evidence import Evidence, write_json
from rl_target import (
    P1_07_BASELINE_HASH,
    T04_DELAY_EXPERIMENT,
    T04_DELAY_PROTECTED_HASH,
    T04_EXPERIMENT,
    T04_PROTECTED_HASH,
    T04_TIMEOUT_S,
    T08_RUN_BUDGET_KB,
    _Blocked,
    _BLOCKED_PROBES,
    _Failed,
    _PROBES,
    _PROBE_IDS,
    _Target,
    _t04_command,
    _check_t04_marker,
    _checked_build,
    _chmod_binaries,
    _create_release,
    _download_t04_events,
    _finish_smoke,
    _probe_command,
    _probe_entry,
    _require_deploy_space,
    _run_remote,
    _smoke_label,
    _sha256_file,
    _upload,
    _verify_remote_hashes,
    require_live_space,
)

_ROOT = Path(__file__).resolve().parent.parent
_HOST_ROOT = _ROOT / "host"
if str(_HOST_ROOT) not in sys.path:
    sys.path.insert(0, str(_HOST_ROOT))

from resiliencelab import contracts as host_contracts  # noqa: E402
from resiliencelab.evidence import verify_run as verify_t04_evidence  # noqa: E402
from resiliencelab import targets as host_targets  # noqa: E402

QEMU_DIR = Path("artifacts/qemu")
IMAGE_DIR = Path("tools/qemu-images/qnx800-x86_64")
IMAGE_OUTPUT = IMAGE_DIR / "output"
IMAGE_SHADOW = IMAGE_DIR / "local/misc_files/shadow"
QEMU_BIN = Path("tools/qemu/qemu-system-x86_64.exe")
BRINGUP_RECEIPT = Path("artifacts/baseline/p0-g3/qemu-bringup.json")
APPROVAL_PATH = QEMU_DIR / "host-key-approval.json"
CANDIDATE_PATH = QEMU_DIR / "approval/candidate-host-ed25519.txt"
PIN_PATH = QEMU_DIR / "qemu-known-hosts"
SSH_DIR = QEMU_DIR / "ssh"
SSH_KEY = SSH_DIR / "qemu-client_ed25519"
SSH_PUB = SSH_DIR / "qemu-client_ed25519.pub"
SSH_CONFIG = SSH_DIR / "config"
PID_PATH = QEMU_DIR / "qemu.pid"
QEMU_PIDFILE = QEMU_DIR / "qemu.pidfile"
BOOT_LOG = QEMU_DIR / "logs/qemu-serial.log"
QEMU_STDERR = QEMU_DIR / "logs/qemu-stderr.log"
BUILD_RECEIPT = QEMU_DIR / "image-build.json"
DEPLOYED_PATH = QEMU_DIR / "deployed.json"
RECEIPTS_PATH = QEMU_DIR / "receipts"
C02_PATH = QEMU_DIR / "qemu-c02.json"


@dataclass(frozen=True)
class _EventCase:
    """One frozen matrix row the QEMU runner executes and verifies."""

    case_id: str
    experiment: Path
    experiment_name: str
    config_hash: str
    preset: str
    mode: str
    receipt: Path


QEMU_EVENT_CASES = {
    "B01": _EventCase(
        "B01",
        Path("experiments/baseline.yaml"),
        "baseline",
        P1_07_BASELINE_HASH,
        "baseline-events",
        "protected",
        QEMU_DIR / "qemu-b01.json",
    ),
    "B02": _EventCase(
        "B02",
        Path("experiments/baseline.yaml"),
        "baseline",
        P1_07_BASELINE_HASH,
        "baseline-events",
        "unprotected",
        QEMU_DIR / "qemu-b02.json",
    ),
    "C01": _EventCase(
        "C01",
        T04_EXPERIMENT,
        "fusion-crash",
        T04_PROTECTED_HASH,
        "fusion-crash",
        "unprotected",
        QEMU_DIR / "qemu-c01.json",
    ),
    "C02": _EventCase(
        "C02",
        T04_EXPERIMENT,
        "fusion-crash",
        T04_PROTECTED_HASH,
        "fusion-crash",
        "protected",
        C02_PATH,
    ),
    "D01": _EventCase(
        "D01",
        T04_DELAY_EXPERIMENT,
        "fusion-delay",
        T04_DELAY_PROTECTED_HASH,
        "fusion-delay",
        "unprotected",
        QEMU_DIR / "qemu-d01.json",
    ),
    "D02": _EventCase(
        "D02",
        T04_DELAY_EXPERIMENT,
        "fusion-delay",
        T04_DELAY_PROTECTED_HASH,
        "fusion-delay",
        "protected",
        QEMU_DIR / "qemu-d02.json",
    ),
}

TARGET_ID = "qemu"
HOST = "127.0.0.1"
PORT = 2222
QMP_PORT = 4444
GATEWAY_PORT = 8767
USER = "rluser"
WORKDIR = "/data/home/rluser/resiliencelab"
ALIAS = "qemu-target"
SCP_MODE = "sftp"
RAM_MIB = 1024
# Extra MiB for the QEMU data partition beyond mkqnximage's initial size.
# 510 MiB extra targets about 512 MiB total /data (the previous 60 MiB extra
# produced 64,028 KiB total and hit the 4096 KiB admission guard).
DATA_SIZE_MIB = 510
# The frozen protected-crash preset needs a third guest CPU under TCG.  With
# two vCPUs the Fusion generation-2 teardown repeatedly loses the 150 ms
# heartbeat window; with three it completes.  RAM remains 1024 MiB.
VCPUS = 3
MAC = "52:54:00:52:4c:51"
HOSTNAME = "rl-qemu"
WHPX_PROBE_S = 20
TCG_READY_S = 150
BOOT_MARKER = b"Startup complete"
FINGERPRINT_RE = re.compile(r"SHA256:[A-Za-z0-9+/]{43}=?")
APPROVER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
KEY_LINE_RE = re.compile(
    r"^\[?[^\]\s]+\]?(?::[0-9]+)?\s+(ssh-ed25519)\s+([A-Za-z0-9+/=]+)\s*$"
)


def _path(relative: Path) -> Path:
    """Resolve one project-relative path without trusting the process cwd."""
    return _ROOT / relative


def _utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tool(name: str) -> str:
    found = shutil.which(name)
    if found is None and not name.lower().endswith(".exe"):
        found = shutil.which(name + ".exe")
    if found is None:
        raise _Blocked(f"required host tool is unavailable: {name}")
    return str(Path(found))


def _read_json(path: Path, label: str) -> dict[str, Any]:
    """Read one bounded local JSON object, failing closed."""
    try:
        if not path.is_file() or path.stat().st_size > 1_048_576:
            raise _Blocked(f"{label} is unavailable")
        data = json.loads(path.read_text(encoding="utf-8"))
    except _Blocked:
        raise
    except (OSError, UnicodeError, ValueError) as exc:
        raise _Blocked(f"{label} is unreadable") from exc
    if not isinstance(data, dict):
        raise _Blocked(f"{label} is not a JSON object")
    return data


def _image_receipt() -> dict[str, Any]:
    if not BRINGUP_RECEIPT.is_file() or not PIN_PATH.is_file():
        raise _Blocked("QEMU bring-up receipt and owner-approved pin are required")
    approval = _read_json(APPROVAL_PATH, "QEMU host-key approval")
    receipt = _read_json(BRINGUP_RECEIPT, "QEMU bring-up receipt")
    fingerprint = receipt.get("host_fingerprint")
    if not isinstance(fingerprint, str) or not FINGERPRINT_RE.fullmatch(fingerprint):
        raise _Blocked("QEMU bring-up receipt has no valid host fingerprint")
    if approval.get("approved") is not True:
        raise _Blocked("QEMU host key is not owner-approved; run qemu-pin first")
    if approval.get("fingerprint") != fingerprint:
        raise _Blocked("QEMU host-key approval does not match the bring-up receipt")
    descriptor = host_targets.qemu_descriptor_from_files(
        _path(BRINGUP_RECEIPT), _path(APPROVAL_PATH)
    )
    if not descriptor.enabled:
        raise _Blocked("QEMU descriptor is not enabled by recorded evidence")
    return receipt


def _target() -> _Target:
    receipt = _image_receipt()
    try:
        pin_fingerprint = _pin_fingerprint()
    except _Blocked:
        raise
    if pin_fingerprint != receipt["host_fingerprint"]:
        raise _Blocked("QEMU pin fingerprint does not match the bring-up receipt")
    return _Target(
        vmx=_path(IMAGE_OUTPUT / "disk-qemu"),
        ip=HOST,
        alias=ALIAS,
        user=USER,
        port=PORT,
        workdir=WORKDIR,
        fingerprint=receipt["host_fingerprint"],
        scp_mode=SCP_MODE,
        pin=_path(PIN_PATH),
        ssh=_tool("ssh"),
        scp=_tool("scp"),
        ssh_keygen=_tool("ssh-keygen"),
        ssh_config=_path(SSH_CONFIG),
        identity=_path(SSH_KEY),
    )


def _pin_fingerprint() -> str:
    """Return the SHA-256 fingerprint of the approved single-key pin file."""
    path = _path(PIN_PATH)
    if not path.is_file() or path.stat().st_size > 131_072:
        raise _Blocked("QEMU host-key pin is unavailable")
    run = subprocess.run(
        [_tool("ssh-keygen"), "-E", "sha256", "-lf", str(path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
        text=True,
    )
    if run.returncode != 0:
        raise _Blocked("QEMU host-key pin could not be inspected")
    entries: list[str] = []
    for line in run.stdout.splitlines():
        match = re.match(r"^256 (SHA256:[A-Za-z0-9+/=]+) .*\(ED25519\)$", line.strip())
        if match:
            entries.append(match.group(1))
    if len(entries) != 1 or not FINGERPRINT_RE.fullmatch(entries[0]):
        raise _Blocked("QEMU host-key pin must contain one Ed25519 key")
    return entries[0]


def _key_blob(text: str) -> tuple[str, str] | None:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if len(parts) >= 3 and parts[0].endswith(f":{PORT}") and parts[1] == "ssh-ed25519":
            return parts[1], parts[2]
        match = KEY_LINE_RE.match(stripped)
        if match:
            return match.group(1), match.group(2)
    return None


def _image_host_key() -> tuple[str, str]:
    """Read the image's pre-generated Ed25519 public key (not a secret)."""
    path = _path(IMAGE_DIR / "local/misc_files/ssh_host_ed25519_key.pub")
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        raise _Blocked("QEMU image host public key is unavailable") from exc
    parts = text.split()
    if len(parts) < 2 or parts[0] != "ssh-ed25519":
        raise _Blocked("QEMU image host public key is malformed")
    return parts[0], parts[1]


def _ensure_locked_shadow() -> None:
    """Give the non-root account a locked shadow entry for PAM account checks.

    The SDK writes ``NOPASSWORD`` and then deliberately omits that line from
    ``/data/var/etc/shadow``.  QNX ``pam_qnx.so`` reports ``PAM_USER_UNKNOWN``
    for an account with no shadow line, so sshd accepts the key and then drops
    the connection.  A locked entry keeps password login off while allowing
    account management and public-key login.  The SDK preserves this entry in
    ``local/misc_files/shadow`` on a rebuild.
    """
    path = _path(IMAGE_SHADOW)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    found = False
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        text = ""
    for line in text.splitlines():
        if line.startswith(f"{USER}:"):
            value = line.split(":", 1)[1].strip()
            if not value or value == "NOPASSWORD":
                continue
            found = True
        lines.append(line)
    if not found:
        lines.append(f"{USER}:!")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _ensure_ssh_material(evidence: Evidence) -> None:
    """Create the project-local client key and SDK image authorization snippet."""
    key = _path(SSH_KEY)
    pub = _path(SSH_PUB)
    ssh_dir = _path(SSH_DIR)
    ssh_dir.mkdir(parents=True, exist_ok=True)
    if not key.is_file():
        run = evidence.run(
            "QEMU",
            "ssh-keygen",
            [_tool("ssh-keygen"), "-q", "-t", "ed25519", "-N", "", "-C",
             "resiliencelab-qemu", "-f", str(key)],
            timeout=30,
            command=["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C",
                     "resiliencelab-qemu", "-f", "<project-private-key>"],
            sanitize=lambda stdout, stderr: (
                "<key generation output omitted>", "<key generation stderr omitted>"
            ),
        )
        if run.timed_out or run.code != 0 or not key.is_file():
            raise _Blocked("QEMU SSH client key could not be generated")
    if not pub.is_file():
        run = evidence.run(
            "QEMU",
            "ssh-key-public",
            [_tool("ssh-keygen"), "-y", "-f", str(key)],
            timeout=30,
            command=["ssh-keygen", "-y", "-f", "<project-private-key>"],
            sanitize=lambda stdout, stderr: ("<public key redacted>", "<stderr omitted>"),
        )
        if run.timed_out or run.code != 0 or not run.stdout.strip():
            raise _Blocked("QEMU SSH client public key is unavailable")
        pub.write_text(run.stdout.strip() + "\n", encoding="utf-8")
    try:
        os.chmod(key, 0o600)
    except OSError:
        pass
    _path(SSH_CONFIG).write_text("Host *\n  IdentitiesOnly yes\n", encoding="utf-8")

    image_local = _path(IMAGE_DIR / "local")
    (image_local / "misc_files").mkdir(parents=True, exist_ok=True)
    (image_local / "snippets").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(pub, image_local / "misc_files/rluser_ed25519.pub")
    (image_local / "snippets/data_files.custom").write_text(
        "[uid=1000 gid=1000 perms=600] "
        "home/rluser/.ssh/authorized_keys=local/misc_files/rluser_ed25519.pub\n",
        encoding="utf-8",
    )
    _ensure_locked_shadow()


def _image_is_current() -> bool:
    if not (IMAGE_DIR / "output/ifs.bin").is_file():
        return False
    if not (IMAGE_DIR / "output/disk-qemu").is_file():
        return False
    options = IMAGE_DIR / "output/options"
    try:
        text = options.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    required = (
        "OPT_TYPE='qemu'",
        "OPT_ARCH='x86_64'",
        "OPT_HOSTNAME='rl-qemu'",
        "OPT_USERS='rluser'",
        "OPT_CPU='3'",
        "OPT_RAM='1G'",
        f"OPT_DATA_SIZE='{DATA_SIZE_MIB}'",
    )
    if not all(item in text for item in required):
        return False
    try:
        embedded = (IMAGE_DIR / "local/misc_files/rluser_ed25519.pub").read_bytes()
        current = _path(SSH_PUB).read_bytes()
        snippet = (IMAGE_DIR / "local/snippets/data_files.custom").read_text(
            encoding="utf-8"
        )
        shadow = _path(IMAGE_SHADOW)
        build = _read_json(_path(BUILD_RECEIPT), "QEMU image build receipt")
    except (OSError, UnicodeError, _Blocked):
        return False
    return (
        embedded.strip() == current.strip()
        and "home/rluser/.ssh/authorized_keys" in snippet
        and build.get("exit_code") == 0
        and build.get("shadow_sha256") == _sha256_file(shadow)
    )


def _build_image(evidence: Evidence, config: dict[str, str]) -> dict[str, Any]:
    """Build the image with the SDK's own mkqnximage, if it is not current."""
    sdk = config.get("QNX_SDP_PATH", "")
    env_script = config.get("QNX_ENV_SCRIPT", "")
    if not sdk or not env_script:
        raise _Blocked("QNX SDK configuration is incomplete")
    if _image_is_current():
        run = evidence.record(
            "QEMU",
            "image-current",
            ["mkqnximage", "--options"],
            0,
            "existing image has the required QEMU type, arch, user and RAM options",
        )
        existing: dict[str, Any] = {}
        try:
            existing = _read_json(_path(BUILD_RECEIPT), "QEMU image build receipt")
        except _Blocked:
            existing = {}
        if existing.get("exit_code") == 0 and existing.get("reused") is False:
            existing["last_verified_utc"] = _utc()
            existing["last_verification_evidence"] = run
            write_json(_path(BUILD_RECEIPT), existing)
            return existing
        receipt = {
            "schema": 1,
            "utc": _utc(),
            "exit_code": 0,
            "reused": True,
            "sdk_tool": "mkqnximage",
            "options": {
                "type": "qemu",
                "arch": "x86_64",
                "cpu": VCPUS,
                "ram": "1G",
                "hostname": HOSTNAME,
                "user": USER,
                "sshd_pregen": True,
                "data_size_mib": DATA_SIZE_MIB,
            },
            "image_dir": IMAGE_DIR.as_posix(),
            "ifs_sha256": _sha256_file(_path(IMAGE_OUTPUT / "ifs.bin")),
            "disk_sha256": _sha256_file(_path(IMAGE_OUTPUT / "disk-qemu")),
            "shadow_sha256": _sha256_file(_path(IMAGE_SHADOW)),
            "evidence": run,
        }
        write_json(_path(BUILD_RECEIPT), receipt)
        return receipt

    if _read_pid() is not None:
        _stop_running()
    _path(IMAGE_DIR).mkdir(parents=True, exist_ok=True)
    # ``--clean`` regenerates files that are not options, including the
    # shadow file.  Remove the data disk as well so a changed shadow entry is
    # present on first boot rather than only in freshly generated templates.
    for stale in (_path(IMAGE_OUTPUT / "ifs.bin"), _path(IMAGE_OUTPUT / "disk-qemu")):
        try:
            stale.unlink()
        except OSError:
            pass
    # A generated CMD file keeps quoted SDK/image paths out of Python's
    # Windows argv quoting, which cmd.exe would otherwise receive literally.
    script = _path(QEMU_DIR / "build-image.cmd")
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        "@echo off\r\n"
        f'call "{env_script}" >nul 2>&1\r\n'
        "if errorlevel 1 exit /b 3\r\n"
        f'cd /d "{_path(IMAGE_DIR)}"\r\n'
        f"mkqnximage --type=qemu --arch=x86_64 --cpu={VCPUS} --ram=1G "
        f"--data-size={DATA_SIZE_MIB} "
        f"--hostname={HOSTNAME} --users={USER} --sshd-pregen=yes "
        "--noprompt --clean --build=all\r\n"
        "exit /b %errorlevel%\r\n",
        encoding="utf-8",
    )
    run = evidence.run(
        "QEMU",
        "image-build",
        [os.environ.get("ComSpec", "cmd.exe"), "/d", "/c", str(script)],
        cwd=_ROOT,
        timeout=900,
        command=["cmd", "/d", "/c", "artifacts/qemu/build-image.cmd"],
    )
    if run.timed_out:
        raise _Blocked("QEMU image build timed out")
    if run.code is None:
        raise _Blocked("QEMU image build did not report an exit status")
    if run.code != 0:
        raise _Failed(f"QEMU image build failed with exit {run.code}")
    receipt = {
        "schema": 1,
        "utc": _utc(),
        "exit_code": run.code,
        "reused": False,
        "sdk_tool": "mkqnximage",
        "options": {
            "type": "qemu",
            "arch": "x86_64",
            "cpu": VCPUS,
            "ram": "1G",
            "hostname": HOSTNAME,
            "user": USER,
            "sshd_pregen": True,
            "data_size_mib": DATA_SIZE_MIB,
        },
        "image_dir": IMAGE_DIR.as_posix(),
        "ifs_sha256": _sha256_file(_path(IMAGE_OUTPUT / "ifs.bin")),
        "disk_sha256": _sha256_file(_path(IMAGE_OUTPUT / "disk-qemu")),
        "shadow_sha256": _sha256_file(_path(IMAGE_SHADOW)),
        "evidence": run.path,
    }
    write_json(_path(BUILD_RECEIPT), receipt)
    return receipt


def _qemu_version() -> str:
    run = subprocess.run(
        [str(_path(QEMU_BIN)), "--version"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=10,
        check=False,
        text=True,
    )
    if run.returncode != 0:
        raise _Blocked("QEMU binary did not report a version")
    first = run.stdout.splitlines()[0].strip() if run.stdout.splitlines() else ""
    if not first.startswith("QEMU emulator version"):
        raise _Blocked("QEMU version output is not recognized")
    return first


def _process_command_line(pid: int) -> str:
    """Return a process command line through WMI, or an empty string."""
    command = (
        f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' "
        "-ErrorAction SilentlyContinue; if ($p) { $p.CommandLine }"
    )
    try:
        run = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return run.stdout.strip()


def _pid_is_ours(pid: int) -> bool:
    if pid <= 0:
        return False
    line = _process_command_line(pid)
    return (
        "qemu-system-x86_64" in line.casefold()
        and str(_path(IMAGE_OUTPUT / "ifs.bin")).casefold() in line.casefold()
    )


def _read_pid() -> int | None:
    try:
        data = json.loads(_path(PID_PATH).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    pid = data.get("pid") if isinstance(data, dict) else None
    return pid if isinstance(pid, int) and _pid_is_ours(pid) else None


def _port_open() -> bool:
    try:
        with socket.create_connection((HOST, PORT), 0.5):
            return True
    except OSError:
        return False


def _qmp(command: dict[str, Any] | None = None) -> dict[str, Any]:
    """Send one QMP command on a fresh connection, after capabilities.

    The regular monitor is disabled, so this loopback QMP socket is the only
    control channel.  Only the top-level ``quit`` command is used.
    """
    with socket.create_connection((HOST, QMP_PORT), 3) as sock:
        stream = sock.makefile("rwb", buffering=0)
        greeting = stream.readline()
        if not greeting:
            raise _Blocked("QEMU QMP did not greet")
        for item in ({"execute": "qmp_capabilities"}, command):
            if item is None:
                continue
            stream.write((json.dumps(item) + "\n").encode("utf-8"))
            while True:
                line = stream.readline()
                if not line:
                    raise _Blocked("QEMU QMP closed without a reply")
                reply = json.loads(line.decode("utf-8"))
                if not isinstance(reply, dict):
                    raise _Blocked("QEMU QMP reply is malformed")
                if "return" in reply or "error" in reply:
                    if "error" in reply:
                        raise _Blocked("QEMU QMP command failed")
                    break
        return reply


def _stop_running() -> bool:
    """Stop only the QEMU process recorded by this module."""
    pid = _read_pid()
    if pid is None:
        return False
    try:
        _qmp({"execute": "quit"})
    except (OSError, ValueError, _Blocked):
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if not _pid_is_ours(pid):
            break
        time.sleep(0.25)
    stopped = not _pid_is_ours(pid)
    if stopped:
        try:
            _path(PID_PATH).unlink()
        except OSError:
            pass
    return stopped


def _wait_for_boot(process: subprocess.Popen[bytes], timeout: int) -> float:
    started = time.monotonic()
    deadline = started + timeout
    boot = _path(BOOT_LOG)
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise _Failed(f"QEMU exited during boot with status {process.returncode}")
        try:
            marker = boot.read_bytes()
        except OSError:
            marker = b""
        if BOOT_MARKER in marker and _port_open():
            return time.monotonic() - started
        time.sleep(0.5)
    raise _Blocked("QEMU guest did not reach the SSH port before the timeout")


def _start(evidence: Evidence, accelerator: str) -> tuple[subprocess.Popen[bytes], float]:
    if _read_pid() is not None:
        raise _Blocked("a QEMU process recorded by this module is already running")
    logs = _path(QEMU_DIR / "logs")
    logs.mkdir(parents=True, exist_ok=True)
    for stale in (_path(BOOT_LOG), _path(QEMU_STDERR), _path(PID_PATH), _path(QEMU_PIDFILE)):
        try:
            stale.unlink()
        except OSError:
            pass
    cpu = "max"
    args = [
        str(_path(QEMU_BIN)),
        "-name", "resiliencelab-qemu",
        "-machine", f"accel={accelerator}",
        "-cpu", cpu,
        "-smp", str(VCPUS),
        "-m", str(RAM_MIB),
        "-kernel", str(_path(IMAGE_OUTPUT / "ifs.bin")),
        "-drive", f"file={_path(IMAGE_OUTPUT / 'disk-qemu')},if=ide,format=raw,id=drv0",
        "-netdev", f"user,id=net0,hostfwd=tcp:{HOST}:{PORT}-:22",
        "-device", f"virtio-net-pci,netdev=net0,mac={MAC}",
        "-display", "none",
        "-serial", f"file:{_path(BOOT_LOG)}",
        "-monitor", "none",
        "-qmp", f"tcp:{HOST}:{QMP_PORT},server,nowait",
        "-no-reboot",
        "-pidfile", str(_path(QEMU_PIDFILE)),
    ]
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    with _path(QEMU_STDERR).open("wb") as err:
        process = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=err,
            stderr=subprocess.STDOUT,
            creationflags=flags,
            close_fds=True,
        )
    _path(PID_PATH).write_text(
        json.dumps(
            {
                "pid": process.pid,
                "accelerator": accelerator,
                "qemu": str(_path(QEMU_BIN)),
                "image": str(_path(IMAGE_OUTPUT / "ifs.bin")),
                "started": _utc(),
            }
        ),
        encoding="utf-8",
    )
    evidence.record(
        "QEMU",
        f"boot-{accelerator}",
        ["qemu-system-x86_64", f"-machine accel={accelerator}", f"-m {RAM_MIB}"],
        None,
        f"pid={process.pid}\naccelerator={accelerator}\nnetwork=user hostfwd {HOST}:{PORT}->22\n"
        f"ram_mib={RAM_MIB}\nvcpus={VCPUS}",
    )
    return process, 0.0


def _wait_ready(process: subprocess.Popen[bytes], timeout: int) -> float:
    try:
        return _wait_for_boot(process, timeout)
    except (_Blocked, _Failed):
        try:
            _stop_running()
        except Exception:
            pass
        raise


def _boot_with_fallback(evidence: Evidence) -> dict[str, Any]:
    attempts: list[dict[str, Any]] = []
    for accelerator, timeout in (("whpx", WHPX_PROBE_S), ("tcg", TCG_READY_S)):
        try:
            process, _ = _start(evidence, accelerator)
            elapsed = _wait_ready(process, timeout)
            attempts.append(
                {"accelerator": accelerator, "result": "PASS", "elapsed_s": round(elapsed, 3)}
            )
            return {
                "accelerator": accelerator,
                "attempts": attempts,
                "elapsed_s": round(elapsed, 3),
                "pid": process.pid,
            }
        except (_Blocked, _Failed) as exc:
            stderr = ""
            try:
                stderr = _path(QEMU_STDERR).read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
            excerpt = " ".join(stderr.split())
            for private, label in ((str(_ROOT), "<project>"), (str(Path.home()), "<home>")):
                if private:
                    excerpt = excerpt.replace(private, label)
            excerpt = excerpt[:240]
            attempts.append(
                {
                    "accelerator": accelerator,
                    "result": "FAIL",
                    "reason": str(exc),
                    "stderr_excerpt": excerpt,
                }
            )
    raise _Blocked("QEMU could not boot with whpx or tcg")


def _banner(timeout: int = 45) -> str:
    """Read the plaintext SSH banner from the loopback forward, without auth."""
    deadline = time.monotonic() + timeout
    last = "no connection"
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((HOST, PORT), 3) as sock:
                sock.settimeout(5)
                data = sock.recv(256)
            line = data.split(b"\r\n", 1)[0].split(b"\n", 1)[0].decode(
                "ascii", "replace"
            )
            if line.startswith("SSH-2.0-"):
                return line[:80]
            last = "non-SSH banner"
        except OSError as exc:
            last = type(exc).__name__
        time.sleep(0.5)
    raise _Blocked(f"QEMU forwarded SSH banner could not be read ({last})")


def _candidate_from_image(evidence: Evidence) -> tuple[str, str, str, str]:
    """Record the image's pre-generated host key as the approval candidate.

    The SDK generated this Ed25519 key into the image before boot.  It is not a
    trust-on-first-use observation: the candidate is derived from the built
    image, the key blob is verified inside the data partition, and only the
    live plaintext SSH banner is used to show sshd is running.
    """
    key_type, blob = _image_host_key()
    if key_type != "ssh-ed25519":
        raise _Blocked("QEMU image host key is not Ed25519")
    private_key = _path(IMAGE_DIR / "local/misc_files/ssh_host_ed25519_key")
    if not private_key.is_file():
        raise _Blocked("QEMU image private host key is unavailable")
    pub_run = subprocess.run(
        [_tool("ssh-keygen"), "-y", "-f", str(private_key)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
        text=True,
    )
    derived = pub_run.stdout.split()
    if pub_run.returncode != 0 or len(derived) < 2 or derived[1] != blob:
        raise _Failed("QEMU image host private key does not match the public candidate")
    data_build = _path(IMAGE_OUTPUT / "build/data.build")
    try:
        build_text = data_build.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise _Blocked("QEMU image data build description is unavailable") from exc
    if "var/ssh/ssh_host_ed25519_key=local/misc_files/ssh_host_ed25519_key" not in build_text:
        raise _Failed("QEMU image does not include the pre-generated host private key")
    candidate = _path(CANDIDATE_PATH)
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.write_text(f"[{HOST}]:{PORT} ssh-ed25519 {blob}\n", encoding="utf-8")
    fingerprint_run = evidence.run(
        "QEMU",
        "host-key-fingerprint",
        [_tool("ssh-keygen"), "-E", "sha256", "-lf", str(candidate)],
        timeout=30,
        command=["ssh-keygen", "-E", "sha256", "-lf", "<qemu-candidate-host-key>"],
        sanitize=lambda stdout, stderr: (
            stdout.replace(f"[{HOST}]:{PORT}", "<qemu-loopback>").strip(),
            "<ssh-keygen stderr omitted>",
        ),
    )
    if fingerprint_run.timed_out or fingerprint_run.code != 0:
        raise _Blocked("QEMU host-key fingerprint could not be computed")
    match = re.search(r"(SHA256:[A-Za-z0-9+/=]+)", fingerprint_run.stdout)
    if match is None or not FINGERPRINT_RE.fullmatch(match.group(1)):
        raise _Blocked("QEMU host-key fingerprint is malformed")
    banner = _banner()
    evidence.record(
        "QEMU",
        "ssh-banner",
        ["tcp", f"{HOST}:{PORT}", "read banner"],
        0,
        f"banner={banner}\nhost_key_candidate=image_pregenerated_ed25519\n"
        "host_key_private_matches_public=true\nhost_key_in_data_build=true",
    )
    return key_type, blob, match.group(1), banner


def _verify_pin_record(evidence: Evidence, target: _Target) -> None:
    """Recompute the approved pin and record the strict-pin transport mode."""
    if _pin_fingerprint() != target.fingerprint:
        raise _Blocked("QEMU approved pin does not match the bring-up receipt")
    evidence.record(
        "QEMU",
        "pin-check",
        ["ssh-keygen", "-E", "sha256", "-lf", "<qemu-approved-pin>"],
        0,
        "pin_entries=1\nkey_type=ed25519\nfingerprint=matched\n"
        "transport=StrictHostKeyChecking=yes",
    )


def _require_helper(name: str) -> None:
    _tool(name)


def bringup(evidence: Evidence, config: dict[str, str]) -> int:
    """Build and boot, then authenticate if the owner-approved pin exists.

    The approved flow leaves the guest running for qemu-deploy, qemu-smoke and
    qemu-c02; qemu-stop is the explicit shutdown.  Without an approval the
    guest is stopped and the candidate is reported as an owner action item.
    """
    try:
        _require_helper("ssh")
        _require_helper("scp")
        _require_helper("ssh-keygen")
        if not _path(QEMU_BIN).is_file():
            raise _Blocked("QEMU binary is unavailable under tools/qemu")
        _ensure_ssh_material(evidence)
        if _read_pid() is not None:
            _stop_running()
        build = _build_image(evidence, config)
        version = _qemu_version()
        boot = _boot_with_fallback(evidence)
        _key_type, _blob, fingerprint, banner = _candidate_from_image(evidence)
        approval: dict[str, Any] = {}
        try:
            approval = _read_json(_path(APPROVAL_PATH), "QEMU host-key approval")
        except _Blocked:
            approval = {}
        approved = approval.get("approved") is True and approval.get("fingerprint") == fingerprint
        if approved and _path(PIN_PATH).is_file():
            try:
                approved = _pin_fingerprint() == fingerprint
            except _Blocked:
                approved = False
        else:
            approved = False
        previous: dict[str, Any] = {}
        try:
            previous = _read_json(_path(BRINGUP_RECEIPT), "previous QEMU receipt")
        except _Blocked:
            previous = {}
        same_image = (
            previous.get("host_fingerprint") == fingerprint
            and previous.get("image", {}).get("ifs_sha256") == build.get("ifs_sha256")
        )
        carried = {
            key: bool(previous.get(key)) if same_image else False
            for key in ("deployed", "smoke", "c02")
        }
        receipt: dict[str, Any] = {
            "schema": 1,
            "utc": _utc(),
            "target": TARGET_ID,
            "kind": "qemu_qnx",
            "arch": "x86_64",
            "qnx_version": "8.0.0",
            "ip": HOST,
            "alias": ALIAS,
            "user": USER,
            "port": PORT,
            "workdir": WORKDIR,
            "scp_mode": SCP_MODE,
            "host_fingerprint": fingerprint,
            "host_key_candidate": True,
            "host_key_approved": approved,
            "image_built": True,
            "booted": True,
            "ssh_authenticated": False,
            "deployed": carried["deployed"],
            "smoke": carried["smoke"],
            "c02": carried["c02"],
            "result": "APPROVED_SSH_PENDING" if approved else "BLOCKED_HOST_KEY_APPROVAL",
            "qemu_version": version,
            "accelerator": boot["accelerator"],
            "accelerator_attempts": boot["attempts"],
            "memory_mib": RAM_MIB,
            "vcpus": VCPUS,
            "image": {
                "dir": IMAGE_DIR.as_posix(),
                "build_receipt": BUILD_RECEIPT.as_posix(),
                "build_reused": bool(build.get("reused")),
                "verified_current": True,
                "ifs_sha256": build.get("ifs_sha256"),
                "disk_sha256": build.get("disk_sha256"),
            },
            "network": f"user, hostfwd=tcp:{HOST}:{PORT}-:22",
            "host_key": {
                "candidate": CANDIDATE_PATH.as_posix(),
                "pin": PIN_PATH.as_posix(),
                "approval": APPROVAL_PATH.as_posix(),
                "source": "image_pregenerated_ed25519",
                "image_embedded": True,
                "live_banner": banner,
                "matches_image_pregenerated_key": True,
                "status": "approved_pending_ssh" if approved else "awaiting_owner_approval",
            },
            "qemu_pid": boot["pid"],
            "boot_log": BOOT_LOG.as_posix(),
            "boot_elapsed_s": boot["elapsed_s"],
        }
        write_json(_path(BRINGUP_RECEIPT), receipt)

        if not approved:
            stopped = _stop_running()
            receipt["qemu_stopped"] = stopped
            receipt["result"] = "BLOCKED_HOST_KEY_APPROVAL"
            write_json(_path(BRINGUP_RECEIPT), receipt)
            evidence.record(
                "QEMU",
                "bringup-result",
                ["rl.py", "qemu-bringup"],
                3,
                f"result=BLOCKED\nimage=PASS\nboot=PASS\naccelerator={boot['accelerator']}\n"
                f"sshd_banner={banner}\nhost_key_source=image_pregenerated_ed25519\n"
                f"host_key_fingerprint={fingerprint}\n"
                "host_key_approved=false\nssh_authenticated=false\n"
                "deploy=NOT_RUN\nsmoke=NOT_RUN\nc02=NOT_RUN\nqemu_stopped="
                f"{str(stopped).lower()}",
            )
            print("qemu-bringup: BLOCKED (owner host-key approval required)")
            print("image build: PASS")
            print(f"boot: PASS ({boot['accelerator']}, {boot['elapsed_s']:.1f}s)")
            print(f"sshd banner: PASS ({HOST}:{PORT}, {banner})")
            print(f"host-key fingerprint: {fingerprint}")
            print("authenticated SSH: NOT_RUN (approval gate)")
            print("deploy / smoke / C02: NOT_RUN (approval gate)")
            print("exact approval command:")
            print("  .venv\\Scripts\\python.exe scripts\\rl.py qemu-pin --approver <owner>")
            print(f"qemu stopped: {'yes' if stopped else 'NO'}")
            return 3

        target = _target()
        _verify_pin_record(evidence, target)
        _ssh_identity_check(evidence, target)
        receipt["ssh_authenticated"] = True
        receipt["host_key"]["status"] = "approved"
        receipt["result"] = "READY"
        receipt["qemu_stopped"] = False
        write_json(_path(BRINGUP_RECEIPT), receipt)
        evidence.record(
            "QEMU",
            "bringup-result",
            ["rl.py", "qemu-bringup"],
            0,
            f"result=PASS\nimage=PASS\nboot=PASS\naccelerator={boot['accelerator']}\n"
            f"sshd_banner={banner}\nhost_key_source=image_pregenerated_ed25519\n"
            f"host_key_fingerprint={fingerprint}\nhost_key_approved=true\n"
            "ssh_authenticated=true\nqemu_left_running=true\n"
            "deploy=READY\nsmoke=READY\nc02=READY",
        )
        print("qemu-bringup: PASS (approved pin, authenticated SSH; QEMU left running)")
        print("image build: PASS")
        print(f"boot: PASS ({boot['accelerator']}, {boot['elapsed_s']:.1f}s)")
        print(f"sshd banner: PASS ({HOST}:{PORT}, {banner})")
        print(f"host-key fingerprint: {fingerprint}")
        print("authenticated SSH: PASS (uname -a)")
        print("deploy / smoke / C02: READY (reuse this running guest)")
        print("qemu stopped: no")
        return 0
    except _Blocked as exc:
        _record_failure(evidence, "qemu-bringup", 3, str(exc))
        print(f"qemu-bringup: BLOCKED - {exc}", file=sys.stderr)
        _safe_stop()
        return 3
    except _Failed as exc:
        _record_failure(evidence, "qemu-bringup", 2, str(exc))
        print(f"qemu-bringup: FAIL - {exc}", file=sys.stderr)
        _safe_stop()
        return 2
    except OSError:
        _record_failure(evidence, "qemu-bringup", 3, "local evidence or filesystem I/O failure")
        print("qemu-bringup: BLOCKED - local evidence or filesystem I/O failure", file=sys.stderr)
        _safe_stop()
        return 3

def _safe_stop() -> None:
    try:
        _stop_running()
    except Exception:
        pass


def _record_failure(evidence: Evidence, action: str, code: int, reason: str) -> None:
    try:
        evidence.record(
            "QEMU",
            f"{action}-result",
            ["rl.py", action],
            code,
            f"result={'BLOCKED' if code == 3 else 'FAIL'}\nreason={reason}",
        )
    except OSError:
        print(f"{action}: result evidence could not be written", file=sys.stderr)


def pin(evidence: Evidence, approver: str | None) -> int:
    """Install the candidate pin only when the owner explicitly approves it."""
    try:
        if approver is None or not APPROVER_RE.fullmatch(approver):
            raise _Blocked("qemu-pin requires a non-empty owner label")
        receipt = _read_json(_path(BRINGUP_RECEIPT), "QEMU bring-up receipt")
        candidate = _path(CANDIDATE_PATH)
        pin_path = _path(PIN_PATH)
        if not candidate.is_file():
            raise _Blocked("QEMU candidate host key is unavailable; run qemu-bringup")
        text = candidate.read_text(encoding="utf-8")
        parsed = _key_blob(text)
        if parsed is None or parsed[0] != "ssh-ed25519":
            raise _Blocked("QEMU candidate host key is malformed")
        expected = receipt.get("host_fingerprint")
        if receipt.get("host_key_candidate") is not True:
            raise _Blocked("QEMU bring-up receipt does not record a host-key candidate")
        if not isinstance(expected, str) or not FINGERPRINT_RE.fullmatch(expected):
            raise _Blocked("QEMU bring-up receipt has no valid host fingerprint")
        candidate_fingerprint = _fingerprint_of(text)
        if candidate_fingerprint != expected:
            raise _Blocked("QEMU candidate key does not match the bring-up receipt")
        pin_path.parent.mkdir(parents=True, exist_ok=True)
        pin_path.write_text(f"[{HOST}]:{PORT} ssh-ed25519 {parsed[1]}\n", encoding="utf-8")
        approval = {
            "schema": 1,
            "utc": _utc(),
            "approved": True,
            "approver": approver,
            "fingerprint": expected,
            "candidate": CANDIDATE_PATH.as_posix(),
            "pin": PIN_PATH.as_posix(),
            "scope": "QEMU loopback target only; VMware receipt and pin unchanged",
        }
        write_json(_path(APPROVAL_PATH), approval)
        if _pin_fingerprint() != expected:
            raise _Failed("installed QEMU pin fingerprint did not verify")
        evidence.record(
            "QEMU",
            "pin-approved",
            ["rl.py", "qemu-pin", "--approver", "<owner>"],
            0,
            f"approved=true\napprover={approver}\nfingerprint={expected}\n"
            "pin_entries=1\nkey_type=ed25519\nresult=PASS",
        )
        print("qemu-pin: PASS")
        print(f"fingerprint: {expected}")
        print(f"approver: {approver}")
        return 0
    except _Blocked as exc:
        _record_failure(evidence, "qemu-pin", 3, str(exc))
        print(f"qemu-pin: BLOCKED - {exc}", file=sys.stderr)
        return 3
    except _Failed as exc:
        _record_failure(evidence, "qemu-pin", 2, str(exc))
        print(f"qemu-pin: FAIL - {exc}", file=sys.stderr)
        return 2
    except OSError:
        _record_failure(evidence, "qemu-pin", 3, "local evidence or filesystem I/O failure")
        print("qemu-pin: BLOCKED - local evidence or filesystem I/O failure", file=sys.stderr)
        return 3


def _fingerprint_of(pin_text: str) -> str:
    path = _path(QEMU_DIR / "approval/candidate-host-ed25519.txt")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(pin_text, encoding="utf-8")
    run = subprocess.run(
        [_tool("ssh-keygen"), "-E", "sha256", "-lf", str(path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
        text=True,
    )
    if run.returncode != 0:
        raise _Blocked("candidate host key could not be fingerprinted")
    match = re.search(r"(SHA256:[A-Za-z0-9+/=]+)", run.stdout)
    if match is None or not FINGERPRINT_RE.fullmatch(match.group(1)):
        raise _Blocked("candidate host-key fingerprint is malformed")
    return match.group(1)


def _ensure_running(evidence: Evidence) -> dict[str, Any]:
    pid = _read_pid()
    if pid is not None and _port_open():
        _banner()
        return {"pid": pid, "started": False}
    if pid is not None:
        _stop_running()
    boot = _boot_with_fallback(evidence)
    # The forwarded port opens before sshd has finished loading its keys.
    # Wait for the plaintext banner so the first authenticated connection is
    # not race-closed by an SSH ConnectTimeout.
    _banner()
    return {"pid": boot["pid"], "started": True, **boot}


def stop(evidence: Evidence) -> int:
    """Stop only the QEMU process recorded by this module."""
    try:
        pid = _read_pid()
        if pid is None:
            try:
                _path(PID_PATH).unlink()
            except OSError:
                pass
            try:
                _update_bringup(qemu_stopped=True, stopped_utc=_utc())
            except _Blocked:
                pass
            evidence.record(
                "QEMU", "stop-result", ["rl.py", "qemu-stop"], 0,
                "result=PASS\nqemu_recorded_process=none\nqemu_process_remaining=false",
            )
            print("qemu-stop: PASS (no recorded QEMU process)")
            return 0
        stopped = _stop_running()
        remaining = _read_pid()
        if not stopped or remaining is not None:
            raise _Failed("recorded QEMU process did not stop")
        try:
            _update_bringup(qemu_stopped=True, stopped_utc=_utc())
        except _Blocked:
            pass
        evidence.record(
            "QEMU", "stop-result", ["rl.py", "qemu-stop"], 0,
            f"result=PASS\npid={pid}\nqemu_process_remaining=false",
        )
        print(f"qemu-stop: PASS (pid {pid} stopped)")
        return 0
    except _Blocked as exc:
        _record_failure(evidence, "qemu-stop", 3, str(exc))
        print(f"qemu-stop: BLOCKED - {exc}", file=sys.stderr)
        return 3
    except _Failed as exc:
        _record_failure(evidence, "qemu-stop", 2, str(exc))
        print(f"qemu-stop: FAIL - {exc}", file=sys.stderr)
        return 2
    except OSError:
        _record_failure(evidence, "qemu-stop", 3, "local evidence or filesystem I/O failure")
        print("qemu-stop: BLOCKED - local evidence or filesystem I/O failure", file=sys.stderr)
        return 3


def _read_deployed() -> dict[str, Any]:
    return _read_json(_path(DEPLOYED_PATH), "QEMU deployment receipt")


def _validate_deployed(
    deployed: dict[str, Any], build_id: str, files: dict[str, str], target: _Target
) -> str:
    if deployed.get("target") != TARGET_ID:
        raise _Blocked("QEMU deployment receipt belongs to another target")
    if deployed.get("build_id") != build_id or deployed.get("files") != files:
        raise _Blocked("QEMU deployment receipt does not match the verified build")
    if deployed.get("workdir") != target.workdir:
        raise _Blocked("QEMU deployment receipt work directory does not match")
    release = deployed.get("release_dir")
    if release != target.release_dir(build_id):
        raise _Blocked("QEMU deployment release directory does not match")
    return str(release)


def _ensure_workdir(evidence: Evidence, target: _Target) -> None:
    quoted = "'" + target.workdir.replace("'", "'\\''") + "'"
    script = f"mkdir -p {quoted}/bin && test -d {quoted}/bin"
    run = _run_remote(evidence, target, script, label="qemu-workdir", timeout=30)
    if run.timed_out or run.code is None:
        raise _Blocked("QEMU work directory setup timed out")
    if run.code == 255:
        raise _Blocked("QEMU SSH transport failed during work directory setup")
    if run.code != 0:
        raise _Failed("QEMU work directory could not be created")


def _ssh_identity_check(evidence: Evidence, target: _Target) -> None:
    run = _run_remote(evidence, target, "uname -a", label="qemu-ssh-uname", timeout=30)
    if run.timed_out or run.code is None:
        raise _Blocked("QEMU SSH identity check timed out")
    if run.code == 255:
        raise _Blocked("QEMU SSH authentication is not usable")
    if run.code != 0:
        raise _Failed("QEMU SSH identity check failed")
    if "QNX" not in run.stdout:
        raise _Failed("QEMU SSH endpoint did not identify as QNX")


def _update_bringup(**flags: Any) -> None:
    receipt = _read_json(_path(BRINGUP_RECEIPT), "QEMU bring-up receipt")
    receipt.update(flags)
    write_json(_path(BRINGUP_RECEIPT), receipt)


def deploy(evidence: Evidence, config: dict[str, str], manifest: dict[str, Any]) -> int:
    """Deploy one verified build to the approved QEMU target."""
    try:
        build_id, files, base = _checked_build(evidence, manifest)
        target = _target()
        running = _ensure_running(evidence)
        _verify_pin_record(evidence, target)
        _ssh_identity_check(evidence, target)
        _ensure_workdir(evidence, target)
        release = target.release_dir(build_id)
        _require_deploy_space(evidence, target, base, release)
        _create_release(evidence, target, release)
        scp_mode = _upload(evidence, target, base, release, target.scp_mode)
        _chmod_binaries(evidence, target, release)
        verify_mode, scp_mode = _verify_remote_hashes(
            evidence,
            target,
            release,
            build_id,
            files,
            label_prefix="qemu-deploy",
            scp_mode=scp_mode,
        )
        record = {
            "target": TARGET_ID,
            "build_id": build_id,
            "files": files,
            "release_dir": release,
            "workdir": target.workdir,
            "scp_mode": scp_mode,
            "remote_verify": verify_mode,
            "session": evidence.session,
            "utc": _utc(),
            "accelerator": _read_json(_path(PID_PATH), "QEMU pid record").get("accelerator"),
            "boot_started": running.get("started"),
        }
        path = _path(RECEIPTS_PATH / f"rl-{build_id}.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, record)
        write_json(_path(DEPLOYED_PATH), record)
        _update_bringup(ssh_authenticated=True, deployed=True)
        evidence.record(
            "QEMU",
            "deploy-result",
            ["rl.py", "qemu-deploy"],
            0,
            f"build_id={build_id}\nfiles={len(files)}\nscp_mode={scp_mode}\n"
            f"remote_verify={verify_mode}\nresult=PASS",
        )
        print(
            f"qemu-deploy: PASS (build {build_id}, {len(files)} files, verify {verify_mode})"
        )
        return 0
    except _Blocked as exc:
        _record_failure(evidence, "qemu-deploy", 3, str(exc))
        print(f"qemu-deploy: BLOCKED - {exc}", file=sys.stderr)
        return 3
    except _Failed as exc:
        _record_failure(evidence, "qemu-deploy", 2, str(exc))
        print(f"qemu-deploy: FAIL - {exc}", file=sys.stderr)
        return 2
    except OSError:
        _record_failure(evidence, "qemu-deploy", 3, "local evidence or filesystem I/O failure")
        print("qemu-deploy: BLOCKED - local evidence or filesystem I/O failure", file=sys.stderr)
        return 3


def _ensure_deployment(
    evidence: Evidence, manifest: dict[str, Any]
) -> tuple[_Target, str, str, str]:
    build_id, files, _base = _checked_build(evidence, manifest)
    target = _target()
    _ensure_running(evidence)
    _verify_pin_record(evidence, target)
    _ssh_identity_check(evidence, target)
    try:
        deployed = _read_deployed()
    except _Blocked:
        raise _Blocked("QEMU deployment is missing; run qemu-deploy first")
    release = _validate_deployed(deployed, build_id, files, target)
    verify_mode, scp_mode = _verify_remote_hashes(
        evidence,
        target,
        release,
        build_id,
        files,
        label_prefix="qemu-prepare",
        scp_mode=deployed["scp_mode"],
    )
    return target, release, scp_mode, build_id


def smoke(evidence: Evidence, config: dict[str, str], manifest: dict[str, Any]) -> int:
    """Run the fixed P00-P07 probes against the approved QEMU target."""
    probes = [_probe_entry(probe_id) for probe_id in _PROBE_IDS]
    by_id = {entry["id"]: entry for entry in probes}
    try:
        target, release, _scp_mode, _build_id = _ensure_deployment(evidence, manifest)
        for probe_id, binary, arguments in _PROBES:
            entry = by_id[probe_id]
            run = _run_remote(
                evidence,
                target,
                _probe_command(release, binary, arguments),
                stage=probe_id,
                label="qemu-run",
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
                entry["detail"] = "probe reported EPERM/EACCES"
            else:
                entry["result"] = "FAIL"
                entry["detail"] = "probe reported failure"
        code = _finish_smoke(evidence, probes)
        if code == 0:
            _update_bringup(smoke=True)
        print(f"qemu-smoke: {_smoke_label(code)}")
        return code
    except _Blocked as exc:
        return _finish_qemu_smoke(evidence, probes, 3, str(exc))
    except _Failed as exc:
        return _finish_qemu_smoke(evidence, probes, 2, str(exc))
    except OSError:
        return _finish_qemu_smoke(
            evidence, probes, 3, "local evidence or filesystem I/O failure"
        )


def _finish_qemu_smoke(
    evidence: Evidence, probes: list[dict[str, Any]], code: int, reason: str
) -> int:
    result = _finish_smoke(evidence, probes, forced=code, reason=reason)
    print(f"qemu-smoke: {_smoke_label(result)}")
    return result


def _run_event_case(
    evidence: Evidence, manifest: dict[str, Any], spec: _EventCase
) -> int:
    """Execute one frozen event case and verify its downloaded NDJSON."""
    action = f"qemu-{spec.case_id.lower()}"
    summary: dict[str, Any] = {"case": spec.case_id, "target": TARGET_ID}
    try:
        target, release, scp_mode, build_id = _ensure_deployment(evidence, manifest)
        experiment_path = _ROOT / spec.experiment
        try:
            experiment = host_contracts.load_experiment_yaml(experiment_path.read_bytes())
        except (OSError, host_contracts.ContractError):
            raise _Failed(f"frozen {spec.experiment_name} experiment is unavailable")
        if (
            experiment.name != spec.experiment_name
            or host_contracts.config_hash(experiment) != spec.config_hash
        ):
            raise _Failed(
                f"{spec.experiment_name} experiment is not the frozen {spec.mode} preset"
            )
        summary["experiment"] = {
            "path": spec.experiment.as_posix(),
            "config_hash": host_contracts.config_hash(experiment),
            "mode": spec.mode,
        }
        summary["build_id"] = build_id
        summary["release"] = release
        summary["scp_mode"] = scp_mode
        summary["space"] = require_live_space(
            evidence,
            target,
            release,
            stage=spec.case_id,
            required_kb=T08_RUN_BUDGET_KB,
        )
        run_id = str(uuid4())
        run = _run_remote(
            evidence,
            target,
            _t04_command(release, spec.preset, spec.mode, run_id),
            stage=spec.case_id,
            label=f"{action}-supervisor",
            release=release,
            timeout=T04_TIMEOUT_S,
        )
        if run.timed_out or run.code is None or run.code == 255 or run.code != 0:
            if run.code == 255:
                raise _Blocked(f"QEMU SSH transport failed during {spec.case_id}")
            raise _Failed(f"{spec.case_id} supervisor exited with status {run.code}")
        marker = _check_t04_marker(run.stdout, run_id, spec.mode)
        destination = _download_t04_events(
            evidence,
            target,
            release,
            run_id,
            scp_mode,
            label=f"{action}-events",
        )
        data = destination.read_bytes()
        digest = _sha256_file(destination)
        count = data.count(b"\n")
        if (
            len(data) != marker["bytes"]
            or count != marker["events"]
            or digest != marker["sha256"]
        ):
            raise _Failed(
                f"downloaded {spec.case_id} events do not match the terminal marker"
            )
        verification = verify_t04_evidence(data, experiment, spec.mode)
        summary.update(
            run_id=run_id,
            events={
                "path": destination.relative_to(_ROOT).as_posix(),
                "sha256": digest,
                "bytes": len(data),
                "count": count,
            },
            verification=verification.to_dict(),
            result="PASS" if verification.verdict is host_contracts.Verdict.PASS else "FAIL",
            utc=_utc(),
        )
        write_json(_path(spec.receipt), summary)
        if verification.verdict is not host_contracts.Verdict.PASS:
            codes = ",".join(reason.code for reason in verification.reasons)
            raise _Failed(f"{spec.case_id} verdict {verification.verdict.value} ({codes})")
        if spec.case_id == "C02":
            _update_bringup(c02=True)
        evidence.record(
            spec.case_id,
            f"{action}-result",
            ["rl.py", action],
            0,
            f"result=PASS\nbuild_id={build_id}\nrun_id={run_id}\n"
            f"events={count}\nbytes={len(data)}\nverdict=PASS",
        )
        print(
            f"{action}: PASS (build {build_id}, events={count}, bytes={len(data)}, "
            "verdict=PASS; QEMU timing, not hardware or VMware)"
        )
        return 0
    except _Blocked as exc:
        summary.update(result="BLOCKED", reason=str(exc), utc=_utc())
        try:
            write_json(_path(spec.receipt), summary)
        except OSError:
            pass
        _record_failure(evidence, action, 3, str(exc))
        print(f"{action}: BLOCKED - {exc}", file=sys.stderr)
        return 3
    except _Failed as exc:
        summary.update(result="FAIL", reason=str(exc), utc=_utc())
        try:
            write_json(_path(spec.receipt), summary)
        except OSError:
            pass
        _record_failure(evidence, action, 2, str(exc))
        print(f"{action}: FAIL - {exc}", file=sys.stderr)
        return 2
    except OSError:
        summary.update(
            result="BLOCKED",
            reason="local evidence or filesystem I/O failure",
            utc=_utc(),
        )
        _record_failure(evidence, action, 3, "local evidence or filesystem I/O failure")
        print(f"{action}: BLOCKED - local evidence or filesystem I/O failure", file=sys.stderr)
        return 3


def case(
    evidence: Evidence, config: dict[str, str], manifest: dict[str, Any], case_id: str
) -> int:
    """Run one fixed core matrix row on the approved QEMU target."""
    spec = QEMU_EVENT_CASES.get(case_id)
    if spec is None:
        print(f"qemu-case: BLOCKED - unsupported case {case_id}", file=sys.stderr)
        return 3
    return _run_event_case(evidence, manifest, spec)


def c02(evidence: Evidence, config: dict[str, str], manifest: dict[str, Any]) -> int:
    """Run the protected C02 crash case on the approved QEMU target."""
    return _run_event_case(evidence, manifest, QEMU_EVENT_CASES["C02"])


__all__ = ["bringup", "c02", "case", "deploy", "pin", "smoke", "stop"]
