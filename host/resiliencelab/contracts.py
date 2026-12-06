"""Strict v1 contracts shared by the ResilienceLab host and target.

The module owns four frozen surfaces: the experiment DSL, event envelopes,
the single-line JSON protocol and the report document.  Parsing functions are
deliberately strict: unknown keys, duplicate keys, non-finite numbers, unsafe
YAML and non-canonical identifiers are rejected before a model is built.
"""

from __future__ import annotations

import json
import re
import sys
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal, TypeAlias

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    WithJsonSchema,
    field_validator,
    model_validator,
)

__all__ = [
    "AssertionClass",
    "ContractError",
    "CpuLoadFault",
    "Experiment",
    "Fault",
    "Mode",
    "SensorFault",
    "SensorFaultMode",
    "ProtocolMessage",
    "Report",
    "RunState",
    "canonical_config",
    "config_hash",
    "export_schemas",
    "load_experiment_json",
    "load_experiment_yaml",
    "parse_event",
    "parse_frame",
    "schema_for",
    "unprotected_comparison",
    "valid_transition",
]

MAX_FRAME_BYTES = 65_536
I64_MAX = 2**63 - 1
UINT32_MAX = 2**32 - 1

UUID_RE = (
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
IDENT_RE = r"^[a-z][a-z0-9_-]{0,63}$"
SHA256_RE = r"^[0-9a-f]{64}$"
UPPER_CODE_RE = r"^[A-Z][A-Z0-9_]{0,31}$"
SHORT_TEXT_RE = r"^[^\x00-\x1f\x7f]+$"


class ContractError(ValueError):
    """Raised when a contract input is structurally or semantically invalid."""


class _ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _enum_value(enum_type: type[StrEnum]) -> BeforeValidator:
    def coerce(value: Any) -> Any:
        if isinstance(value, enum_type):
            return value
        if isinstance(value, str):
            try:
                return enum_type(value)
            except ValueError as exc:
                raise ValueError(
                    f"invalid {enum_type.__name__}: {value!r}"
                ) from exc
        raise ValueError(f"invalid {enum_type.__name__}: expected a string")

    return BeforeValidator(coerce)


def _strict_int(expected: int) -> BeforeValidator:
    def check(value: Any) -> Any:
        if type(value) is not int or value != expected:
            raise ValueError(f"must be the integer {expected}")
        return value

    return BeforeValidator(check)


def _strict_int_choice(allowed: tuple[int, ...]) -> BeforeValidator:
    def check(value: Any) -> Any:
        if type(value) is not int or value not in allowed:
            raise ValueError(f"must be one of the integers {allowed}")
        return value

    return BeforeValidator(check)


VersionOne = Annotated[Literal[1], _strict_int(1)]
VersionTwo = Annotated[Literal[2], _strict_int(2)]
PeriodUs = Annotated[Literal[10000], _strict_int(10000)]
DeadlineUs = Annotated[Literal[10000], _strict_int(10000)]
MaxSampleAgeUs = Annotated[Literal[60000], _strict_int(60000)]
IpcTimeoutUs = Annotated[Literal[3000, 30000], _strict_int_choice((3000, 30000))]

Uuid = Annotated[str, Field(pattern=UUID_RE)]
Ident = Annotated[str, Field(pattern=IDENT_RE)]
Sha256Hex = Annotated[str, Field(pattern=SHA256_RE)]
NonNeg = Annotated[int, Field(ge=0, le=I64_MAX)]
Positive = Annotated[int, Field(ge=1, le=I64_MAX)]
Signed64 = Annotated[int, Field(ge=-(2**63), le=I64_MAX)]
ShortText = Annotated[str, Field(min_length=1, max_length=256, pattern=SHORT_TEXT_RE)]


def _canonical_decimal(value: Decimal) -> str:
    """Return the contract decimal notation for *value*.

    The input lexeme is already an exact ``Decimal``; trailing fractional
    zeros are removed and exponents are expanded.  ``-0`` becomes ``0``.
    """
    if not value.is_finite():
        raise ValueError("non-finite decimal is not allowed")
    if value == 0:
        return "0"
    sign, digits, exponent = value.as_tuple()
    digit_list = list(digits)
    while len(digit_list) > 1 and digit_list[-1] == 0:
        digit_list.pop()
        exponent += 1
    digit_text = "".join(str(digit) for digit in digit_list)
    if exponent < 0:
        fractional = -exponent
        if fractional > 6:
            raise ValueError("at most six fractional decimal places are allowed")
        if len(digit_text) <= fractional:
            digit_text = "0" * (fractional - len(digit_text) + 1) + digit_text
        text = f"{digit_text[:-fractional]}.{digit_text[-fractional:]}"
    else:
        text = digit_text + "0" * exponent
    return ("-" if sign else "") + text


def _decimal_lexeme(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"invalid decimal literal: {text!r}") from exc
    _canonical_decimal(value)
    return value


def _decimal_value(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise ValueError("assertion value must be a JSON number")
    result = Decimal(value)
    _canonical_decimal(result)
    return result


def _number_value(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise ValueError("value must be a JSON number")
    result = Decimal(value)
    if not result.is_finite():
        raise ValueError("non-finite number is not allowed")
    return result


AssertionValue = Annotated[
    Decimal,
    BeforeValidator(_decimal_value),
    WithJsonSchema({"type": "number"}),
]
NumberValue = Annotated[
    Decimal,
    BeforeValidator(_number_value),
    WithJsonSchema({"type": "number"}),
]


class Mode(StrEnum):
    PROTECTED = "protected"
    UNPROTECTED = "unprotected"


class SourceId(StrEnum):
    SENSOR = "sensor"
    FUSION = "fusion"
    CONTROL = "control"
    SUPERVISOR = "supervisor"
    GATEWAY = "gateway"
    # P1-01 additive source for the registered rl-cpuload worker.
    CPULOAD = "cpuload"


class Service(StrEnum):
    SENSOR = "sensor"
    FUSION = "fusion"
    CONTROL = "control"
    SUPERVISOR = "supervisor"
    # P1-01 additive service for PROCESS_STARTED/PROCESS_EXITED.
    CPULOAD = "cpuload"


class Severity(StrEnum):
    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"


class RunState(StrEnum):
    QUEUED = "QUEUED"
    CONNECTING = "CONNECTING"
    RUNNING = "RUNNING"
    COLLECTING = "COLLECTING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    ABORTED = "ABORTED"
    ERROR = "ERROR"


TERMINAL_STATES = frozenset({RunState.COMPLETED, RunState.ABORTED, RunState.ERROR})
FAILURE_STATES = frozenset({RunState.ABORTED, RunState.ERROR})
LINEAR_TRANSITIONS = {
    RunState.QUEUED: RunState.CONNECTING,
    RunState.CONNECTING: RunState.RUNNING,
    RunState.RUNNING: RunState.COLLECTING,
    RunState.COLLECTING: RunState.VERIFYING,
    RunState.VERIFYING: RunState.COMPLETED,
}


class Verdict(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    INVALID = "INVALID"
    NOT_EVALUATED = "NOT_EVALUATED"


class Op(StrEnum):
    EQ = "=="
    LE = "<="
    GE = ">="
    LT = "<"
    GT = ">"


class Metric(StrEnum):
    DEADLINE_MISS_RATE = "control.deadline_miss_rate"
    VALID_OUTPUT_RATE = "control.valid_output_rate"
    RECOVERY_DURATION_MS = "recovery.duration_ms"
    TELEMETRY_REQUIRED_DROPPED = "telemetry.required_dropped"
    # P1 additive, derived from the same validated events and window rules.
    CONTROL_LATENCY_P95_US = "control.latency_p95_us"
    CONTROL_JITTER_P99_US = "control.jitter_p99_us"
    CONTROL_DEGRADED_RATE = "control.degraded_rate"
    LOAD_MEASURED_PERCENT = "load.measured_percent"


class FaultType(StrEnum):
    PROCESS_CRASH = "process_crash"
    IPC_DELAY = "ipc_delay"
    # P1 additive fault kinds.
    CPU_LOAD = "cpu_load"
    SENSOR_FAULT = "sensor_fault"


class SensorFaultMode(StrEnum):
    """P1-02 bounded virtual-sensor fault modes (additive)."""

    STALE_TIMESTAMP = "stale_timestamp"
    INVALID_STATUS = "invalid_status"
    BOUNDED_VALUE_ANOMALY = "bounded_value_anomaly"
    DELAYED_UPDATE = "delayed_update"


class AssertionClass(StrEnum):
    """FIX-009-style acceptance classification (P1 additive).

    ``required`` assertions gate protected acceptance; ``advisory`` results
    are reported but never fail an unprotected comparison; ``expected_negative``
    marks a negative-control comparison whose measured breaches are expected
    observations, not product failures.
    """

    REQUIRED = "required"
    ADVISORY = "advisory"
    EXPECTED_NEGATIVE = "expected_negative"


class OutputMode(StrEnum):
    NORMAL = "NORMAL"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"


class ServiceState(StrEnum):
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    EXITED = "EXITED"
    RESTARTING = "RESTARTING"
    LATCHED_FAILED = "LATCHED_FAILED"


class EventKind(StrEnum):
    RUN_START = "RUN_START"
    RUN_END = "RUN_END"
    SOURCE_SUMMARY = "SOURCE_SUMMARY"
    PROCESS_STARTED = "PROCESS_STARTED"
    PROCESS_EXITED = "PROCESS_EXITED"
    HEARTBEAT = "HEARTBEAT"
    HEALTH_CHANGED = "HEALTH_CHANGED"
    FAULT_REQUESTED = "FAULT_REQUESTED"
    FAULT_APPLIED = "FAULT_APPLIED"
    FAULT_CLEARED = "FAULT_CLEARED"
    IPC_RESULT = "IPC_RESULT"
    CONTROL_CYCLE = "CONTROL_CYCLE"
    CYCLE_SKIPPED = "CYCLE_SKIPPED"
    FALLBACK_ENTER = "FALLBACK_ENTER"
    FALLBACK_EXIT = "FALLBACK_EXIT"
    RECOVERY_STARTED = "RECOVERY_STARTED"
    RECOVERY_STABLE = "RECOVERY_STABLE"
    RECOVERY_FAILED = "RECOVERY_FAILED"
    TELEMETRY_DROPPED = "TELEMETRY_DROPPED"
    CLEANUP_RESULT = "CLEANUP_RESULT"
    # P1 additive event kinds.
    CPU_LOAD = "CPU_LOAD"
    SENSOR_FAULT = "SENSOR_FAULT"


class AssertionStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    INVALID = "INVALID"


ModeValue = Annotated[Mode, _enum_value(Mode)]
SourceIdValue = Annotated[SourceId, _enum_value(SourceId)]
ServiceValue = Annotated[Service, _enum_value(Service)]
SeverityValue = Annotated[Severity, _enum_value(Severity)]
RunStateValue = Annotated[RunState, _enum_value(RunState)]
VerdictValue = Annotated[Verdict, _enum_value(Verdict)]
OpValue = Annotated[Op, _enum_value(Op)]
MetricValue = Annotated[Metric, _enum_value(Metric)]
FaultTypeValue = Annotated[FaultType, _enum_value(FaultType)]
SensorFaultModeValue = Annotated[SensorFaultMode, _enum_value(SensorFaultMode)]
AssertionClassValue = Annotated[AssertionClass, _enum_value(AssertionClass)]
OutputModeValue = Annotated[OutputMode, _enum_value(OutputMode)]
ServiceStateValue = Annotated[ServiceState, _enum_value(ServiceState)]
AssertionStatusValue = Annotated[AssertionStatus, _enum_value(AssertionStatus)]


class RunSpec(_ContractModel):
    duration_ms: Annotated[int, Field(ge=1, le=60_000)]
    warmup_ms: Annotated[int, Field(ge=0, le=59_999)]
    period_us: PeriodUs
    deadline_us: DeadlineUs
    mode: ModeValue
    ipc_timeout_us: IpcTimeoutUs
    max_sample_age_us: MaxSampleAgeUs

    @model_validator(mode="after")
    def _window(self) -> RunSpec:
        if self.warmup_ms >= self.duration_ms:
            raise ValueError("warmup_ms must be smaller than duration_ms")
        expected_ipc = 3000 if self.mode is Mode.PROTECTED else 30_000
        if self.ipc_timeout_us != expected_ipc:
            raise ValueError(
                f"ipc_timeout_us must be {expected_ipc} for {self.mode.value}"
            )
        return self


class CrashFault(_ContractModel):
    id: Ident
    type: Literal["process_crash"]
    target: Literal["fusion"]
    at_ms: Annotated[int, Field(ge=0, le=59_999)]


class DelayFault(_ContractModel):
    id: Ident
    type: Literal["ipc_delay"]
    target: Literal["fusion"]
    at_ms: Annotated[int, Field(ge=0, le=59_999)]
    delay_ms: Annotated[int, Field(ge=1, le=30)]
    hold_ms: Annotated[int, Field(ge=1, le=2000)]


class CpuLoadFault(_ContractModel):
    """P1-01 bounded, registered CPU load (additive fault variant)."""

    id: Ident
    type: Literal["cpu_load"]
    target: Literal["cpuload"]
    at_ms: Annotated[int, Field(ge=0, le=59_999)]
    intensity_percent: Annotated[int, Field(ge=1, le=100)]
    duration_ms: Annotated[int, Field(ge=1, le=30_000)]


class SensorFault(_ContractModel):
    """P1-02 bounded virtual-sensor fault program (additive variant).

    The supervisor splits ``duration_ms`` into equal sub-windows, one per
    listed mode, in the listed order, then returns to valid samples.
    """

    id: Ident
    type: Literal["sensor_fault"]
    target: Literal["sensor"]
    at_ms: Annotated[int, Field(ge=0, le=59_999)]
    duration_ms: Annotated[int, Field(ge=1, le=5_000)]
    modes: Annotated[
        list[SensorFaultModeValue], Field(min_length=1, max_length=4)
    ]

    @field_validator("modes")
    @classmethod
    def _unique_modes(cls, value: list[SensorFaultMode]) -> list[SensorFaultMode]:
        if len(set(value)) != len(value):
            raise ValueError("sensor fault modes must be unique")
        return value


Fault: TypeAlias = Annotated[
    CrashFault | DelayFault | CpuLoadFault | SensorFault,
    Field(discriminator="type"),
]


class RecoverySpec(_ContractModel):
    restart: bool
    max_restarts: Annotated[int, Field(ge=0, le=3)]
    backoff_ms: Annotated[Literal[100], _strict_int(100)]
    stable_cycles: Annotated[Literal[3], _strict_int(3)]

    @model_validator(mode="after")
    def _restart_bounds(self) -> RecoverySpec:
        if self.restart and not 1 <= self.max_restarts <= 3:
            raise ValueError("restart=true requires max_restarts in 1..3")
        if not self.restart and self.max_restarts != 0:
            raise ValueError("restart=false requires max_restarts=0")
        return self


class Assertion(_ContractModel):
    metric: MetricValue
    op: OpValue
    value: AssertionValue


class Experiment(_ContractModel):
    schema_version: VersionOne
    name: Ident
    workload: Literal["virtual_sdv"]
    seed: Annotated[int, Field(ge=0, le=UINT32_MAX)]
    run: RunSpec
    fault: Fault | None
    recovery: RecoverySpec
    assertions: Annotated[list[Assertion], Field(min_length=1, max_length=4)]

    @model_validator(mode="after")
    def _cross_fields(self) -> Experiment:
        metrics = [assertion.metric for assertion in self.assertions]
        if len(set(metrics)) != len(metrics):
            raise ValueError("assertion metrics must be unique")
        has_recovery_assertion = Metric.RECOVERY_DURATION_MS in metrics
        if self.fault is None and has_recovery_assertion:
            raise ValueError("a no-fault baseline cannot assert recovery.duration_ms")
        if self.run.mode is Mode.UNPROTECTED:
            if self.recovery.restart or self.recovery.max_restarts != 0:
                raise ValueError("restart is disabled for unprotected runs")
            if has_recovery_assertion:
                raise ValueError(
                    "unprotected runs cannot assert recovery.duration_ms"
                )
        if self.fault is not None:
            if not self.run.warmup_ms <= self.fault.at_ms < self.run.duration_ms:
                raise ValueError("fault.at_ms must lie in [warmup_ms, duration_ms)")
            if isinstance(self.fault, DelayFault):
                if self.fault.at_ms + self.fault.hold_ms > self.run.duration_ms:
                    raise ValueError(
                        "fault at_ms + hold_ms must not exceed duration_ms"
                    )
            if isinstance(self.fault, (CpuLoadFault, SensorFault)):
                if self.fault.at_ms + self.fault.duration_ms > self.run.duration_ms:
                    raise ValueError(
                        "fault at_ms + duration_ms must not exceed duration_ms"
                    )
                if self.recovery.restart or self.recovery.max_restarts != 0:
                    raise ValueError(
                        f"{self.fault.type} is a bounded no-restart fault"
                    )
            if isinstance(self.fault, SensorFault):
                if self.fault.duration_ms < 50 * len(self.fault.modes):
                    raise ValueError(
                        "sensor_fault.duration_ms cannot give every mode a "
                        "bounded 50 ms sub-window"
                    )
        return self


# ---------------------------------------------------------------------------
# Events


class RunStartData(_ContractModel):
    config_hash: Sha256Hex
    mode: ModeValue
    start_us: NonNeg
    duration_us: Annotated[int, Field(ge=1, le=60_000_000)]
    expected_sources: Annotated[list[SourceIdValue], Field(min_length=1, max_length=5)]
    environment_id: Ident

    @field_validator("expected_sources")
    @classmethod
    def _unique_sources(cls, value: list[SourceId]) -> list[SourceId]:
        if len(set(value)) != len(value):
            raise ValueError("expected_sources must be unique")
        return value


class SourceSummaryData(_ContractModel):
    first_seq: Positive
    last_seq: Positive
    produced: NonNeg
    dropped: NonNeg
    generation: Positive

    @model_validator(mode="after")
    def _sequence_range(self) -> SourceSummaryData:
        if self.last_seq < self.first_seq:
            raise ValueError("last_seq must be greater than or equal to first_seq")
        return self


class RunEndSummary(SourceSummaryData):
    source_id: SourceIdValue


class RunEndData(_ContractModel):
    status: Annotated[
        Literal[RunState.COMPLETED, RunState.ABORTED, RunState.ERROR],
        _enum_value(RunState),
    ]
    end_us: NonNeg
    cleanup_ok: bool
    expected_cycles: NonNeg
    source_summaries: Annotated[list[RunEndSummary], Field(max_length=5)]


class ProcessStartedData(_ContractModel):
    service: ServiceValue
    generation: Positive
    pid: Positive


class ProcessExitedData(ProcessStartedData):
    exit_status: Signed64


class HeartbeatData(_ContractModel):
    service: ServiceValue
    generation: Positive
    state: ServiceStateValue
    reason: ShortText


class HealthChangedData(HeartbeatData):
    pass


class FaultEventData(_ContractModel):
    fault_id: Ident
    type: FaultTypeValue
    target: Literal["fusion", "sensor", "cpuload"]
    reason: ShortText


class FaultAppliedData(FaultEventData):
    actual_time_us: NonNeg


class IpcResultData(_ContractModel):
    request_id: Uuid
    peer: ServiceValue
    elapsed_us: NonNeg
    result: Annotated[str, Field(pattern=UPPER_CODE_RE)]
    errno: Signed64 | None = None

    @model_validator(mode="after")
    def _errno_matches_result(self) -> IpcResultData:
        if self.result == "OK" and self.errno is not None:
            raise ValueError("errno must be absent when IPC_RESULT.result is OK")
        if self.result != "OK" and self.errno is None:
            raise ValueError("errno is required for a non-OK IPC_RESULT")
        return self


class ControlCycleData(_ContractModel):
    cycle_index: NonNeg
    release_us: NonNeg
    start_us: NonNeg
    finish_us: NonNeg
    deadline_us: NonNeg
    output_mode: OutputModeValue
    output_valid: bool
    request_id: Uuid | None = None
    sample_age_us: NonNeg | None = None
    speed_mm_s: NonNeg | None = None

    @model_validator(mode="after")
    def _degraded_speed(self) -> ControlCycleData:
        if self.output_mode is OutputMode.DEGRADED and self.speed_mm_s != 0:
            raise ValueError("DEGRADED control cycles must report speed_mm_s=0")
        return self


class CycleSkippedData(_ContractModel):
    first_cycle_index: NonNeg
    count: Positive
    reason: ShortText


class FallbackData(_ContractModel):
    reason: ShortText
    service: ServiceValue
    cycle_index: NonNeg


class RecoveryData(_ContractModel):
    service: ServiceValue
    generation: Positive
    reason: ShortText
    fault_id: Ident | None = None


class TelemetryDroppedData(_ContractModel):
    source: SourceIdValue
    count: Positive
    reason: ShortText


class CleanupResultData(_ContractModel):
    remaining_workloads: NonNeg
    active_faults: NonNeg
    status: Annotated[str, Field(pattern=UPPER_CODE_RE)]


class CpuLoadData(_ContractModel):
    """P1-01 cumulative duty measurement from the registered worker."""

    intensity_percent: Annotated[int, Field(ge=1, le=100)]
    window_ms: Annotated[int, Field(ge=0, le=60_000)]
    busy_us: NonNeg
    wall_us: Positive
    measured_percent: NumberValue

    @model_validator(mode="after")
    def _bounded_percent(self) -> CpuLoadData:
        if not (0 <= self.measured_percent <= 100):
            raise ValueError("measured_percent must be within 0..100")
        if self.busy_us > self.wall_us:
            raise ValueError("busy_us must not exceed wall_us")
        return self


class SensorFaultData(_ContractModel):
    """P1-02 transition of one bounded virtual-sensor fault mode."""

    mode: SensorFaultModeValue
    active: bool
    cycle_index: NonNeg
    reason: ShortText


class EventEnvelope(_ContractModel):
    schema_version: VersionOne
    event_id: Annotated[
        str,
        Field(
            pattern=(
                r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
                r"/[a-z][a-z0-9_-]{0,63}/[1-9][0-9]*/[1-9][0-9]*$"
            )
        ),
    ]
    run_id: Uuid
    target_boot_id: Uuid
    source_id: SourceIdValue
    generation: Positive
    seq: Positive
    mono_us: NonNeg
    kind: str
    severity: SeverityValue
    data: Any

    @model_validator(mode="after")
    def _event_identity(self) -> EventEnvelope:
        expected = f"{self.run_id}/{self.source_id.value}/{self.generation}/{self.seq}"
        if self.event_id != expected:
            raise ValueError(f"event_id must be {expected!r}")
        return self


class RunStartEvent(EventEnvelope):
    kind: Literal["RUN_START"]
    data: RunStartData


class RunEndEvent(EventEnvelope):
    kind: Literal["RUN_END"]
    data: RunEndData


class SourceSummaryEvent(EventEnvelope):
    kind: Literal["SOURCE_SUMMARY"]
    data: SourceSummaryData


class ProcessStartedEvent(EventEnvelope):
    kind: Literal["PROCESS_STARTED"]
    data: ProcessStartedData


class ProcessExitedEvent(EventEnvelope):
    kind: Literal["PROCESS_EXITED"]
    data: ProcessExitedData


class HeartbeatEvent(EventEnvelope):
    kind: Literal["HEARTBEAT"]
    data: HeartbeatData


class HealthChangedEvent(EventEnvelope):
    kind: Literal["HEALTH_CHANGED"]
    data: HealthChangedData


class FaultRequestedEvent(EventEnvelope):
    kind: Literal["FAULT_REQUESTED"]
    data: FaultEventData


class FaultAppliedEvent(EventEnvelope):
    kind: Literal["FAULT_APPLIED"]
    data: FaultAppliedData


class FaultClearedEvent(EventEnvelope):
    kind: Literal["FAULT_CLEARED"]
    data: FaultEventData


class IpcResultEvent(EventEnvelope):
    kind: Literal["IPC_RESULT"]
    data: IpcResultData


class ControlCycleEvent(EventEnvelope):
    kind: Literal["CONTROL_CYCLE"]
    data: ControlCycleData

    @model_validator(mode="after")
    def _mono_matches_finish(self) -> ControlCycleEvent:
        if self.mono_us != self.data.finish_us:
            raise ValueError("CONTROL_CYCLE mono_us must equal data.finish_us")
        return self


class CycleSkippedEvent(EventEnvelope):
    kind: Literal["CYCLE_SKIPPED"]
    data: CycleSkippedData


class FallbackEnterEvent(EventEnvelope):
    kind: Literal["FALLBACK_ENTER"]
    data: FallbackData


class FallbackExitEvent(EventEnvelope):
    kind: Literal["FALLBACK_EXIT"]
    data: FallbackData


class RecoveryStartedEvent(EventEnvelope):
    kind: Literal["RECOVERY_STARTED"]
    data: RecoveryData


class RecoveryStableEvent(EventEnvelope):
    kind: Literal["RECOVERY_STABLE"]
    data: RecoveryData


class RecoveryFailedEvent(EventEnvelope):
    kind: Literal["RECOVERY_FAILED"]
    data: RecoveryData


class TelemetryDroppedEvent(EventEnvelope):
    kind: Literal["TELEMETRY_DROPPED"]
    data: TelemetryDroppedData


class CleanupResultEvent(EventEnvelope):
    kind: Literal["CLEANUP_RESULT"]
    data: CleanupResultData


class EventEnvelopeV2(EventEnvelope):
    """Additive v2 envelope used only by the new P1 event kinds.

    Every historical event stays ``schema_version: 1``; a v1-only reader
    therefore parses existing logs unchanged and simply does not know the new
    kinds.
    """

    schema_version: VersionTwo


class CpuLoadEvent(EventEnvelopeV2):
    kind: Literal["CPU_LOAD"]
    data: CpuLoadData


class SensorFaultEvent(EventEnvelopeV2):
    kind: Literal["SENSOR_FAULT"]
    data: SensorFaultData


Event: TypeAlias = Annotated[
    RunStartEvent
    | RunEndEvent
    | SourceSummaryEvent
    | ProcessStartedEvent
    | ProcessExitedEvent
    | HeartbeatEvent
    | HealthChangedEvent
    | FaultRequestedEvent
    | FaultAppliedEvent
    | FaultClearedEvent
    | IpcResultEvent
    | ControlCycleEvent
    | CycleSkippedEvent
    | FallbackEnterEvent
    | FallbackExitEvent
    | RecoveryStartedEvent
    | RecoveryStableEvent
    | RecoveryFailedEvent
    | TelemetryDroppedEvent
    | CleanupResultEvent
    | CpuLoadEvent
    | SensorFaultEvent,
    Field(discriminator="kind"),
]


# ---------------------------------------------------------------------------
# Protocol


class HelloCommand(_ContractModel):
    v: VersionOne
    type: Literal["HELLO"]
    request_id: Uuid
    token: Annotated[str, Field(min_length=1, max_length=256)]
    client_id: Uuid


class PingCommand(_ContractModel):
    v: VersionOne
    type: Literal["PING"]
    request_id: Uuid


class StartRunPayload(_ContractModel):
    config: Experiment
    config_hash: Sha256Hex

    @model_validator(mode="after")
    def _verify_hash(self) -> StartRunPayload:
        if self.config_hash != _hash_experiment(self.config):
            raise ValueError("payload.config_hash does not match payload.config")
        return self


class StartRunCommand(_ContractModel):
    v: VersionOne
    type: Literal["START_RUN"]
    request_id: Uuid
    run_id: Uuid
    payload: StartRunPayload


class GetStatusCommand(_ContractModel):
    v: VersionOne
    type: Literal["GET_STATUS"]
    request_id: Uuid
    run_id: Uuid


class StopRunCommand(_ContractModel):
    v: VersionOne
    type: Literal["STOP_RUN"]
    request_id: Uuid
    run_id: Uuid


class GetEventsPayload(_ContractModel):
    cursor: NonNeg
    limit: Annotated[int, Field(ge=1, le=1000)]


class GetEventsCommand(_ContractModel):
    v: VersionOne
    type: Literal["GET_EVENTS"]
    request_id: Uuid
    run_id: Uuid
    payload: GetEventsPayload


class HelloAck(_ContractModel):
    v: VersionOne
    type: Literal["HELLO_ACK"]
    request_id: Uuid
    boot_id: Uuid
    session_id: Uuid
    qnx_version: ShortText
    capabilities: Annotated[list[Ident], Field(max_length=64)]


class AckResponse(_ContractModel):
    v: VersionOne
    type: Literal["ACK"]
    request_id: Uuid
    run_id: Uuid
    ok: Literal[True]
    status: RunStateValue


class PongResponse(_ContractModel):
    v: VersionOne
    type: Literal["PONG"]
    request_id: Uuid


class ErrorBody(_ContractModel):
    code: Annotated[str, Field(pattern=UPPER_CODE_RE)]
    message: ShortText
    retryable: bool


class ErrorResponse(_ContractModel):
    v: VersionOne
    type: Literal["ERROR"]
    request_id: Uuid
    ok: Literal[False]
    error: ErrorBody
    run_id: Uuid | None = None


class EventFrame(_ContractModel):
    v: VersionOne
    type: Literal["EVENT"]
    request_id: Uuid
    run_id: Uuid
    cursor: NonNeg
    event: Event

    @model_validator(mode="after")
    def _event_run_matches(self) -> EventFrame:
        if self.event.run_id != self.run_id:
            raise ValueError("event.run_id must match the frame run_id")
        return self


class EventsEnd(_ContractModel):
    v: VersionOne
    type: Literal["EVENTS_END"]
    request_id: Uuid
    run_id: Uuid
    next_cursor: NonNeg
    has_more: bool


ProtocolMessage: TypeAlias = Annotated[
    HelloCommand
    | PingCommand
    | StartRunCommand
    | GetStatusCommand
    | StopRunCommand
    | GetEventsCommand
    | HelloAck
    | AckResponse
    | PongResponse
    | ErrorResponse
    | EventFrame
    | EventsEnd,
    Field(discriminator="type"),
]


# ---------------------------------------------------------------------------
# Report


class ReportMetrics(_ContractModel):
    deadline_miss_rate: NumberValue | None = Field(
        alias="control.deadline_miss_rate"
    )
    valid_output_rate: NumberValue | None = Field(alias="control.valid_output_rate")
    recovery_duration_ms: NumberValue | None = Field(alias="recovery.duration_ms")
    required_dropped: NonNeg | None = Field(alias="telemetry.required_dropped")


class ReportWindow(_ContractModel):
    start_us: NonNeg
    duration_ms: Annotated[int, Field(ge=1, le=60_000)]
    warmup_ms: Annotated[int, Field(ge=0, le=59_999)]
    expected_cycles: NonNeg


class ReportSamples(_ContractModel):
    completed_cycles: NonNeg
    skipped_cycles: NonNeg
    latency_samples: NonNeg


class ReportAssertion(_ContractModel):
    metric: MetricValue
    op: OpValue
    expected: AssertionValue
    actual: NumberValue | None
    status: AssertionStatusValue


class EvidenceFile(_ContractModel):
    path: ShortText
    sha256: Sha256Hex

    @field_validator("path")
    @classmethod
    def _relative_path(cls, value: str) -> str:
        path = Path(value)
        if path.is_absolute() or path.drive or ".." in path.parts:
            raise ValueError("evidence path must stay inside the run directory")
        return value


class Report(_ContractModel):
    schema_version: VersionOne
    run_id: Uuid
    config: Experiment
    config_hash: Sha256Hex
    mode: ModeValue
    state: RunStateValue
    verdict: VerdictValue
    environment_id: Ident
    boot_id: Uuid
    window: ReportWindow
    metrics: ReportMetrics
    samples: ReportSamples
    assertions: Annotated[list[ReportAssertion], Field(max_length=4)]
    evidence: Annotated[list[EvidenceFile], Field(max_length=64)]
    verdict_reasons: Annotated[list[ShortText], Field(max_length=64)]

    @model_validator(mode="after")
    def _consistency(self) -> Report:
        if self.config_hash != _hash_experiment(self.config):
            raise ValueError("config_hash does not match config")
        if self.mode is not self.config.run.mode:
            raise ValueError("mode must match config.run.mode")
        metrics = [assertion.metric for assertion in self.assertions]
        if len(set(metrics)) != len(metrics):
            raise ValueError("report assertion metrics must be unique")
        return self


# ---------------------------------------------------------------------------
# Parsing helpers


def _reject_constant(text: str) -> Any:
    raise ContractError(f"non-finite JSON number is not allowed: {text}")


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ContractError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def _loads_strict_json(data: bytes) -> Any:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ContractError(f"input is not valid UTF-8: {exc}") from exc
    if text.startswith("\ufeff"):
        raise ContractError("a UTF-8 BOM is not allowed")
    try:
        return json.loads(
            text,
            object_pairs_hook=_object_without_duplicates,
            parse_float=lambda raw: _decimal_lexeme(raw),
            parse_constant=_reject_constant,
        )
    except ContractError:
        raise
    except (json.JSONDecodeError, ValueError, InvalidOperation) as exc:
        raise ContractError(f"invalid JSON: {exc}") from exc


class _StrictYamlLoader(yaml.SafeLoader):
    """SafeLoader with duplicate-key and deterministic-scalar enforcement."""


_INT_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)$")
_BOOL_TEXT = {"true": True, "false": False}


def _yaml_mapping(
    loader: _StrictYamlLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str):
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "mapping keys must be strings",
                key_node.start_mark,
            )
        if key in result:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"duplicate key {key!r}",
                key_node.start_mark,
            )
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


def _yaml_int(loader: _StrictYamlLoader, node: yaml.Node) -> int:
    text = loader.construct_scalar(node)
    if not _INT_RE.fullmatch(text):
        raise yaml.constructor.ConstructorError(
            None, None, f"integer must use plain decimal notation: {text!r}", node.start_mark
        )
    return int(text, 10)


def _yaml_float(loader: _StrictYamlLoader, node: yaml.Node) -> Decimal:
    text = loader.construct_scalar(node)
    try:
        return _decimal_lexeme(text)
    except ValueError as exc:
        raise yaml.constructor.ConstructorError(
            None, None, str(exc), node.start_mark
        ) from exc


def _yaml_bool(loader: _StrictYamlLoader, node: yaml.Node) -> bool:
    text = loader.construct_scalar(node)
    try:
        return _BOOL_TEXT[text.lower()]
    except KeyError as exc:
        raise yaml.constructor.ConstructorError(
            None, None, f"boolean must be true or false: {text!r}", node.start_mark
        ) from exc


_StrictYamlLoader.add_constructor(
    "tag:yaml.org,2002:map", _yaml_mapping
)
_StrictYamlLoader.add_constructor("tag:yaml.org,2002:int", _yaml_int)
_StrictYamlLoader.add_constructor("tag:yaml.org,2002:float", _yaml_float)
_StrictYamlLoader.add_constructor("tag:yaml.org,2002:bool", _yaml_bool)


def _load_yaml_document(data: bytes) -> Any:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ContractError(f"input is not valid UTF-8: {exc}") from exc
    if text.startswith("\ufeff"):
        raise ContractError("a UTF-8 BOM is not allowed")
    try:
        documents = list(yaml.load_all(text, Loader=_StrictYamlLoader))
    except yaml.YAMLError as exc:
        raise ContractError(f"invalid YAML: {exc}") from exc
    if len(documents) != 1:
        raise ContractError("YAML input must contain exactly one document")
    return documents[0]


def _validate_experiment(value: Any) -> Experiment:
    try:
        return Experiment.model_validate(value)
    except ContractError:
        raise
    except Exception as exc:
        raise ContractError(f"invalid experiment: {exc}") from exc


def load_experiment_json(data: bytes) -> Experiment:
    """Parse and validate an experiment provided as strict JSON bytes."""
    return _validate_experiment(_loads_strict_json(data))


def load_experiment_yaml(data: bytes) -> Experiment:
    """Parse and validate an experiment provided as safe YAML bytes."""
    return _validate_experiment(_load_yaml_document(data))


def _reject_frame_nul_cr(data: bytes) -> None:
    if b"\x00" in data:
        raise ContractError("raw NUL bytes are not allowed")
    if b"\r" in data:
        raise ContractError("raw CR bytes are not allowed")


def parse_frame(data: bytes) -> ProtocolMessage:
    """Parse one protocol frame, enforcing the LF and 64 KiB limits."""
    if len(data) > MAX_FRAME_BYTES:
        raise ContractError(
            f"frame exceeds {MAX_FRAME_BYTES} bytes including LF"
        )
    if not data.endswith(b"\n"):
        raise ContractError("a frame must end with exactly one LF")
    if data.count(b"\n") != 1:
        raise ContractError("a frame must contain exactly one LF")
    _reject_frame_nul_cr(data)
    body = data[:-1]
    if not body:
        raise ContractError("a frame must contain a JSON object")
    try:
        return _PROTOCOL_ADAPTER.validate_python(_loads_strict_json(body))
    except ContractError:
        raise
    except Exception as exc:
        raise ContractError(f"invalid protocol frame: {exc}") from exc


def parse_event(data: bytes) -> Event:
    """Parse one bare event envelope (NDJSON line, optional trailing LF)."""
    if data.endswith(b"\n"):
        data = data[:-1]
    if not data:
        raise ContractError("an event must contain a JSON object")
    _reject_frame_nul_cr(data)
    try:
        return _EVENT_ADAPTER.validate_python(_loads_strict_json(data))
    except ContractError:
        raise
    except Exception as exc:
        raise ContractError(f"invalid event: {exc}") from exc


def valid_transition(from_state: RunState | str, to_state: RunState | str) -> bool:
    """Return whether the v1 run-state machine permits the transition."""
    try:
        source = from_state if isinstance(from_state, RunState) else RunState(from_state)
        target = to_state if isinstance(to_state, RunState) else RunState(to_state)
    except ValueError:
        return False
    if source is target or source in TERMINAL_STATES:
        return False
    if source in FAILURE_STATES:
        return False
    if target in FAILURE_STATES:
        return True
    return LINEAR_TRANSITIONS.get(source) is target


# ---------------------------------------------------------------------------
# Canonical configuration


def _encode_json(value: Any, out: list[str]) -> None:
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, int):
        out.append(str(value))
    elif isinstance(value, Decimal):
        out.append(_canonical_decimal(value))
    elif isinstance(value, StrEnum):
        out.append(json.dumps(value.value, ensure_ascii=True))
    elif isinstance(value, str):
        out.append(json.dumps(value, ensure_ascii=True))
    elif isinstance(value, list):
        out.append("[")
        for index, item in enumerate(value):
            if index:
                out.append(",")
            _encode_json(item, out)
        out.append("]")
    elif isinstance(value, dict):
        out.append("{")
        for index, key in enumerate(sorted(value)):
            if index:
                out.append(",")
            if not isinstance(key, str):
                raise TypeError("canonical JSON object keys must be strings")
            out.append(json.dumps(key, ensure_ascii=True))
            out.append(":")
            _encode_json(value[key], out)
        out.append("}")
    else:
        raise TypeError(f"cannot canonicalise {type(value).__name__}")


