"""Optional multi-target registry and portability boundary for ResilienceLab.

The live host path reaches exactly one pinned deployment today:
``scripts/rl_target.py`` validates the local receipt, opens a pinned SSH local
forward, and the gateway answers on loopback port ``8765``.  Nothing in this
module changes that path.  It defines the *description* of a target, a
registry that refuses two logical names for one endpoint, transport and sensor
boundaries, capability discovery from the local receipt, and per-target state
naming helpers.

The module is deliberately inert on import:

* no files are read,
* no SSH, socket, VM or subprocess call is made,
* no global target is registered.

Call :func:`default_registry_from_receipt` explicitly to recover the existing
single-VM behaviour.  The returned registry contains exactly one enabled
target named ``default``, whose state namespace and stream keys are identical
to the current single-target layout.

A second independent QNX target has **not** been run.  Registering one here is
a host-side description only; it does not start, reach or verify a VM.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "CAPABILITY_KEYS",
    "DEFAULT_GATEWAY_PORT",
    "DEFAULT_QEMU_GATEWAY_PORT",
    "DEFAULT_SSH_PORT",
    "DEFAULT_TARGET_ID",
    "QEMU_CAPABILITY_KEYS",
    "SENSOR_KINDS",
    "TARGET_KINDS",
    "TRANSPORT_KINDS",
    "DuplicateTarget",
    "LiveBackendTransport",
    "SensorBackend",
    "TargetAliasError",
    "TargetConfigurationError",
    "TargetDescriptor",
    "TargetDisabled",
    "TargetEndpoint",
    "TargetError",
    "TargetRegistry",
    "TargetRegistryError",
    "TargetStateLayout",
    "TransportProtocol",
    "UnknownTarget",
    "UnsupportedSensorBackend",
    "VirtualSensorBackend",
    "adapt_live_backend",
    "default_registry_from_receipt",
    "descriptor_from_receipt",
    "discover_capabilities",
    "qemu_capabilities",
    "qemu_descriptor_from_files",
    "qemu_descriptor_from_receipt",
    "sensor_backend",
]

TARGET_KINDS = ("vmware_qnx", "qemu_qnx", "hardware_qnx")
TRANSPORT_KINDS = ("ssh-tcp-forward", "ssh-stdio", "unavailable")
SENSOR_KINDS = ("virtual", "resource-manager", "hardware")

DEFAULT_TARGET_ID = "default"
DEFAULT_SSH_PORT = 22
DEFAULT_GATEWAY_PORT = 8765
#: The QEMU target uses a separate loopback forward so it can never collide
#: with the existing VMware target's gateway tunnel.
DEFAULT_QEMU_GATEWAY_PORT = 8767

#: Capability names derived from a target receipt.  Sensor capabilities are
#: explicit so an unsupported backend can never be mistaken for a working one.
#: The ``qemu_*`` entries are evidence flags for the separate QEMU target and
#: stay false for every VMware or hardware receipt.
QEMU_CAPABILITY_KEYS = (
    "qemu_image_built",
    "qemu_booted",
    "qemu_host_key_candidate",
    "qemu_host_key_approved",
    "qemu_ssh_authenticated",
    "qemu_deployed",
    "qemu_smoke",
    "qemu_c02",
)
CAPABILITY_KEYS = (
    "ssh",
    "sftp",
    "legacy_scp",
    "pinned_host_key",
    "vmx_identity",
    "virtual_sensor",
    "resource_manager_sensor",
    "hardware_sensor",
    "trace_export",
    "ham_supervisor",
    *QEMU_CAPABILITY_KEYS,
)

_TARGET_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}")
_ALIAS_RE = re.compile(r"[A-Za-z0-9_-]{1,48}")
_USER_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
_WORKDIR_RE = re.compile(r"/[A-Za-z0-9._/-]+")
_DATA_DEVICE_RE = re.compile(r"/dev/(?:hd|sd)[0-9]+t[0-9]+")
_FINGERPRINT_RE = re.compile(r"SHA256:[A-Za-z0-9+/]{43}=?")
_VMX_RE = re.compile(r"[A-Za-z]:[\\/].+\.vmx", re.IGNORECASE)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_HOST_RE = re.compile(r"[A-Za-z0-9._:-]{1,253}")
_RUN_COMPONENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

_MAX_RECEIPT_BYTES = 64 * 1024


class TargetError(ValueError):
    """Base class for target description and registry errors."""


class TargetConfigurationError(TargetError):
    """A receipt or descriptor does not satisfy the host-side contract."""


class TargetRegistryError(TargetError):
    """A registry mutation or lookup is not allowed."""


class DuplicateTarget(TargetRegistryError):
    """The same ``target_id`` was registered twice."""


class TargetAliasError(TargetRegistryError):
    """Two ids resolve to one endpoint or one VM identity."""


class UnknownTarget(TargetRegistryError, KeyError):
    """The requested ``target_id`` is not registered."""


class TargetDisabled(TargetRegistryError):
    """The requested target exists but its ``enabled`` flag is false."""


def _require_text(value: object, label: str, *, limit: int) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > limit
        or _CONTROL_RE.search(value)
    ):
        raise TargetConfigurationError(f"{label} is invalid")
    return value


def _require_port(value: object, label: str) -> int:
    if isinstance(value, bool):
        raise TargetConfigurationError(f"{label} is invalid")
    if isinstance(value, str) and value.isdigit() and len(value) <= 5:
        port = int(value)
    elif isinstance(value, int):
        port = value
    else:
        raise TargetConfigurationError(f"{label} is invalid")
    if not 1 <= port <= 65535:
        raise TargetConfigurationError(f"{label} is invalid")
    return port


def _normalize_vm_identity(value: str) -> str:
    """Normalize a Windows VM path for identity comparison only."""
    return value.replace("\\", "/").rstrip("/").casefold()


@dataclass(frozen=True, order=True)
class TargetEndpoint:
    """One reachable endpoint pair: SSH control plus the gateway port.

    ``host`` is the receipt's ``ip`` value, not its SSH alias, so two aliases
    pointing at the same address compare equal.  Two descriptors are logical
    aliases when they share a host and either the SSH port or the gateway
    port: in this lab both ports identify the same single VM.
    """

    host: str
    ssh_port: int = DEFAULT_SSH_PORT
    gateway_port: int = DEFAULT_GATEWAY_PORT

    def __post_init__(self) -> None:
        host = _require_text(self.host, "target endpoint host", limit=253).strip()
        if not _HOST_RE.fullmatch(host):
            raise TargetConfigurationError("target endpoint host is invalid")
        object.__setattr__(self, "host", host.casefold())
        object.__setattr__(
            self,
            "ssh_port",
            _require_port(self.ssh_port, "target SSH port"),
        )
        object.__setattr__(
            self,
            "gateway_port",
            _require_port(self.gateway_port, "target gateway port"),
        )

    @property
    def ssh_key(self) -> tuple[str, int]:
        return self.host, self.ssh_port

    @property
    def gateway_key(self) -> tuple[str, int]:
        return self.host, self.gateway_port

    def aliases(self, other: "TargetEndpoint") -> bool:
        """Return true when both endpoints identify the same single target."""
        return self.host == other.host and (
            self.ssh_port == other.ssh_port
            or self.gateway_port == other.gateway_port
        )


@dataclass(frozen=True)
class TargetDescriptor:
    """A host-side description of one QNX target.

    The descriptor never contains a host fingerprint, password, key material
    or session token.  It is safe to include in diagnostics; the raw receipt
    is not.
    """

    target_id: str
    kind: str
    arch: str
    qnx_version: str
    transport: str
    capabilities: Mapping[str, bool]
    enabled: bool = True
    endpoint: TargetEndpoint | None = None
    vm_identity: str | None = None
    sensor: str = "virtual"
    ssh_alias: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.target_id, str) or not _TARGET_ID_RE.fullmatch(
            self.target_id
        ):
            raise TargetConfigurationError("target id is invalid")
        if self.kind not in TARGET_KINDS:
            raise TargetConfigurationError("target kind is invalid")
        if self.transport not in TRANSPORT_KINDS:
            raise TargetConfigurationError("target transport is invalid")
        if self.sensor not in SENSOR_KINDS:
            raise TargetConfigurationError("target sensor backend is invalid")
        _require_text(self.arch, "target architecture", limit=32)
        _require_text(self.qnx_version, "target QNX version", limit=32)
        if not isinstance(self.enabled, bool):
            raise TargetConfigurationError("target enabled flag is invalid")
        if not isinstance(self.endpoint, TargetEndpoint):
            raise TargetConfigurationError("target endpoint is required")
        if self.vm_identity is not None:
            identity = _require_text(
                self.vm_identity, "target VM identity", limit=32767
            )
            object.__setattr__(self, "vm_identity", identity)
        if self.ssh_alias is not None:
            alias = _require_text(self.ssh_alias, "target SSH alias", limit=48)
            if not _ALIAS_RE.fullmatch(alias):
                raise TargetConfigurationError("target SSH alias is invalid")
            object.__setattr__(self, "ssh_alias", alias)
        if not isinstance(self.capabilities, Mapping):
            raise TargetConfigurationError("target capabilities are invalid")
        capabilities: dict[str, bool] = {}
        for key, value in self.capabilities.items():
            if key not in CAPABILITY_KEYS or not isinstance(value, bool):
                raise TargetConfigurationError("target capability entry is invalid")
            capabilities[key] = value
        object.__setattr__(
            self, "capabilities", MappingProxyType(capabilities)
        )

    @property
    def vm_key(self) -> str | None:
        return (
            _normalize_vm_identity(self.vm_identity)
            if self.vm_identity is not None
            else None
        )

    def aliases(self, other: "TargetDescriptor") -> bool:
        """Return true if *other* describes the same logical target."""
        if self.ssh_alias is not None and self.ssh_alias == other.ssh_alias:
            return True
        if self.endpoint is not None and other.endpoint is not None:
            if self.endpoint.aliases(other.endpoint):
                return True
        return self.vm_key is not None and self.vm_key == other.vm_key


class TargetRegistry:
    """Insertion-ordered registry with duplicate and endpoint alias rejection.

    Registration is always explicit.  Constructing a registry does not read a
    receipt, probe a target or start a VM.
    """

    def __init__(self, descriptors: Iterable[TargetDescriptor] = ()) -> None:
        self._targets: dict[str, TargetDescriptor] = {}
        for descriptor in descriptors:
            self.register(descriptor)

    def __len__(self) -> int:
        return len(self._targets)

    def __contains__(self, target_id: object) -> bool:
        return isinstance(target_id, str) and target_id in self._targets

    def register(self, descriptor: TargetDescriptor) -> TargetDescriptor:
        """Add one descriptor; refuse duplicates and logical aliases."""
        if not isinstance(descriptor, TargetDescriptor):
            raise TargetConfigurationError("target descriptor is invalid")
        if descriptor.target_id in self._targets:
            raise DuplicateTarget(
                f"target {descriptor.target_id!r} is already registered"
            )
        for existing in self._targets.values():
            if descriptor.aliases(existing):
                raise TargetAliasError(
                    f"target {descriptor.target_id!r} aliases registered target "
                    f"{existing.target_id!r}"
                )
        self._targets[descriptor.target_id] = descriptor
        return descriptor

    def get(self, target_id: str) -> TargetDescriptor:
        """Return one descriptor or raise :class:`UnknownTarget`."""
        try:
            return self._targets[target_id]
        except (KeyError, TypeError):
            raise UnknownTarget(f"target {target_id!r} is not registered") from None

    def require(self, target_id: str) -> TargetDescriptor:
        """Return an enabled descriptor or raise a bounded registry error."""
        descriptor = self.get(target_id)
        if not descriptor.enabled:
            raise TargetDisabled(f"target {target_id!r} is disabled")
        return descriptor

    def list(self, *, enabled_only: bool = False) -> list[TargetDescriptor]:
        """Return descriptors in registration order."""
        return [
            descriptor
            for descriptor in self._targets.values()
            if descriptor.enabled or not enabled_only
        ]


# ---------------------------------------------------------------------------
# Transport boundary


@runtime_checkable
class TransportProtocol(Protocol):
    """How the host reaches a target gateway.

    The live backend currently exposes ``open(run_id)`` and
    ``attach(run_id)``; :class:`LiveBackendTransport` adapts that object to
    this protocol without changing the audited SSH runner.  A transport
    implements ``open_gateway``/``health``/``capabilities`` only; it never
    executes a workload or invents a connection.
    """

    transport: str

    def open_gateway(self, run_id: str, *, stage: str = "T08") -> Any:
        """Open one gateway session and return a connection-like object."""

    def attach(self, run_id: str) -> Any:
        """Open a session for an already-active run without restarting it."""

    def health(self) -> Mapping[str, Any]:
        """Return a bounded snapshot; never raise for an unavailable target."""

    def capabilities(self) -> Mapping[str, bool]:
        """Return the capabilities this transport can actually offer."""


class LiveBackendTransport:
    """Adapt the existing :class:`resiliencelab.live.LiveBackend` to a transport.

    The adapter adds only naming: ``open_gateway`` maps to the backend's
    ``open`` and ``attach`` passes through.  It performs no I/O by itself.
    """

    def __init__(
        self,
        backend: Any,
        capabilities: Mapping[str, bool] | None = None,
    ) -> None:
        self._backend = backend
        self.transport = str(getattr(backend, "transport", "unavailable"))
        default = {"ssh": self.transport == "ssh-tcp-forward"}
        self._capabilities = MappingProxyType(dict(capabilities or default))

    def open_gateway(self, run_id: str, *, stage: str = "T08") -> Any:
        del stage  # the existing backend selects its own stage inside the runner
        return self._backend.open(run_id)

    def attach(self, run_id: str) -> Any:
        attach = getattr(self._backend, "attach", None)
        if attach is None:
            return self._backend.open(run_id)
        return attach(run_id)

    def health(self) -> Mapping[str, Any]:
        return dict(self._backend.health())

    def capabilities(self) -> Mapping[str, bool]:
        return self._capabilities


def adapt_live_backend(
    backend: Any,
    descriptor: TargetDescriptor | None = None,
) -> LiveBackendTransport:
    """Wrap an existing live backend for the optional multi-target boundary."""
    capabilities = descriptor.capabilities if descriptor is not None else None
    return LiveBackendTransport(backend, capabilities)


# ---------------------------------------------------------------------------
# Sensor boundary


@runtime_checkable
class SensorBackend(Protocol):
    """Descriptor for the data source behind a target's sensor service."""

    kind: str
    implemented: bool
    reason: str | None

    def describe(self) -> Mapping[str, Any]:
        """Return a JSON-compatible availability view."""


