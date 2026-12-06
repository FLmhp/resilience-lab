"""HOST_ONLY tests for the optional multi-target descriptor and registry.

These tests use synthetic receipt dictionaries that mirror the keys of the
local ``artifacts/env/target-local.json`` receipt.  No real receipt, secret,
host fingerprint, SSH connection, VM or gateway is read or contacted.  A
second QNX VM is not run anywhere in this module.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pytest

from resiliencelab import targets
from resiliencelab.targets import (
    DEFAULT_GATEWAY_PORT,
    DEFAULT_TARGET_ID,
    DuplicateTarget,
    LiveBackendTransport,
    TargetAliasError,
    TargetConfigurationError,
    TargetDescriptor,
    TargetDisabled,
    TargetEndpoint,
    TargetRegistry,
    TargetStateLayout,
    TransportProtocol,
    UnknownTarget,
    adapt_live_backend,
    default_registry_from_receipt,
    descriptor_from_receipt,
    discover_capabilities,
    qemu_capabilities,
    qemu_descriptor_from_files,
    qemu_descriptor_from_receipt,
    sensor_backend,
)

_RUN_ID = "11111111-2222-4333-8444-555555555555"
_OTHER_RUN_ID = "22222222-3333-4444-8555-666666666666"
_SYNTHETIC_FINGERPRINT = "SHA256:" + "A" * 43


def _receipt(**overrides: Any) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "vmx": r"D:\vm-images\VMs\qnx80\qnx80.vmx",
        "ip": "127.0.0.1",
        "alias": "qnx-target",
        "user": "rluser",
        "port": 22,
        "workdir": "/data/rl-volume/resiliencelab",
        "host_fingerprint": _SYNTHETIC_FINGERPRINT,
        "scp_mode": "sftp",
        "data_device": "/dev/hd1t179",
    }
    receipt.update(overrides)
    return receipt


def _descriptor(target_id: str, **overrides: Any) -> TargetDescriptor:
    values: dict[str, Any] = {
        "target_id": target_id,
        "kind": "vmware_qnx",
        "arch": "x86_64",
        "qnx_version": "8.0.0",
        "transport": "ssh-tcp-forward",
        "capabilities": {"ssh": True, "virtual_sensor": True},
        "endpoint": TargetEndpoint("target-a.invalid", 22, DEFAULT_GATEWAY_PORT),
        "vm_identity": r"C:\VMs\qnx-a\qnx-a.vmx",
    }
    values.update(overrides)
    return TargetDescriptor(**values)


# ---------------------------------------------------------------------------
# Registry validation and alias rejection


def test_registry_registers_lists_and_requires_enabled() -> None:
    first = _descriptor("alpha")
    second = _descriptor(
        "beta",
        endpoint=TargetEndpoint("target-b.invalid", 22, DEFAULT_GATEWAY_PORT),
        vm_identity=r"C:\VMs\qnx-b\qnx-b.vmx",
        enabled=False,
    )
    registry = TargetRegistry([first, second])

    assert len(registry) == 2
    assert "alpha" in registry
    assert registry.get("alpha") is first
    assert registry.list() == [first, second]
    assert registry.list(enabled_only=True) == [first]
    assert registry.require("alpha") is first
    with pytest.raises(TargetDisabled):
        registry.require("beta")
    with pytest.raises(UnknownTarget):
        registry.get("missing")


def test_registry_rejects_duplicate_target_id() -> None:
    registry = TargetRegistry([_descriptor("alpha")])
    with pytest.raises(DuplicateTarget):
        registry.register(_descriptor("alpha"))


def test_registry_rejects_same_ssh_endpoint_under_another_id() -> None:
    registry = TargetRegistry([_descriptor("alpha")])
    alias = _descriptor(
        "beta",
        endpoint=TargetEndpoint("target-a.invalid", 22, 9876),
        vm_identity=r"C:\VMs\qnx-b\qnx-b.vmx",
    )
    with pytest.raises(TargetAliasError):
        registry.register(alias)


def test_registry_rejects_same_gateway_endpoint_under_another_id() -> None:
    registry = TargetRegistry([_descriptor("alpha")])
    alias = _descriptor(
        "beta",
        endpoint=TargetEndpoint("target-a.invalid", 2222, DEFAULT_GATEWAY_PORT),
        vm_identity=r"C:\VMs\qnx-b\qnx-b.vmx",
    )
    with pytest.raises(TargetAliasError):
        registry.register(alias)


def test_registry_rejects_same_vm_identity_at_another_address() -> None:
    registry = TargetRegistry([_descriptor("alpha")])
    alias = _descriptor(
        "beta",
        endpoint=TargetEndpoint("target-c.invalid", 22, DEFAULT_GATEWAY_PORT),
        vm_identity=r"C:\VMs\QNX-A\qnx-a.vmx",
    )
    with pytest.raises(TargetAliasError):
        registry.register(alias)


def test_registry_rejects_same_ssh_alias_at_another_address() -> None:
    registry = TargetRegistry([_descriptor("alpha", ssh_alias="qnx-target")])
    alias = _descriptor(
        "beta",
        endpoint=TargetEndpoint("target-d.invalid", 2222, 9876),
        vm_identity=r"C:\VMs\qnx-b\qnx-b.vmx",
        ssh_alias="qnx-target",
    )
    with pytest.raises(TargetAliasError):
        registry.register(alias)


def test_registry_accepts_distinct_targets() -> None:
    registry = TargetRegistry(
        [
            _descriptor("alpha"),
            _descriptor(
                "beta",
                endpoint=TargetEndpoint("target-b.invalid", 22, DEFAULT_GATEWAY_PORT),
                vm_identity=r"C:\VMs\qnx-b\qnx-b.vmx",
            ),
        ]
    )
    assert [item.target_id for item in registry.list()] == ["alpha", "beta"]


def test_registry_validates_target_ids_and_descriptor_fields() -> None:
    with pytest.raises(TargetConfigurationError):
        _descriptor("bad id")
    with pytest.raises(TargetConfigurationError):
        _descriptor("alpha", kind="docker")
    with pytest.raises(TargetConfigurationError):
        _descriptor("alpha", transport="carrier-pigeon")
    with pytest.raises(TargetConfigurationError):
        TargetEndpoint("target-a.invalid", 0, DEFAULT_GATEWAY_PORT)
    with pytest.raises(TargetConfigurationError):
        TargetEndpoint("", 22, DEFAULT_GATEWAY_PORT)
    with pytest.raises(TargetConfigurationError):
        _descriptor("alpha", capabilities={"made_up": True})


def test_descriptor_capabilities_are_read_only() -> None:
    descriptor = _descriptor("alpha")
    assert isinstance(descriptor.capabilities, MappingProxyType)
    with pytest.raises(TypeError):
        descriptor.capabilities["ssh"] = False  # type: ignore[index]


# ---------------------------------------------------------------------------
# Receipt compatibility


def test_default_registry_from_receipt_matches_single_vm_shape(
    tmp_path: Path,
) -> None:
    path = tmp_path / "target-local.json"
    path.write_text(json.dumps(_receipt()), encoding="utf-8")

    registry = default_registry_from_receipt(path)

    assert len(registry) == 1
    descriptor = registry.get(DEFAULT_TARGET_ID)
    assert descriptor.target_id == "default"
    assert descriptor.kind == "vmware_qnx"
    assert descriptor.arch == "x86_64"
    assert descriptor.qnx_version == "8.0.0"
    assert descriptor.transport == "ssh-tcp-forward"
    assert descriptor.enabled is True
    assert descriptor.sensor == "virtual"
    assert descriptor.ssh_alias == "qnx-target"
    assert descriptor.endpoint == TargetEndpoint("127.0.0.1", 22, 8765)
    assert descriptor.vm_identity == r"D:\vm-images\VMs\qnx80\qnx80.vmx"
    assert descriptor.capabilities["sftp"] is True
    assert descriptor.capabilities["pinned_host_key"] is True
    assert descriptor.capabilities["virtual_sensor"] is True
    assert descriptor.capabilities["hardware_sensor"] is False
    # The raw fingerprint is intentionally not retained or rendered.
    assert _SYNTHETIC_FINGERPRINT not in repr(descriptor)


def test_default_registry_from_receipt_keeps_gateway_port_and_disabled_opt_in(
    tmp_path: Path,
) -> None:
    receipt = descriptor_from_receipt(_receipt(), enabled=False)
    assert receipt.enabled is False
    assert receipt.endpoint is not None
    assert receipt.endpoint.gateway_port == DEFAULT_GATEWAY_PORT


def test_receipt_capability_discovery_uses_only_supported_features() -> None:
    capabilities = discover_capabilities(_receipt(scp_mode="legacy"))

    assert set(capabilities) == set(targets.CAPABILITY_KEYS)
    assert all(isinstance(value, bool) for value in capabilities.values())
    assert capabilities["ssh"] is True
    assert capabilities["legacy_scp"] is True
    assert capabilities["sftp"] is False
    assert capabilities["pinned_host_key"] is True
    assert capabilities["vmx_identity"] is True
    assert capabilities["virtual_sensor"] is True
    for unsupported in (
        "resource_manager_sensor",
        "hardware_sensor",
        "trace_export",
        "ham_supervisor",
        "qemu_image_built",
        "qemu_booted",
        "qemu_host_key_candidate",
        "qemu_host_key_approved",
        "qemu_ssh_authenticated",
        "qemu_deployed",
        "qemu_smoke",
        "qemu_c02",
    ):
        assert capabilities[unsupported] is False
    assert _SYNTHETIC_FINGERPRINT not in capabilities


def _qemu_receipt(**overrides: Any) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "ip": "127.0.0.1",
        "alias": "qemu-target",
        "user": "rluser",
        "port": 2222,
        "workdir": "/data/home/rluser/resiliencelab",
        "host_fingerprint": _SYNTHETIC_FINGERPRINT,
        "scp_mode": "sftp",
        "scp_missing": False,
        "image_built": True,
        "booted": True,
        "host_key_candidate": True,
        "host_key_approved": False,
        "ssh_authenticated": False,
        "deployed": False,
        "smoke": False,
        "c02": False,
    }
    receipt.update(overrides)
    return receipt


def test_qemu_descriptor_stays_disabled_until_host_key_approval() -> None:
    descriptor = qemu_descriptor_from_receipt(_qemu_receipt())

    assert descriptor.kind == "qemu_qnx"
    assert descriptor.enabled is False
    assert descriptor.vm_identity is None
    assert descriptor.endpoint == TargetEndpoint(
        "127.0.0.1", 2222, targets.DEFAULT_QEMU_GATEWAY_PORT
    )
    assert descriptor.capabilities["qemu_image_built"] is True
    assert descriptor.capabilities["qemu_booted"] is True
    assert descriptor.capabilities["qemu_host_key_candidate"] is True
    assert descriptor.capabilities["qemu_host_key_approved"] is False
    assert descriptor.capabilities["ssh"] is False
    assert descriptor.capabilities["pinned_host_key"] is False
    assert descriptor.capabilities["vmx_identity"] is False
    assert descriptor.capabilities["virtual_sensor"] is False
    assert _SYNTHETIC_FINGERPRINT not in repr(descriptor)


def test_qemu_descriptor_capabilities_require_evidence_not_strings() -> None:
    claimed = qemu_capabilities(
        _qemu_receipt(host_key_approved="true", ssh_authenticated="true")
    )
    assert claimed["qemu_host_key_approved"] is False
    assert claimed["ssh"] is False

    evidence = qemu_capabilities(
        _qemu_receipt(host_key_approved=True, ssh_authenticated=True, deployed=True)
    )
    assert evidence["ssh"] is True
    assert evidence["sftp"] is True
    assert evidence["pinned_host_key"] is True
    assert evidence["virtual_sensor"] is True
    assert evidence["vmx_identity"] is False
    assert evidence["qemu_c02"] is False


def test_qemu_descriptor_requires_loopback_and_no_vmx() -> None:
    with pytest.raises(TargetConfigurationError):
        qemu_descriptor_from_receipt(_qemu_receipt(ip="target.invalid"))
    with pytest.raises(TargetConfigurationError):
        qemu_descriptor_from_receipt(
            _qemu_receipt(vmx=r"D:\vm-images\VMs\qnx80\qnx80.vmx")
        )


def test_qemu_descriptor_from_files_requires_matching_approval(
    tmp_path: Path,
) -> None:
    bringup = tmp_path / "qemu-bringup.json"
    bringup.write_text(json.dumps(_qemu_receipt()), encoding="utf-8")
    approval = tmp_path / "approval.json"

    missing = qemu_descriptor_from_files(bringup, approval)
    assert missing.enabled is False
    assert missing.capabilities["qemu_host_key_approved"] is False

    approval.write_text(
        json.dumps(
            {
                "approved": True,
                "fingerprint": "SHA256:" + "B" * 43,
                "approver": "owner",
            }
        ),
        encoding="utf-8",
    )
    mismatch = qemu_descriptor_from_files(bringup, approval)
    assert mismatch.enabled is False

    approval.write_text(
        json.dumps(
            {
                "approved": True,
                "fingerprint": _SYNTHETIC_FINGERPRINT,
                "approver": "owner",
            }
        ),
        encoding="utf-8",
    )
    approved = qemu_descriptor_from_files(bringup, approval)
    assert approved.enabled is True
    assert approved.capabilities["qemu_host_key_approved"] is True
    assert approved.capabilities["ssh"] is False
    assert _SYNTHETIC_FINGERPRINT not in repr(approved)


def test_receipt_validation_names_fields_without_echoing_secrets(
    tmp_path: Path,
) -> None:
    secret = "SHA256:this-is-not-a-fingerprint-SECRET"
    path = tmp_path / "target-local.json"
    path.write_text(json.dumps(_receipt(host_fingerprint=secret)), encoding="utf-8")
    with pytest.raises(TargetConfigurationError) as error:
        default_registry_from_receipt(path)
    assert "SECRET" not in str(error.value)


@pytest.mark.parametrize(
    "mutation",
    [
        {"port": 0},
        {"scp_mode": "ftp"},
        {"workdir": "relative/path"},
        {"data_device": "/tmp/not-a-device"},
        {"vmx": "/posix/not-a-vmx"},
        {"host_fingerprint": "not-a-fingerprint"},
    ],
)
def test_receipt_rejects_invalid_fields(mutation: dict[str, Any]) -> None:
    with pytest.raises(TargetConfigurationError):
        descriptor_from_receipt(_receipt(**mutation))


def test_receipt_requires_vmx_for_vmware_and_allows_it_for_hardware() -> None:
    receipt = _receipt()
    receipt.pop("vmx")
    with pytest.raises(TargetConfigurationError):
        descriptor_from_receipt(receipt)
    hardware = descriptor_from_receipt(_receipt(), kind="hardware_qnx")
    assert hardware.vm_identity is not None  # the synthetic receipt still has one
    receipt.pop("data_device", None)
    generic = descriptor_from_receipt(receipt, kind="hardware_qnx")
    assert generic.vm_identity is None
    assert generic.endpoint is not None
    assert generic.endpoint.host == "127.0.0.1"


def test_receipt_reader_rejects_malformed_documents(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    with pytest.raises(TargetConfigurationError):
        default_registry_from_receipt(missing)

    malformed = tmp_path / "malformed.json"
    malformed.write_text("{not json", encoding="utf-8")
    with pytest.raises(TargetConfigurationError):
        default_registry_from_receipt(malformed)

    array = tmp_path / "array.json"
    array.write_text("[]", encoding="utf-8")
    with pytest.raises(TargetConfigurationError):
        default_registry_from_receipt(array)


# ---------------------------------------------------------------------------
# State isolation


def test_default_target_state_is_the_existing_layout(tmp_path: Path) -> None:
    runs = tmp_path / "artifacts" / "runs"
    layout = TargetStateLayout(runs)

    assert layout.isolated is False
    assert layout.root == runs
    assert layout.run_directory(_RUN_ID) == runs / _RUN_ID
    assert layout.event_stream_key(_RUN_ID) == _RUN_ID
    assert layout.report_key(_RUN_ID) == _RUN_ID


def test_second_target_state_is_isolated_and_keyed_independently(
    tmp_path: Path,
) -> None:
    runs = tmp_path / "artifacts" / "runs"
    alpha = TargetStateLayout(runs, "alpha")
    beta = TargetStateLayout(runs, "beta")

    assert alpha.isolated is True
    assert alpha.root == runs / "alpha"
    assert alpha.run_directory(_RUN_ID) == runs / "alpha" / _RUN_ID
    assert beta.run_directory(_RUN_ID) == runs / "beta" / _RUN_ID
    assert alpha.event_stream_key(_RUN_ID) == f"alpha:{_RUN_ID}"
    assert beta.event_stream_key(_RUN_ID) == f"beta:{_RUN_ID}"
    assert alpha.report_key(_RUN_ID) == f"alpha:{_RUN_ID}"
    assert alpha.event_stream_key(_RUN_ID) != beta.event_stream_key(_RUN_ID)
    assert alpha.event_stream_key(_RUN_ID) != alpha.event_stream_key(_OTHER_RUN_ID)


def test_state_layout_rejects_unsafe_components(tmp_path: Path) -> None:
    with pytest.raises(TargetConfigurationError):
        TargetStateLayout(tmp_path, "bad id")
    layout = TargetStateLayout(tmp_path, "alpha")
    with pytest.raises(TargetConfigurationError):
        layout.run_directory("../escape")
    with pytest.raises(TargetConfigurationError):
        layout.event_stream_key("bad/run")


# ---------------------------------------------------------------------------
# Sensor boundary


def test_only_virtual_sensor_backend_is_implemented() -> None:
    virtual = sensor_backend("virtual")
    assert isinstance(virtual, targets.SensorBackend)
    assert virtual.implemented is True
    assert virtual.describe()["available"] is True

    for kind in ("resource-manager", "hardware"):
        backend = sensor_backend(kind)
        assert isinstance(backend, targets.SensorBackend)
        assert backend.implemented is False
        assert backend.describe()["available"] is False
        assert backend.describe()["reason"]
    with pytest.raises(TargetConfigurationError):
        sensor_backend("telepathy")


# ---------------------------------------------------------------------------
# Transport protocol conformance


def test_live_backend_adapter_conforms_without_side_effects() -> None:
    from resiliencelab import live

    backend = live.LiveBackend(
        SimpleNamespace(build_id="synthetic", source_revision="synthetic"),
        None,
        None,
    )
    descriptor = descriptor_from_receipt(_receipt())
    adapter = adapt_live_backend(backend, descriptor)

    assert isinstance(adapter, LiveBackendTransport)
    assert isinstance(adapter, TransportProtocol)
    assert adapter.transport == "ssh-tcp-forward"
    assert adapter.capabilities() == descriptor.capabilities
    # The audited backend predates this boundary: it exposes open/attach, not
    # open_gateway.  The adapter is the documented mapping, not a rewrite.
    assert hasattr(live.LiveBackend, "open")
    assert not hasattr(live.LiveBackend, "open_gateway")


def test_transport_adapter_delegates_to_a_backend() -> None:
    class FakeConnection:
        pass

    class FakeBackend:
        transport = "ssh-tcp-forward"

        def __init__(self) -> None:
            self.opened: list[str] = []
            self.attached: list[str] = []

        def open(self, run_id: str) -> FakeConnection:
            self.opened.append(run_id)
            return FakeConnection()

        def attach(self, run_id: str) -> FakeConnection:
            self.attached.append(run_id)
            return FakeConnection()

        def health(self) -> dict[str, Any]:
            return {"configured": True, "state": "CONNECTED"}

    backend = FakeBackend()
    adapter = LiveBackendTransport(backend, {"ssh": True})

    assert isinstance(adapter, TransportProtocol)
    assert isinstance(adapter.open_gateway(_RUN_ID), FakeConnection)
    assert isinstance(adapter.attach(_RUN_ID), FakeConnection)
    assert backend.opened == [_RUN_ID]
    assert backend.attached == [_RUN_ID]
    assert adapter.health()["state"] == "CONNECTED"
    assert dict(adapter.capabilities()) == {"ssh": True}