def canonical_config(experiment: Experiment) -> bytes:
    """Return the compact, recursively key-sorted UTF-8 config bytes."""
    if not isinstance(experiment, Experiment):
        raise TypeError("canonical_config requires an Experiment")
    parts: list[str] = []
    _encode_json(experiment.model_dump(mode="python"), parts)
    return "".join(parts).encode("utf-8")


def _hash_experiment(experiment: Experiment) -> str:
    return sha256(canonical_config(experiment)).hexdigest()


def config_hash(experiment: Experiment) -> str:
    """Return the lowercase SHA-256 of the canonical experiment config."""
    return _hash_experiment(experiment)


def unprotected_comparison(experiment: Experiment) -> Experiment:
    """Return the deterministic unprotected comparison of *experiment*.

    The original object is never modified.  The recovery assertion is the only
    assertion dropped, as required by the comparison contract.
    """
    if not isinstance(experiment, Experiment):
        raise TypeError("unprotected_comparison requires an Experiment")
    payload = experiment.model_dump(mode="python")
    run = dict(payload["run"])
    run["mode"] = Mode.UNPROTECTED
    run["ipc_timeout_us"] = 30_000
    recovery = dict(payload["recovery"])
    recovery["restart"] = False
    recovery["max_restarts"] = 0
    assertions = [
        assertion
        for assertion in payload["assertions"]
        if assertion["metric"] is not Metric.RECOVERY_DURATION_MS
    ]
    payload.update(
        run=run, recovery=recovery, assertions=assertions, fault=payload["fault"]
    )
    return _validate_experiment(payload)