class VirtualSensorBackend:
    """The only implemented backend: the frozen ``virtual_sdv`` workloads."""

    kind = "virtual"
    implemented = True
    reason: str | None = None

    def describe(self) -> Mapping[str, Any]:
        return {
            "kind": self.kind,
            "implemented": True,
            "available": True,
            "reason": None,
        }


class UnsupportedSensorBackend:
    """A named backend that is not implemented and must stay visibly disabled."""

    implemented = False

    def __init__(self, kind: str, reason: str) -> None:
        if kind not in {"resource-manager", "hardware"}:
            raise TargetConfigurationError("sensor backend kind is invalid")
        self.kind = kind
        self.reason = reason

    def describe(self) -> Mapping[str, Any]:
        return {
            "kind": self.kind,
            "implemented": False,
            "available": False,
            "reason": self.reason,
        }


def sensor_backend(kind: str) -> SensorBackend:
    """Return the descriptor for *kind*; only ``virtual`` is implemented."""
    if kind == "virtual":
        return VirtualSensorBackend()
    if kind == "resource-manager":
        return UnsupportedSensorBackend(
            kind, "resource-manager sensor is not implemented (P2-02 NOT_RUN)"
        )
    if kind == "hardware":
        return UnsupportedSensorBackend(
            kind, "hardware sensor is not implemented and no hardware was validated"
        )
    raise TargetConfigurationError("sensor backend kind is invalid")


