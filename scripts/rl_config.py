"""Load Windows runner settings from data, not from a shell."""

import os
import re
from pathlib import Path

DEFAULTS = {
    "HOST_OS": "windows",
    "QNX_SDP_PATH": "",
    "QNX_ENV_SCRIPT": "",
    "QNX_ARCH": "x86_64",
    "QNX_COMPILER_TARGET": "gcc_ntox86_64",
    "QNX_VM_TYPE": "vmware",
    "QNX_VM_DIR": "",
    "QNX_SSH_HOST": "qnx-target",
    "QNX_SSH_USER": "",
    "QNX_SSH_PORT": "22",
    "QNX_TARGET_WORKDIR": "resiliencelab",
    "HOST_API_PORT": "8000",
    "HOST_WEB_PORT": "5173",
    "TARGET_GATEWAY_PORT": "8765",
}
PATH_KEYS = ("QNX_SDP_PATH", "QNX_ENV_SCRIPT", "QNX_VM_DIR")
NAME = re.compile(r"[A-Za-z0-9_-]+")


class ConfigError(ValueError):
    """Invalid local configuration without disclosing its contents."""


def _local_values(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    values = {}
    try:
        with path.open(encoding="utf-8") as source:
            for number, line in enumerate(source, 1):
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                key, separator, value = line.partition("=")
                key = key.strip()
                if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                    raise ConfigError(f".env.local line {number}: expected KEY=VALUE")
                if key not in DEFAULTS:
                    continue
                if key in values:
                    raise ConfigError(f".env.local line {number}: duplicate {key}")
                values[key] = value.strip()
    except (OSError, UnicodeError) as exc:
        raise ConfigError("Cannot read .env.local as UTF-8") from exc
    return values


def _validate_path(key: str, raw: str) -> Path:
    if re.search(r'[&|<>^()%!"*?\x00-\x1f\x7f]', raw):
        raise ConfigError(f"{key}: path contains an unsupported character")
    path = Path(raw)
    if not path.is_absolute() or not re.fullmatch(r"[A-Za-z]:", path.drive):
        raise ConfigError(f"{key}: expected an absolute local drive path")
    resolved = path.resolve()
    if not re.fullmatch(r"[A-Za-z]:", resolved.drive) or re.search(r'[&|<>^()%!"*?\x00-\x1f\x7f]', str(resolved)):
        raise ConfigError(f"{key}: resolved path not supported by CMD")
    return resolved


def load_config(root: Path, overrides: dict[str, str]) -> dict[str, str]:
    """Validate known settings using explicit, environment, file, default precedence."""
    values = DEFAULTS | _local_values(root / ".env.local")
    values.update({key: os.environ[key] for key in values if key in os.environ})
    values.update(overrides)
    for key in ("HOST_OS", "QNX_ARCH", "QNX_COMPILER_TARGET", "QNX_VM_TYPE", "QNX_SSH_HOST"):
        if values[key] != DEFAULTS[key]:
            raise ConfigError(f"{key}: this runner requires {DEFAULTS[key]}")
    for key in ("QNX_SSH_PORT", "HOST_API_PORT", "HOST_WEB_PORT", "TARGET_GATEWAY_PORT"):
        value = values[key]
        if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
            raise ConfigError(f"{key}: expected a port from 1 to 65535")
    if not NAME.fullmatch(values["QNX_TARGET_WORKDIR"]):
        raise ConfigError("QNX_TARGET_WORKDIR: expected one relative directory name")
    if values["QNX_SSH_USER"] and not NAME.fullmatch(values["QNX_SSH_USER"]):
        raise ConfigError("QNX_SSH_USER: expected a local account name")
    for key in PATH_KEYS:
        if values[key]:
            values[key] = str(_validate_path(key, values[key]))
    if values["QNX_SDP_PATH"]:
        sdk = Path(values["QNX_SDP_PATH"])
        if not values["QNX_ENV_SCRIPT"]:
            values["QNX_ENV_SCRIPT"] = str(_validate_path("QNX_ENV_SCRIPT", str(sdk / "qnxsdp-env.bat")))
        elif not Path(values["QNX_ENV_SCRIPT"]).is_relative_to(sdk):
            raise ConfigError("QNX_ENV_SCRIPT: expected an SDK initialization batch inside QNX_SDP_PATH")
    if values["QNX_ENV_SCRIPT"] and Path(values["QNX_ENV_SCRIPT"]).suffix.casefold() not in {".bat", ".cmd"}:
        raise ConfigError("QNX_ENV_SCRIPT: expected a batch file")
    return values
