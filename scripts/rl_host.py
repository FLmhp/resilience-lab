"""Read-only Windows host discovery for ResilienceLab E00 checks.

The module never starts a VM, opens SSH, or compiles.  VMware inventory logs are
reduced to a running-VM count and a project-VM flag so evidence never contains
paths belonging to the user's other virtual machines.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from rl_evidence import Evidence, Run

_STAGE = "E00"
_ABSOLUTE_PATH_RE = re.compile(
    r"""(?i)(?:"[A-Z]:[\\/][^"]*"|'[A-Z]:[\\/][^']*'|[A-Z]:[\\/][^\s"']*)"""
)
_LABEL_RE = re.compile(r"[^A-Za-z0-9]+")

_VERSION_PROBES: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    ("git", ("--version",), True),
    ("node", ("--version",), False),
    ("npm.cmd", ("--version",), False),
    ("cmake", ("--version",), False),
    ("ssh", ("-V",), True),
)

_PLATFORM_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$os = Get-CimInstance -ClassName Win32_OperatingSystem |
    Select-Object Caption, OSArchitecture, TotalVisibleMemorySize, FreePhysicalMemory, LastBootUpTime
$cpu = @(Get-CimInstance -ClassName Win32_Processor |
    Select-Object Name, NumberOfLogicalProcessors, VirtualizationFirmwareEnabled)
$cs = Get-CimInstance -ClassName Win32_ComputerSystem | Select-Object HypervisorPresent
[pscustomobject]@{
    os = $os
    cpu = $cpu
    hypervisor_present = $cs.HypervisorPresent
} | ConvertTo-Json -Depth 4 -Compress
"""

_DISK_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Get-PSDrive -PSProvider FileSystem |
    Select-Object Name, Root, Used, Free |
    ConvertTo-Json -Depth 3 -Compress
"""

_ADAPTER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$items = @(Get-CimInstance -ClassName Win32_NetworkAdapter |
    Where-Object { $_.Name -like '*VMware*' -or $_.NetConnectionID -like 'VMnet*' } |
    Select-Object Name, NetConnectionID, NetEnabled)
$items | ConvertTo-Json -Depth 3 -Compress
"""

_SERVICE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$items = @(Get-Service |
    Where-Object { $_.Name -like 'VMware*' -or $_.DisplayName -like '*VMware*' } |
    Select-Object Status, Name, DisplayName)
$items | ConvertTo-Json -Depth 3 -Compress
"""


def _bool(value: bool) -> str:
    """Return a lowercase JSON-like boolean for log summaries."""
    return "true" if value else "false"


def _label(value: str) -> str:
    """Convert a tool name into a filename-safe label fragment."""
    return _LABEL_RE.sub("-", value).strip("-").lower() or "check"


def _powershell_exe() -> str:
    """Locate Windows PowerShell without relying on the current directory."""
    return shutil.which("powershell") or shutil.which("powershell.exe") or "powershell.exe"


def _ps_argv(script: str) -> list[str]:
    """Build a non-interactive PowerShell argv that does not dump the environment."""
    utf8 = "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
    return [_powershell_exe(), "-NoProfile", "-NonInteractive", "-Command", utf8 + script]


def _ps_quote(value: str) -> str:
    """Quote a value as a PowerShell single-quoted literal."""
    return "'" + value.replace("'", "''") + "'"


def _parse_json(text: str) -> object | None:
    """Parse PowerShell JSON output, returning ``None`` on malformed text."""
    if not text.strip():
        return None
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None


def _as_items(value: object) -> list[object]:
    """Normalize a PowerShell single object or array into a list."""
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    return []