# ---------------------------------------------------------------------------
# Capability discovery


def discover_capabilities(receipt: Mapping[str, Any]) -> Mapping[str, bool]:
    """Derive capabilities from a local receipt-like mapping, without I/O.

    Only capabilities justified by the receipt are true.  Sensor, tracing and
    HAM features stay false: their optional backends are not implemented in
    this checkout.  The fingerprint value itself is never copied into the
    result, only its presence.
    """
    if not isinstance(receipt, Mapping):
        raise TargetConfigurationError("target receipt is invalid")
    scp_mode = receipt.get("scp_mode")
    fingerprint = receipt.get("host_fingerprint")
    vmx = receipt.get("vmx")
    capabilities = {
        "ssh": bool(receipt.get("ip") or receipt.get("alias")),
        "sftp": scp_mode == "sftp",
        "legacy_scp": scp_mode == "legacy",
        "pinned_host_key": isinstance(fingerprint, str)
        and _FINGERPRINT_RE.fullmatch(fingerprint) is not None,
        "vmx_identity": isinstance(vmx, str) and bool(vmx.strip()),
        "virtual_sensor": True,
        "resource_manager_sensor": False,
        "hardware_sensor": False,
        "trace_export": False,
        "ham_supervisor": False,
        **{key: False for key in QEMU_CAPABILITY_KEYS},
    }
    return MappingProxyType(capabilities)