# ---------------------------------------------------------------------------
# Schemas


_EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)
_PROTOCOL_ADAPTER: TypeAdapter[ProtocolMessage] = TypeAdapter(ProtocolMessage)


def schema_for(name: str) -> dict[str, Any]:
    """Return the Draft 2020-12 schema for one frozen contract surface."""
    targets: dict[str, Any] = {
        "event": Event,
        "experiment": Experiment,
        "protocol": ProtocolMessage,
        "report": Report,
    }
    try:
        target = targets[name]
    except KeyError as exc:
        raise KeyError(f"unknown schema {name!r}; expected one of {sorted(targets)}") from exc
    schema = TypeAdapter(target).json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = f"https://resiliencelab.local/schemas/{name}.schema.json"
    schema["title"] = f"ResilienceLab {name} v1"
    return schema


def export_schemas(directory: str | Path = "schemas") -> list[Path]:
    """Write all frozen schemas as prettified JSON and return their paths."""
    output = Path(directory)
    output.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name in ("event", "experiment", "protocol", "report"):
        path = output / f"{name}.schema.json"
        path.write_text(
            json.dumps(schema_for(name), indent=2, sort_keys=True, ensure_ascii=True)
            + "\n",
            encoding="utf-8",
        )
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] != "export-schemas":
        print(
            "usage: python -m resiliencelab.contracts export-schemas [DIRECTORY]",
            file=sys.stderr,
        )
        return 2
    if len(arguments) > 2:
        print("export-schemas accepts at most one directory", file=sys.stderr)
        return 2
    directory = arguments[1] if len(arguments) == 2 else "schemas"
    for path in export_schemas(directory):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