def _gib_from_kib(value: object) -> float | None:
    """Convert a CIM kibibyte count into gibibytes."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) / (1024.0 * 1024.0)


def _resolve_tool(name: str) -> str | None:
    """Resolve a tool through PATH, including Windows script shims."""
    found = shutil.which(name)
    if found:
        return found
    lowered = name.lower()
    if lowered.endswith(".cmd"):
        return shutil.which(name[:-4])
    if not lowered.endswith((".exe", ".bat")):
        return shutil.which(name + ".exe")
    return None


def _tool_argv(name: str, args: Sequence[str]) -> list[str] | None:
    """Build the argv for a discovered tool, wrapping batch shims in cmd.exe."""
    found = _resolve_tool(name)
    if found is None:
        return None
    if found.lower().endswith((".cmd", ".bat")):
        return ["cmd.exe", "/d", "/c", found, *args]
    return [found, *args]


def _same_path(left: Path, right: Path) -> bool:
    """Compare two paths with Windows case and separator normalization."""
    try:
        left_text = os.path.normcase(os.path.abspath(left))
        right_text = os.path.normcase(os.path.abspath(right))
    except (OSError, ValueError):
        return False
    return left_text == right_text


def _is_within(path: Path, parent: Path) -> bool:
    """Return whether ``path`` is ``parent`` or lives below it."""
    try:
        candidate = os.path.normcase(os.path.abspath(path))
        root = os.path.normcase(os.path.abspath(parent))
    except (OSError, ValueError):
        return False
    return candidate == root or candidate.startswith(root + os.sep)


def _registry_vmrun_candidates() -> list[Path]:
    """Read standard VMware Workstation install locations from the registry."""
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []

    candidates: list[Path] = []
    locations = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\VMware, Inc.\VMware Workstation"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\VMware, Inc.\VMware Workstation"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\VMware, Inc.\VMware Workstation"),
    )
    for hive, key_path in locations:
        try:
            with winreg.OpenKey(hive, key_path) as key:
                for value_name in ("InstallPath", "InstallPath64"):
                    try:
                        value, _ = winreg.QueryValueEx(key, value_name)
                    except OSError:
                        continue
                    if value:
                        candidates.append(Path(str(value)) / "vmrun.exe")
        except OSError:
            continue
    return candidates


def vmrun_path() -> Path | None:
    """Discover ``vmrun.exe`` through PATH, then standard install locations."""
    for name in ("vmrun", "vmrun.exe"):
        found = shutil.which(name)
        if found:
            candidate = Path(found)
            if candidate.is_file():
                return candidate

    candidates: list[Path] = []
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = os.environ.get(env_name)
        if not base:
            continue
        for product in ("VMware Workstation", "VMware Workstation Pro"):
            candidates.append(Path(base) / "VMware" / product / "vmrun.exe")
    candidates.extend(_registry_vmrun_candidates())
    candidates.extend(
        (
            Path(r"C:\Program Files\VMware\VMware Workstation\vmrun.exe"),
            Path(r"C:\Program Files (x86)\VMware\VMware Workstation\vmrun.exe"),
        )
    )

    seen: set[str] = set()
    for candidate in candidates:
        key = os.path.normcase(os.path.abspath(candidate))
        if key in seen:
            continue
        seen.add(key)
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _summarize_inventory(text: str, project_dir: Path | None) -> str:
    """Reduce ``vmrun list`` output to a count and project-VM state."""
    count: int | None = None
    vm_paths: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        label, separator, value = stripped.partition(":")
        if separator and label.strip().lower() == "total running vms":
            candidate = value.strip()
            if candidate.isdigit():
                count = int(candidate)
            continue
        vm_paths.append(stripped.strip('"'))

    if count is None:
        count = len(vm_paths)

    project_running = False
    if project_dir is not None:
        project_running = any(_is_within(Path(path), project_dir) for path in vm_paths)
    return f"running_vm_count={count}\nproject_vm_running={_bool(project_running)}"


def _mask_absolute_paths(text: str) -> str:
    """Mask absolute Windows paths in output while keeping diagnostic text."""
    return _ABSOLUTE_PATH_RE.sub("<path>", text)


def _mask_path_streams(stdout: str, stderr: str) -> tuple[str, str]:
    """Mask absolute paths in both streams for Git diagnostics."""
    return _mask_absolute_paths(stdout), _mask_absolute_paths(stderr)


def vm_inventory(evidence: Evidence, vm_dir: Path | None) -> Run | None:
    """Record the running-VM count and project VM state, omitting other VM paths.

    Args:
        evidence: Evidence sink used for the sanitized log.
        vm_dir: Confirmed project VM directory, or ``None`` when unknown.

    Returns:
        The raw inventory run, or ``None`` when ``vmrun`` is unavailable.
    """
    vmrun = vmrun_path()
    if vmrun is None:
        return None
    project_dir = Path(vm_dir) if vm_dir is not None else None

    def sanitize(stdout: str, stderr: str) -> tuple[str, str]:
        return _summarize_inventory(stdout, project_dir), _mask_absolute_paths(stderr)

    return evidence.run(
        _STAGE,
        "vmware-inventory",
        [str(vmrun), "-T", "ws", "list"],
        timeout=30,
        sanitize=sanitize,
    )


def _git_root_sanitizer(root: Path) -> Callable[[str, str], tuple[str, str]]:
    """Mask a Git toplevel unless it is exactly the project root."""

    def sanitize(stdout: str, stderr: str) -> tuple[str, str]:
        text = stdout.strip()
        if not text:
            return stdout, _mask_absolute_paths(stderr)
        marker = "<project>" if _same_path(Path(text), root) else "<other repository root omitted>"
        return marker + "\n", _mask_absolute_paths(stderr)

    return sanitize


def _record(evidence: Evidence, paths: list[str], label: str, command: str, code: int | None,
            stdout: str = "", stderr: str = "", *, timed_out: bool = False) -> None:
    """Append one derived-check record and remember its log path."""
    paths.append(evidence.record(_STAGE, label, command, code, stdout, stderr, timed_out=timed_out))


def doctor_host(evidence: Evidence, vm_dir: Path | None) -> tuple[bool, list[str]]:
    """Run E00 read-only host discovery.

    A stopped or absent project VM is not a failure by itself.  Failures are
    limited to broken host probes, a missing required tool, a non-3.12 project
    interpreter, or an unusable VMware inventory command.

    Args:
        evidence: Evidence sink for all commands and derived checks.
        vm_dir: Configured project VM directory, or ``None`` if not configured.

    Returns:
        A tuple of E00 pass state and all evidence paths created by this call.
    """
    paths: list[str] = []
    ok = True
    root = evidence.root

    root_exists = root.is_dir()
    _record(
        evidence,
        paths,
        "project-root",
        "Path.is_dir(<project>)",
        None,
        stdout=f"exists={_bool(root_exists)}",
    )
    if not root_exists:
        ok = False

    if root_exists:
        status = evidence.run(
            _STAGE,
            "git-status",
            ["git", "--no-optional-locks", "status", "--short", "--branch"],
            cwd=root,
            sanitize=_mask_path_streams,
        )
        paths.append(status.path)
        toplevel = evidence.run(
            _STAGE,
            "git-toplevel",
            ["git", "rev-parse", "--show-toplevel"],
            cwd=root,
            sanitize=_git_root_sanitizer(root),
        )
        paths.append(toplevel.path)
        for result in (status, toplevel):
            if result.code not in (0, 128):
                ok = False
        if toplevel.code == 0 and toplevel.stdout.strip():
            inside_parent = not _same_path(Path(toplevel.stdout.strip()), root)
            _record(
                evidence,
                paths,
                "git-repository-state",
                "derived from git rev-parse --show-toplevel",
                None,
                stdout=f"inside_parent_repository={_bool(inside_parent)}",
            )
            ok &= not inside_parent
        elif toplevel.code == 128:
            _record(
                evidence,
                paths,
                "git-repository-state",
                "derived from git rev-parse --show-toplevel",
                None,
                stdout="repository=none",
            )

    platform = evidence.run(_STAGE, "platform-summary", _ps_argv(_PLATFORM_SCRIPT), timeout=30)
    paths.append(platform.path)
    platform_data = _parse_json(platform.stdout)
    if platform.code != 0 or not isinstance(platform_data, dict):
        ok = False
    else:
        os_info = platform_data.get("os")
        cpu_items = _as_items(platform_data.get("cpu"))
        if not isinstance(os_info, dict) or not os_info.get("Caption") or not os_info.get("OSArchitecture"):
            ok = False
        if not cpu_items:
            ok = False
        if isinstance(os_info, dict):
            total_gib = _gib_from_kib(os_info.get("TotalVisibleMemorySize"))
            free_gib = _gib_from_kib(os_info.get("FreePhysicalMemory"))
            if total_gib is not None:
                free_text = f"{free_gib:.2f}" if free_gib is not None else "unknown"
                _record(
                    evidence,
                    paths,
                    "memory-summary",
                    "derived from Win32_OperatingSystem",
                    None,
                    stdout=f"total_gib={total_gib:.2f}; free_gib={free_text}",
                )
        _record(
            evidence,
            paths,
            "hypervisor-state",
            "derived from Win32_ComputerSystem",
            None,
            stdout=f"hypervisor_present={_bool(bool(platform_data.get('hypervisor_present')))}",
        )

    disks = evidence.run(_STAGE, "filesystem-drives", _ps_argv(_DISK_SCRIPT), timeout=30)
    paths.append(disks.path)
    disk_data = _parse_json(disks.stdout)
    if disks.code != 0:
        ok = False
    else:
        drive_name = root.drive.rstrip(":").upper()
        free_bytes: object = None
        for item in _as_items(disk_data):
            if isinstance(item, dict) and str(item.get("Name", "")).upper() == drive_name:
                free_bytes = item.get("Free")
                break
        if isinstance(free_bytes, (int, float)) and not isinstance(free_bytes, bool):
            free_gib = float(free_bytes) / (1024.0 ** 3)
            _record(
                evidence,
                paths,
                "system-disk-summary",
                "derived from Get-PSDrive",
                None,
                stdout=f"system_drive_free_gib={free_gib:.2f}; low_space={_bool(free_gib < 25)}",
            )
        else:
            _record(
                evidence,
                paths,
                "system-disk-summary",
                "derived from Get-PSDrive",
                None,
                stdout="system_drive_free_gib=unknown",
            )

    adapters = evidence.run(_STAGE, "vmware-adapters", _ps_argv(_ADAPTER_SCRIPT), timeout=30)
    paths.append(adapters.path)
    if adapters.code != 0:
        ok = False
    else:
        _record(
            evidence,
            paths,
            "vmware-adapters-summary",
            "derived from Win32_NetworkAdapter",
            None,
            stdout=f"count={len(_as_items(_parse_json(adapters.stdout)))}",
        )

    services = evidence.run(_STAGE, "vmware-services", _ps_argv(_SERVICE_SCRIPT), timeout=30)
    paths.append(services.path)
    if services.code != 0:
        ok = False
    else:
        _record(
            evidence,
            paths,
            "vmware-services-summary",
            "derived from Get-Service",
            None,
            stdout=f"count={len(_as_items(_parse_json(services.stdout)))}",
        )

    for name, args, required in _VERSION_PROBES:
        argv = _tool_argv(name, args)
        if argv is None:
            _record(evidence, paths, f"tool-{_label(name)}", f"resolve {name} via PATH", None, stdout="found=false")
            if required:
                ok = False
            continue
        result = evidence.run(_STAGE, f"tool-{_label(name)}", argv, timeout=30)
        paths.append(result.path)
        if result.code != 0 or not (result.stdout.strip() or result.stderr.strip()):
            if required:
                ok = False

    for name, required in (("ssh-keygen", True), ("scp", True), ("code", False), ("py", False)):
        found = _resolve_tool(name)
        _record(
            evidence,
            paths,
            f"presence-{_label(name)}",
            f"resolve {name} via PATH and standard locations",
            None,
            stdout=f"found={_bool(bool(found))}",
        )
        if required and found is None:
            ok = False

    venv_python = root / ".venv" / "Scripts" / "python.exe"
    venv_exists = venv_python.is_file()
    _record(
        evidence,
        paths,
        "project-venv",
        "Path.is_file(.venv/Scripts/python.exe)",
        None,
        stdout=f"exists={_bool(venv_exists)}",
    )
    project_python = venv_python if venv_exists else Path(sys.executable)
    interpreter = evidence.run(_STAGE, "project-interpreter", [str(project_python), "--version"], timeout=30)
    paths.append(interpreter.path)
    version_text = interpreter.stdout.strip() or interpreter.stderr.strip()
    if interpreter.code != 0 or not re.match(r"^Python 3\.12(?:\.|$)", version_text):
        ok = False

    _record(
        evidence,
        paths,
        "py312-launcher-earlier-observation",
        "py -3.12 --version (earlier E00 observation; intentionally not rerun)",
        101,
        stdout="source=earlier_E00_observation",
        stderr=(
            "Earlier observation: the py launcher registration points to a missing Scoop CPython 3.12.10. "
            "doctor did not rerun the broken launcher; the project-interpreter check above is authoritative."
        ),
    )

    vmrun = vmrun_path()
    if vmrun is None:
        _record(
            evidence,
            paths,
            "vmrun-discovery",
            "shutil.which('vmrun') + standard VMware install paths",
            None,
            stdout="vmrun_found=false",
        )
    else:
        _record(
            evidence,
            paths,
            "vmrun-discovery",
            "shutil.which('vmrun') + standard VMware install paths",
            None,
            stdout="vmrun_found=true",
        )
        version_script = (
            f"$info = [System.Diagnostics.FileVersionInfo]::GetVersionInfo({_ps_quote(str(vmrun))}); "
            "$value = $info.ProductVersion; if (-not $value) { $value = $info.FileVersion }; "
            "Write-Output $value"
        )
        version = evidence.run(_STAGE, "vmrun-version", _ps_argv(version_script), timeout=30)
        paths.append(version.path)
        if version.code != 0:
            ok = False

    if vm_dir is not None:
        vm_dir_exists = Path(vm_dir).is_dir()
        _record(
            evidence,
            paths,
            "vm-directory",
            "Path.is_dir(<vm-dir>)",
            None,
            stdout=f"exists={_bool(vm_dir_exists)}",
        )

    inventory = vm_inventory(evidence, vm_dir)
    if inventory is not None:
        paths.append(inventory.path)
        if inventory.timed_out or inventory.code != 0:
            ok = False
        else:
            print("VMware inventory: " + _summarize_inventory(inventory.stdout, vm_dir).replace("\n", "; "))
    else:
        print("VMware inventory: unavailable (vmrun not found).")

    return ok, paths


__all__ = ["doctor_host", "vm_inventory", "vmrun_path"]