def _bool_flag(receipt: Mapping[str, Any], key: str) -> bool:
    """Read one evidence flag without coercion from strings or numbers."""
    return receipt.get(key) is True


def qemu_capabilities(receipt: Mapping[str, Any]) -> Mapping[str, bool]:
    """Derive QEMU capabilities from recorded bring-up evidence only.

    A receiver of a bring-up JSON cannot promote a capability by setting a
    non-boolean value: only the JSON literal ``true`` counts.  ``ssh`` and
    ``virtual_sensor`` require authenticated SSH and a successful deployment,
    not merely a booted emulator.
    """
    if not isinstance(receipt, Mapping):
        raise TargetConfigurationError("qemu receipt is invalid")
    base = dict(discover_capabilities(receipt))
    image_built = _bool_flag(receipt, "image_built")
    booted = _bool_flag(receipt, "booted")
    candidate = _bool_flag(receipt, "host_key_candidate")
    approved = _bool_flag(receipt, "host_key_approved")
    authenticated = _bool_flag(receipt, "ssh_authenticated")
    deployed = _bool_flag(receipt, "deployed")
    smoke = _bool_flag(receipt, "smoke")
    c02 = _bool_flag(receipt, "c02")
    scp_mode = receipt.get("scp_mode")
    base.update(
        {
            "ssh": authenticated,
            "sftp": deployed and scp_mode == "sftp",
            "legacy_scp": deployed and scp_mode == "legacy",
            "pinned_host_key": approved,
            "vmx_identity": False,
            "virtual_sensor": deployed,
            "qemu_image_built": image_built,
            "qemu_booted": booted,
            "qemu_host_key_candidate": candidate,
            "qemu_host_key_approved": approved,
            "qemu_ssh_authenticated": authenticated,
            "qemu_deployed": deployed,
            "qemu_smoke": smoke,
            "qemu_c02": c02,
        }
    )
    return MappingProxyType(base)


# ---------------------------------------------------------------------------
# Receipt-backed single target


def _validated_receipt(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the local receipt fields mirrored by ``rl_target._read_target``.

    Error messages name fields only; they never include field values, so a
    malformed fingerprint cannot reach a report or terminal by accident.
    """
    if not isinstance(receipt, Mapping):
        raise TargetConfigurationError("target receipt is invalid")

    alias = _require_text(receipt.get("alias"), "target receipt alias", limit=48)
    if not _ALIAS_RE.fullmatch(alias):
        raise TargetConfigurationError("target receipt alias is invalid")

    user = receipt.get("user")
    if user is not None:
        user = _require_text(user, "target receipt user", limit=32)
        if not _USER_RE.fullmatch(user):
            raise TargetConfigurationError("target receipt user is invalid")

    ssh_port = _require_port(receipt.get("port"), "target receipt port")

    ip = _require_text(receipt.get("ip"), "target receipt address", limit=253)
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        if not _HOST_RE.fullmatch(ip):
            raise TargetConfigurationError(
                "target receipt address is invalid"
            ) from None
    else:
        ip = str(address)

    workdir = _require_text(
        receipt.get("workdir"), "target receipt work directory", limit=220
    )
    if (
        not workdir.startswith("/")
        or workdir.endswith("/")
        or "//" in workdir
        or "\\" in workdir
        or not _WORKDIR_RE.fullmatch(workdir)
    ):
        raise TargetConfigurationError("target receipt work directory is invalid")
    if any(part in {"", ".", ".."} for part in workdir[1:].split("/")):
        raise TargetConfigurationError("target receipt work directory is invalid")

    fingerprint = _require_text(
        receipt.get("host_fingerprint"), "target receipt host fingerprint", limit=64
    )
    if not _FINGERPRINT_RE.fullmatch(fingerprint):
        raise TargetConfigurationError("target receipt host fingerprint is invalid")

    scp_mode = receipt.get("scp_mode")
    if scp_mode not in {"sftp", "legacy"}:
        raise TargetConfigurationError("target receipt SCP mode is invalid")

    data_device = receipt.get("data_device")
    if data_device is not None:
        data_device = _require_text(
            data_device, "target receipt data device", limit=40
        )
        if not _DATA_DEVICE_RE.fullmatch(data_device):
            raise TargetConfigurationError(
                "target receipt data device is invalid"
            )

    vmx = receipt.get("vmx")
    if vmx is not None:
        vmx = _require_text(vmx, "target receipt VMX path", limit=32767)
        if not _VMX_RE.fullmatch(vmx):
            raise TargetConfigurationError("target receipt VMX path is invalid")

    return {
        "alias": alias,
        "user": user,
        "ssh_port": ssh_port,
        "host": ip,
        "workdir": workdir,
        "fingerprint": fingerprint,
        "scp_mode": scp_mode,
        "data_device": data_device,
        "vmx": vmx,
    }


def descriptor_from_receipt(
    receipt: Mapping[str, Any],
    *,
    target_id: str = DEFAULT_TARGET_ID,
    kind: str = "vmware_qnx",
    arch: str = "x86_64",
    qnx_version: str = "8.0.0",
    gateway_port: int = DEFAULT_GATEWAY_PORT,
    enabled: bool = True,
) -> TargetDescriptor:
    """Build one descriptor from a receipt-like mapping (no file or network I/O)."""
    values = _validated_receipt(receipt)
    if kind == "vmware_qnx" and values["vmx"] is None:
        raise TargetConfigurationError(
            "target receipt VMX path is required for a VMware target"
        )
    capabilities = discover_capabilities(receipt)
    return TargetDescriptor(
        target_id=target_id,
        kind=kind,
        arch=arch,
        qnx_version=qnx_version,
        transport="ssh-tcp-forward",
        capabilities=capabilities,
        enabled=enabled,
        endpoint=TargetEndpoint(
            host=values["host"],
            ssh_port=values["ssh_port"],
            gateway_port=_require_port(gateway_port, "target gateway port"),
        ),
        vm_identity=values["vmx"],
        sensor="virtual",
        ssh_alias=values["alias"],
    )


def qemu_descriptor_from_receipt(
    receipt: Mapping[str, Any],
    *,
    target_id: str = "qemu",
    arch: str = "x86_64",
    qnx_version: str = "8.0.0",
    gateway_port: int = DEFAULT_QEMU_GATEWAY_PORT,
) -> TargetDescriptor:
    """Build the separate QEMU descriptor from recorded evidence only.

    The endpoint must be a loopback address because the QEMU guest is reached
    only through a host-side ``hostfwd`` bound to ``127.0.0.1``.  The target is
    enabled only after a recorded boot and an owner-approved host-key pin.
    """
    values = _validated_receipt(receipt)
    if values["vmx"] is not None:
        raise TargetConfigurationError("QEMU target must not claim a VMX identity")
    try:
        loopback = ipaddress.ip_address(values["host"]).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise TargetConfigurationError("QEMU target endpoint must be loopback")
    capabilities = qemu_capabilities(receipt)
    return TargetDescriptor(
        target_id=target_id,
        kind="qemu_qnx",
        arch=arch,
        qnx_version=qnx_version,
        transport="ssh-tcp-forward",
        capabilities=capabilities,
        enabled=bool(
            capabilities["qemu_booted"]
            and capabilities["qemu_host_key_approved"]
        ),
        endpoint=TargetEndpoint(
            host=values["host"],
            ssh_port=values["ssh_port"],
            gateway_port=_require_port(gateway_port, "target gateway port"),
        ),
        vm_identity=None,
        sensor="virtual",
        ssh_alias=values["alias"],
    )


def _load_receipt(path: Path) -> Mapping[str, Any]:
    try:
        size = path.stat().st_size
    except OSError:
        raise TargetConfigurationError("target receipt is unavailable") from None
    if not 0 < size <= _MAX_RECEIPT_BYTES:
        raise TargetConfigurationError("target receipt is empty or too large")
    try:
        data = path.read_bytes()
    except OSError:
        raise TargetConfigurationError("target receipt is unavailable") from None
    if len(data) > _MAX_RECEIPT_BYTES:
        raise TargetConfigurationError("target receipt is too large")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise TargetConfigurationError("target receipt is not UTF-8") from None
    try:
        document = json.loads(text)
    except json.JSONDecodeError:
        raise TargetConfigurationError("target receipt is not valid JSON") from None
    if not isinstance(document, Mapping):
        raise TargetConfigurationError("target receipt is not a JSON object")
    return document


def qemu_descriptor_from_files(
    bringup_path: str | Path,
    approval_path: str | Path | None = None,
    *,
    target_id: str = "qemu",
    gateway_port: int = DEFAULT_QEMU_GATEWAY_PORT,
) -> TargetDescriptor:
    """Load a QEMU bring-up receipt plus optional owner approval.

    A missing, malformed or mismatched approval file can only make capabilities
    false; it never promotes a flag or echoes the fingerprint.
    """
    document = dict(_load_receipt(Path(bringup_path)))
    approved = False
    if approval_path is not None:
        try:
            approval = _load_receipt(Path(approval_path))
        except TargetConfigurationError:
            approval = {}
        fingerprint = approval.get("fingerprint")
        approved = (
            approval.get("approved") is True
            and isinstance(fingerprint, str)
            and fingerprint == document.get("host_fingerprint")
        )
    document["host_key_approved"] = approved
    return qemu_descriptor_from_receipt(
        document, target_id=target_id, gateway_port=gateway_port
    )


def default_registry_from_receipt(
    receipt_path: str | Path,
    *,
    gateway_port: int = DEFAULT_GATEWAY_PORT,
) -> TargetRegistry:
    """Return the compatibility registry for the existing single-VM receipt.

    The result contains exactly one enabled target named ``default``.  Its
    endpoint is the receipt ``ip``/``port`` pair and its gateway port defaults
    to the repository's current ``TARGET_GATEWAY_PORT`` value (``8765``).  Use
    :func:`descriptor_from_receipt` directly for any other target.
    """
    document = _load_receipt(Path(receipt_path))
    descriptor = descriptor_from_receipt(
        document,
        target_id=DEFAULT_TARGET_ID,
        gateway_port=gateway_port,
    )
    return TargetRegistry([descriptor])


# ---------------------------------------------------------------------------
# Per-target isolated state


@dataclass(frozen=True)
class TargetStateLayout:
    """Per-target run namespace and logical stream/report keys.

    ``runs_root`` is the existing ``artifacts/runs`` directory.  The
    ``default`` target keeps that directory unchanged, so a single-VM install
    writes exactly the paths it wrote before this module existed.  Any other
    target is isolated below ``runs_root/<target_id>`` and its event/report
    keys are prefixed with the target id, preventing a cross-target collision.
    """

    runs_root: Path
    target_id: str = DEFAULT_TARGET_ID

    def __post_init__(self) -> None:
        if not isinstance(self.target_id, str) or not _TARGET_ID_RE.fullmatch(
            self.target_id
        ):
            raise TargetConfigurationError("target id is invalid")
        object.__setattr__(self, "runs_root", Path(self.runs_root))

    @property
    def isolated(self) -> bool:
        return self.target_id != DEFAULT_TARGET_ID

    @property
    def root(self) -> Path:
        """Return this target's run directory root."""
        if not self.isolated:
            return self.runs_root
        return self.runs_root / self.target_id

    def run_directory(self, run_id: str) -> Path:
        """Return the run directory; the id must be one safe path component."""
        if not isinstance(run_id, str) or not _RUN_COMPONENT_RE.fullmatch(run_id):
            raise TargetConfigurationError("run id is not a safe path component")
        return self.root / run_id

    def _key(self, run_id: str) -> str:
        if not isinstance(run_id, str) or not _RUN_COMPONENT_RE.fullmatch(run_id):
            raise TargetConfigurationError("run id is not a safe key component")
        if not self.isolated:
            return run_id
        return f"{self.target_id}:{run_id}"

    def event_stream_key(self, run_id: str) -> str:
        """Return the target-scoped logical event stream key."""
        return self._key(run_id)

    def report_key(self, run_id: str) -> str:
        """Return the target-scoped logical report key."""
        return self._key(run_id)
