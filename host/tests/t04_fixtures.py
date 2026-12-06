"""Synthetic T04 event streams for host-only evidence tests.

The builders in this module produce contract-valid v1 envelopes without any
QNX run.  They are test fixtures only: no production code imports this module.
"""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal
from typing import Any

from resiliencelab import contracts as c

RUN_ID = "d372f099-8a02-4f63-abbb-9be6b4cf6418"
BOOT_ID = "d38984f9-4e5d-461c-a500-debb606a0af2"
T0 = 1_000_000

SOURCES = ["sensor", "control", "fusion", "supervisor"]


def experiment(mode: str = "protected") -> c.Experiment:
    """Return a short crash experiment with the frozen field layout."""
    unprotected = mode == "unprotected"
    assertions: list[dict[str, Any]] = [
        {"metric": "control.deadline_miss_rate", "op": "<=", "value": Decimal("0.01")},
        {"metric": "control.valid_output_rate", "op": ">=", "value": Decimal("0.99")},
        {"metric": "telemetry.required_dropped", "op": "==", "value": 0},
    ]
    if not unprotected:
        assertions.insert(
            2,
            {"metric": "recovery.duration_ms", "op": "<=", "value": 500},
        )
    return c.Experiment(
        schema_version=1,
        name="t04-test",
        workload="virtual_sdv",
        seed=42,
        run={
            "duration_ms": 2000,
            "warmup_ms": 500,
            "period_us": 10000,
            "deadline_us": 10000,
            "mode": mode,
            "ipc_timeout_us": 30000 if unprotected else 3000,
            "max_sample_age_us": 60000,
        },
        fault={
            "id": "crash-1",
            "type": "process_crash",
            "target": "fusion",
            "at_ms": 1000,
        },
        recovery={
            "restart": not unprotected,
            "max_restarts": 0 if unprotected else 3,
            "backoff_ms": 100,
            "stable_cycles": 3,
        },
        assertions=assertions,
    )


def delay_experiment(mode: str = "protected") -> c.Experiment:
    """Return a short ipc_delay experiment with the frozen field layout."""
    unprotected = mode == "unprotected"
    return c.Experiment(
        schema_version=1,
        name="t04-delay-test",
        workload="virtual_sdv",
        seed=42,
        run={
            "duration_ms": 2000,
            "warmup_ms": 500,
            "period_us": 10000,
            "deadline_us": 10000,
            "mode": mode,
            "ipc_timeout_us": 30000 if unprotected else 3000,
            "max_sample_age_us": 60000,
        },
        fault={
            "id": "delay-1",
            "type": "ipc_delay",
            "target": "fusion",
            "at_ms": 1000,
            "delay_ms": 30,
            "hold_ms": 300,
        },
        recovery={
            "restart": False,
            "max_restarts": 0,
            "backoff_ms": 100,
            "stable_cycles": 3,
        },
        assertions=[
            {"metric": "control.deadline_miss_rate", "op": "<=", "value": Decimal("0.01")},
            {"metric": "control.valid_output_rate", "op": ">=", "value": Decimal("0.99")},
            {"metric": "telemetry.required_dropped", "op": "==", "value": 0},
        ],
    )


def _request_id(index: int) -> str:
    return f"00000000-0000-4000-8000-{index:012x}"


class _Builder:
    def __init__(self, model: c.Experiment) -> None:
        self.model = model
        self.seq: dict[tuple[str, int], int] = defaultdict(int)
        self.events: list[dict[str, Any]] = []

    def add(
        self,
        source: str,
        generation: int,
        mono_us: int,
        kind: str,
        data: dict[str, Any],
        severity: str = "INFO",
    ) -> None:
        key = (source, generation)
        self.seq[key] += 1
        sequence = self.seq[key]
        self.events.append(
            {
                "schema_version": 1,
                "event_id": f"{RUN_ID}/{source}/{generation}/{sequence}",
                "run_id": RUN_ID,
                "target_boot_id": BOOT_ID,
                "source_id": source,
                "generation": generation,
                "seq": sequence,
                "mono_us": mono_us,
                "kind": kind,
                "severity": severity,
                "data": data,
            }
        )

    def summary(self, source: str, generation: int, mono_us: int) -> dict[str, Any]:
        last = self.seq[(source, generation)] + 1
        data = {
            "first_seq": 1,
            "last_seq": last,
            "produced": last - 1,
            "dropped": 0,
            "generation": generation,
        }
        self.add(source, generation, mono_us, "SOURCE_SUMMARY", data)
        return {**data, "source_id": source}


def _cycle_data(
    index: int,
    release_us: int,
    finish_us: int,
    mode: str,
    valid: bool,
    request_id: str,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "cycle_index": index,
        "release_us": release_us,
        "start_us": release_us + 50,
        "finish_us": finish_us,
        "deadline_us": release_us + 10_000,
        "output_mode": mode,
        "output_valid": valid,
        "request_id": request_id,
    }
    if mode == "DEGRADED":
        data["speed_mm_s"] = 0
    elif mode == "NORMAL":
        data["speed_mm_s"] = 8000 + (42 + 17 * index) % 2001
    return data


def protected_events(
    model: c.Experiment | None = None, *, pre_fault_fallback: bool = False
) -> list[dict[str, Any]]:
    """Return a valid protected crash log with restart and stable recovery.

    With ``pre_fault_fallback`` the log also carries a balanced transient
    fallback episode during warmup, before the fault.  That is a legal
    load-induced observation and must not trip the fault chain-order check.
    """
    model = model or experiment()
    b = _Builder(model)
    run = model.run
    total = (run.duration_ms * 1000) // run.period_us
    fault_us = T0 + model.fault.at_ms * 1000  # type: ignore[union-attr]
    duration_us = run.duration_ms * 1000

    b.add(
        "supervisor",
        1,
        T0,
        "RUN_START",
        {
            "config_hash": c.config_hash(model),
            "mode": run.mode.value,
            "start_us": T0,
            "duration_us": duration_us,
            "expected_sources": SOURCES,
            "environment_id": "qnx-vm",
        },
    )
    for service, pid in (("sensor", 101), ("control", 102), ("fusion", 103)):
        b.add(
            "supervisor",
            1,
            T0 + 1000,
            "PROCESS_STARTED",
            {"service": service, "generation": 1, "pid": pid},
        )
    if pre_fault_fallback:
        b.add(
            "control",
            1,
            T0 + 100_000,
            "FALLBACK_ENTER",
            {"reason": "stale", "service": "control", "cycle_index": 10},
        )
        b.add(
            "control",
            1,
            T0 + 160_000,
            "FALLBACK_EXIT",
            {"reason": "recovered", "service": "control", "cycle_index": 13},
        )
    for beat in range(20):
        b.add(
            "supervisor",
            1,
            T0 + 50_000 + beat * 50_000,
            "HEARTBEAT",
            {
                "service": "supervisor",
                "generation": 1,
                "state": "RUNNING",
                "reason": "interval",
            },
        )

    b.add(
        "supervisor",
        1,
        fault_us - 1000,
        "FAULT_REQUESTED",
        {
            "fault_id": "crash-1",
            "type": "process_crash",
            "target": "fusion",
            "reason": "scheduled",
        },
    )
    b.add(
        "supervisor",
        1,
        fault_us,
        "FAULT_APPLIED",
        {
            "fault_id": "crash-1",
            "type": "process_crash",
            "target": "fusion",
            "reason": "applied",
            "actual_time_us": fault_us,
        },
    )

    for index in range(total):
        release = T0 + index * run.period_us
        request = _request_id(index)
        if index < 100:
            mode, valid, finish = "NORMAL", True, release + 2000
            result, errno, elapsed = "OK", None, 500
        elif index == 100:
            mode, valid, finish = "DEGRADED", True, release + 3200
            result, errno, elapsed = "TIMEOUT", 110, 3100
        elif index < 110:
            mode, valid, finish = "DEGRADED", True, release + 2000
            result, errno, elapsed = "ERROR", 104, 200
        else:
            mode, valid, finish = "NORMAL", True, release + 2000
            result, errno, elapsed = "OK", None, 500
        if index == 110:
            b.add(
                "supervisor",
                1,
                release - 500,
                "RECOVERY_STARTED",
                {
                    "service": "fusion",
                    "generation": 2,
                    "reason": "backoff",
                    "fault_id": "crash-1",
                },
            )
            b.add(
                "supervisor",
                1,
                release,
                "PROCESS_STARTED",
                {"service": "fusion", "generation": 2, "pid": 204},
            )
        if index == 101:
            b.add(
                "supervisor",
                1,
                fault_us + 4000,
                "PROCESS_EXITED",
                {
                    "service": "fusion",
                    "generation": 1,
                    "pid": 103,
                    "exit_status": 9,
                },
            )
        ipc = {
            "request_id": request,
            "peer": "fusion",
            "elapsed_us": elapsed,
            "result": result,
        }
        if errno is not None:
            ipc["errno"] = errno
        b.add("control", 1, min(finish, release + elapsed), "IPC_RESULT", ipc)
        if index == 100:
            b.add(
                "control",
                1,
                finish - 50,
                "FALLBACK_ENTER",
                {"reason": "ipc_timeout", "service": "control", "cycle_index": index},
            )
        b.add(
            "control",
            1,
            finish,
            "CONTROL_CYCLE",
            {**_cycle_data(index, release, finish, mode, valid, request), "sample_age_us": 1200},
        )
        if index == 112:
            b.add(
                "supervisor",
                1,
                finish + 100,
                "RECOVERY_STABLE",
                {
                    "service": "fusion",
                    "generation": 2,
                    "reason": "three_valid_cycles",
                    "fault_id": "crash-1",
                },
            )
            b.add(
                "control",
                1,
                finish + 200,
                "FALLBACK_EXIT",
                {"reason": "recovered", "service": "control", "cycle_index": index},
            )

    end_us = T0 + duration_us
    b.add(
        "supervisor",
        1,
        end_us,
        "CLEANUP_RESULT",
        {"remaining_workloads": 0, "active_faults": 0, "status": "CLEAN"},
    )
    entries = [
        b.summary("sensor", 1, end_us),
        b.summary("fusion", 2, end_us),
        b.summary("control", 1, end_us),
    ]
    entries.append(b.summary("supervisor", 1, end_us))
    b.add(
        "supervisor",
        1,
        end_us,
        "RUN_END",
        {
            "status": "COMPLETED",
            "end_us": end_us,
            "cleanup_ok": True,
            "expected_cycles": total,
            "source_summaries": entries,
        },
    )
    return b.events


def unprotected_events(model: c.Experiment | None = None) -> list[dict[str, Any]]:
    """Return a valid unprotected crash log: bounded UNAVAILABLE, no restart."""
    model = model or c.unprotected_comparison(experiment())
    b = _Builder(model)
    run = model.run
    total = (run.duration_ms * 1000) // run.period_us
    fault_us = T0 + model.fault.at_ms * 1000  # type: ignore[union-attr]
    duration_us = run.duration_ms * 1000

    b.add(
        "supervisor",
        1,
        T0,
        "RUN_START",
        {
            "config_hash": c.config_hash(model),
            "mode": run.mode.value,
            "start_us": T0,
            "duration_us": duration_us,
            "expected_sources": SOURCES,
            "environment_id": "qnx-vm",
        },
    )
    for service, pid in (("sensor", 101), ("control", 102), ("fusion", 103)):
        b.add(
            "supervisor",
            1,
            T0 + 1000,
            "PROCESS_STARTED",
            {"service": service, "generation": 1, "pid": pid},
        )
    b.add(
        "supervisor",
        1,
        fault_us,
        "FAULT_REQUESTED",
        {
            "fault_id": "crash-1",
            "type": "process_crash",
            "target": "fusion",
            "reason": "scheduled",
        },
    )
    b.add(
        "supervisor",
        1,
        fault_us,
        "FAULT_APPLIED",
        {
            "fault_id": "crash-1",
            "type": "process_crash",
            "target": "fusion",
            "reason": "applied",
            "actual_time_us": fault_us,
        },
    )
    for index in range(total):
        release = T0 + index * run.period_us
        request = _request_id(index)
        if index < 100:
            mode, valid, finish = "NORMAL", True, release + 2000
            result, errno, elapsed = "OK", None, 500
        else:
            mode, valid, finish = "UNAVAILABLE", False, release + 30_500
            result, errno, elapsed = "TIMEOUT", 110, 30_000
        if index == 101:
            b.add(
                "supervisor",
                1,
                fault_us + 4000,
                "PROCESS_EXITED",
                {
                    "service": "fusion",
                    "generation": 1,
                    "pid": 103,
                    "exit_status": 9,
                },
            )
        ipc = {
            "request_id": request,
            "peer": "fusion",
            "elapsed_us": elapsed,
            "result": result,
        }
        if errno is not None:
            ipc["errno"] = errno
        b.add("control", 1, release + elapsed, "IPC_RESULT", ipc)
        b.add(
            "control",
            1,
            finish,
            "CONTROL_CYCLE",
            _cycle_data(index, release, finish, mode, valid, request),
        )

    end_us = T0 + duration_us
    b.add(
        "supervisor",
        1,
        end_us,
        "CLEANUP_RESULT",
        {"remaining_workloads": 0, "active_faults": 0, "status": "CLEAN"},
    )
    entries = [
        b.summary("sensor", 1, end_us),
        b.summary("control", 1, end_us),
        b.summary("supervisor", 1, end_us),
    ]
    b.add(
        "supervisor",
        1,
        end_us,
        "RUN_END",
        {
            "status": "COMPLETED",
            "end_us": end_us,
            "cleanup_ok": True,
            "expected_cycles": total,
            "source_summaries": entries,
        },
    )
    return b.events


def _delay_events(
    model: c.Experiment, protected: bool, *, pre_fault_fallback: bool = False
) -> list[dict[str, Any]]:
    b = _Builder(model)
    run = model.run
    fault = model.fault
    assert isinstance(fault, c.DelayFault)
    total = (run.duration_ms * 1000) // run.period_us
    fault_us = T0 + fault.at_ms * 1000
    clear_us = fault_us + fault.hold_ms * 1000
    duration_us = run.duration_ms * 1000
    delay_us = fault.delay_ms * 1000

    b.add(
        "supervisor",
        1,
        T0,
        "RUN_START",
        {
            "config_hash": c.config_hash(model),
            "mode": run.mode.value,
            "start_us": T0,
            "duration_us": duration_us,
            "expected_sources": SOURCES,
            "environment_id": "qnx-vm",
        },
    )
    for service, pid in (("sensor", 101), ("control", 102), ("fusion", 103)):
        b.add(
            "supervisor",
            1,
            T0 + 1000,
            "PROCESS_STARTED",
            {"service": service, "generation": 1, "pid": pid},
        )
    if pre_fault_fallback:
        b.add(
            "control",
            1,
            T0 + 100_000,
            "FALLBACK_ENTER",
            {"reason": "stale", "service": "control", "cycle_index": 10},
        )
        b.add(
            "control",
            1,
            T0 + 160_000,
            "FALLBACK_EXIT",
            {"reason": "recovered", "service": "control", "cycle_index": 13},
        )
    b.add(
        "supervisor",
        1,
        fault_us - 1000,
        "FAULT_REQUESTED",
        {
            "fault_id": fault.id,
            "type": "ipc_delay",
            "target": "fusion",
            "reason": "scheduled",
        },
    )
    b.add(
        "fusion",
        1,
        fault_us,
        "FAULT_APPLIED",
        {
            "fault_id": fault.id,
            "type": "ipc_delay",
            "target": "fusion",
            "reason": "fault_applied",
            "actual_time_us": fault_us,
        },
    )

    first_window = (fault_us - T0) // run.period_us
    entered = False
    cleared = False
    stable = False
    normal_after_clear = 0
    for index in range(total):
        release = T0 + index * run.period_us
        request = _request_id(index)
        in_window = fault_us <= release < clear_us
        if not cleared and release >= clear_us:
            b.add(
                "fusion",
                1,
                clear_us,
                "FAULT_CLEARED",
                {
                    "fault_id": fault.id,
                    "type": "ipc_delay",
                    "target": "fusion",
                    "reason": "hold_expired",
                },
            )
            cleared = True
        if in_window:
            finish = release + (3200 if protected else 31_000)
            mode = "DEGRADED" if protected else "UNAVAILABLE"
            valid = protected
            elapsed = 3100 if protected else 30_000
            result, errno = "TIMEOUT", 110
        else:
            finish = release + 2000
            mode, valid = "NORMAL", True
            result, errno, elapsed = "OK", None, 500
        if protected and index == first_window and not entered:
            b.add(
                "control",
                1,
                finish - 50,
                "FALLBACK_ENTER",
                {"reason": "ipc_timeout", "service": "control", "cycle_index": index},
            )
            entered = True
        ipc = {
            "request_id": request,
            "peer": "fusion",
            "elapsed_us": elapsed,
            "result": result,
        }
        if errno is not None:
            ipc["errno"] = errno
        b.add("control", 1, min(finish, release + elapsed), "IPC_RESULT", ipc)
        if in_window:
            # Fusion answers the timed-out request late: proof the REPLY
            # phase, not the send, was delayed.
            b.add(
                "fusion",
                1,
                release + delay_us,
                "IPC_RESULT",
                {
                    "request_id": request,
                    "peer": "control",
                    "elapsed_us": delay_us,
                    "result": "LATE_REPLY",
                    "errno": 3,
                },
            )
        b.add(
            "control",
            1,
            finish,
            "CONTROL_CYCLE",
            _cycle_data(index, release, finish, mode, valid, request),
        )
        if protected and cleared and mode == "NORMAL":
            normal_after_clear += 1
            if normal_after_clear == model.recovery.stable_cycles and not stable:
                stable = True
                b.add(
                    "control",
                    1,
                    finish + 100,
                    "RECOVERY_STABLE",
                    {
                        "service": "fusion",
                        "generation": 1,
                        "reason": "stable_cycles_3",
                    },
                )
                b.add(
                    "control",
                    1,
                    finish + 100,
                    "FALLBACK_EXIT",
                    {"reason": "recovered", "service": "control", "cycle_index": index},
                )

    end_us = T0 + duration_us
    b.add(
        "supervisor",
        1,
        end_us,
        "CLEANUP_RESULT",
        {"remaining_workloads": 0, "active_faults": 0, "status": "CLEAN"},
    )
    entries = [
        b.summary("fusion", 1, end_us),
        b.summary("control", 1, end_us),
        b.summary("sensor", 1, end_us),
        b.summary("supervisor", 1, end_us),
    ]
    b.add(
        "supervisor",
        1,
        end_us,
        "RUN_END",
        {
            "status": "COMPLETED",
            "end_us": end_us,
            "cleanup_ok": True,
            "expected_cycles": total,
            "source_summaries": entries,
        },
    )
    return b.events


def delay_protected_events(
    model: c.Experiment | None = None, *, pre_fault_fallback: bool = False
) -> list[dict[str, Any]]:
    """Return a valid protected ipc_delay log: degrade, clear, resume, stable."""
    return _delay_events(
        model or delay_experiment(),
        protected=True,
        pre_fault_fallback=pre_fault_fallback,
    )


def delay_unprotected_events(model: c.Experiment | None = None) -> list[dict[str, Any]]:
    """Return a valid unprotected ipc_delay log: UNAVAILABLE bound, no restart."""
    return _delay_events(model or delay_experiment("unprotected"), protected=False)


def baseline_experiment(mode: str = "protected") -> c.Experiment:
    """Return a short no-fault baseline experiment with the frozen layout."""
    unprotected = mode == "unprotected"
    return c.Experiment(
        schema_version=1,
        name="baseline",
        workload="virtual_sdv",
        seed=42,
        run={
            "duration_ms": 2000,
            "warmup_ms": 500,
            "period_us": 10000,
            "deadline_us": 10000,
            "mode": mode,
            "ipc_timeout_us": 30000 if unprotected else 3000,
            "max_sample_age_us": 60000,
        },
        fault=None,
        recovery={
            "restart": False,
            "max_restarts": 0,
            "backoff_ms": 100,
            "stable_cycles": 3,
        },
        assertions=[
            {"metric": "control.deadline_miss_rate", "op": "<=", "value": Decimal("0.01")},
            {"metric": "control.valid_output_rate", "op": ">=", "value": Decimal("0.99")},
            {"metric": "telemetry.required_dropped", "op": "==", "value": 0},
        ],
    )


def baseline_events(
    model: c.Experiment | None = None, *, startup_unavailable: int = 0
) -> list[dict[str, Any]]:
    """Return a valid fault-free baseline log.

    ``startup_unavailable`` makes the first N control cycles UNAVAILABLE
    (the real Fusion-first-sample startup race); every later cycle is NORMAL.
    """
    model = model or baseline_experiment()
    b = _Builder(model)
    run = model.run
    total = (run.duration_ms * 1000) // run.period_us
    duration_us = run.duration_ms * 1000
    b.add(
        "supervisor",
        1,
        T0,
        "RUN_START",
        {
            "config_hash": c.config_hash(model),
            "mode": run.mode.value,
            "start_us": T0,
            "duration_us": duration_us,
            "expected_sources": SOURCES,
            "environment_id": "qnx-vm",
        },
    )
    for service, pid in (("sensor", 101), ("control", 102), ("fusion", 103)):
        b.add(
            "supervisor",
            1,
            T0 + 1000,
            "PROCESS_STARTED",
            {"service": service, "generation": 1, "pid": pid},
        )
    b.add(
        "supervisor",
        1,
        T0 + 1200,
        "HEALTH_CHANGED",
        {
            "service": "fusion",
            "generation": 1,
            "state": "RUNNING",
            "reason": "started",
        },
    )
    for beat in range(total // 4):
        b.add(
            "supervisor",
            1,
            T0 + 50_000 + beat * 50_000,
            "HEARTBEAT",
            {
                "service": "fusion",
                "generation": 1,
                "state": "RUNNING",
                "reason": "heartbeat_ok",
            },
        )
    for index in range(total):
        release = T0 + index * run.period_us
        finish = release + 500
        request = _request_id(index)
        if index < startup_unavailable:
            mode, valid, result, errno = "UNAVAILABLE", False, "NO_SAMPLE", 11
        else:
            mode, valid, result, errno = "NORMAL", True, "OK", None
        ipc = {
            "request_id": request,
            "peer": "fusion",
            "elapsed_us": 400,
            "result": result,
        }
        if errno is not None:
            ipc["errno"] = errno
        b.add("control", 1, finish, "IPC_RESULT", ipc)
        b.add(
            "control",
            1,
            finish,
            "CONTROL_CYCLE",
            {
                **_cycle_data(index, release, finish, mode, valid, request),
                "sample_age_us": 1200,
            },
        )
    end_us = T0 + duration_us
    for service in ("sensor", "fusion", "control"):
        b.add(
            "supervisor",
            1,
            end_us - 1000,
            "PROCESS_EXITED",
            {"service": service, "generation": 1, "pid": 100, "exit_status": 0},
        )
    b.add(
        "supervisor",
        1,
        end_us,
        "CLEANUP_RESULT",
        {"remaining_workloads": 0, "active_faults": 0, "status": "CLEAN"},
    )
    entries = [
        b.summary("sensor", 1, end_us),
        b.summary("fusion", 1, end_us),
        b.summary("control", 1, end_us),
    ]
    entries.append(b.summary("supervisor", 1, end_us))
    b.add(
        "supervisor",
        1,
        end_us,
        "RUN_END",
        {
            "status": "COMPLETED",
            "end_us": end_us,
            "cleanup_ok": True,
            "expected_cycles": total,
            "source_summaries": entries,
        },
    )
    return b.events


def exhaust_experiment() -> c.Experiment:
    """Return the fixed E04 four-generation budget-exhaustion experiment."""
    return c.Experiment(
        schema_version=1,
        name="fusion-restart-exhaust",
        workload="virtual_sdv",
        seed=42,
        run={
            "duration_ms": 4000,
            "warmup_ms": 500,
            "period_us": 10000,
            "deadline_us": 10000,
            "mode": "protected",
            "ipc_timeout_us": 3000,
            "max_sample_age_us": 60000,
        },
        fault={
            "id": "crash-1",
            "type": "process_crash",
            "target": "fusion",
            "at_ms": 1000,
        },
        recovery={
            "restart": True,
            "max_restarts": 3,
            "backoff_ms": 100,
            "stable_cycles": 3,
        },
        assertions=[
            {"metric": "control.deadline_miss_rate", "op": "<=", "value": Decimal("0.01")},
            {"metric": "control.valid_output_rate", "op": ">=", "value": Decimal("0.99")},
            {"metric": "telemetry.required_dropped", "op": "==", "value": 0},
        ],
    )


def exhaust_events(model: c.Experiment | None = None) -> list[dict[str, Any]]:
    """Return a valid E04 latch log: four generations, then safe degradation."""
    model = model or exhaust_experiment()
    b = _Builder(model)
    run = model.run
    total = (run.duration_ms * 1000) // run.period_us
    duration_us = run.duration_ms * 1000
    fault_us = T0 + model.fault.at_ms * 1000  # type: ignore[union-attr]
    starts = [(1, T0 + 1000), (2, fault_us + 120_000), (3, fault_us + 520_000),
              (4, fault_us + 920_000)]
    exits = [(1, fault_us), (2, fault_us + 420_000), (3, fault_us + 820_000),
             (4, fault_us + 1_220_000)]
    b.add(
        "supervisor",
        1,
        T0,
        "RUN_START",
        {
            "config_hash": c.config_hash(model),
            "mode": "protected",
            "start_us": T0,
            "duration_us": duration_us,
            "expected_sources": SOURCES,
            "environment_id": "qnx-vm",
        },
    )
    for service, pid in (("sensor", 101), ("control", 102), ("fusion", 103)):
        b.add(
            "supervisor",
            1,
            T0 + 1000,
            "PROCESS_STARTED",
            {"service": service, "generation": 1, "pid": pid},
        )
    b.add(
        "supervisor",
        1,
        T0 + 1100,
        "FAULT_REQUESTED",
        {
            "fault_id": "crash-1",
            "type": "process_crash",
            "target": "fusion",
            "reason": "fault_scheduled",
        },
    )
    b.add(
        "supervisor",
        1,
        fault_us,
        "FAULT_APPLIED",
        {
            "fault_id": "crash-1",
            "type": "process_crash",
            "target": "fusion",
            "reason": "fault_applied",
            "actual_time_us": fault_us,
        },
    )
    for generation, started_us in starts[1:]:
        b.add(
            "supervisor",
            1,
            started_us,
            "PROCESS_STARTED",
            {"service": "fusion", "generation": generation, "pid": 200 + generation},
        )
        b.add(
            "supervisor",
            1,
            started_us + 10_000,
            "RECOVERY_STARTED",
            {
                "service": "fusion",
                "generation": generation,
                "reason": "restart_backoff",
                "fault_id": "crash-1",
            },
        )
        b.add(
            "supervisor",
            1,
            started_us + 20_000,
            "HEALTH_CHANGED",
            {
                "service": "fusion",
                "generation": generation,
                "state": "RUNNING",
                "reason": "started",
            },
        )
    for generation, exit_us in exits:
        b.add(
            "supervisor",
            1,
            exit_us,
            "PROCESS_EXITED",
            {"service": "fusion", "generation": generation, "pid": 100 + generation,
             "exit_status": 9},
        )
        b.add(
            "supervisor",
            1,
            exit_us,
            "HEALTH_CHANGED",
            {
                "service": "fusion",
                "generation": generation,
                "state": "EXITED" if generation < 4 else "LATCHED_FAILED",
                "reason": "heartbeat_missed" if generation == 4 else "process_exit",
            },
        )
    b.add(
        "supervisor",
        1,
        fault_us + 1_220_000,
        "RECOVERY_FAILED",
        {
            "service": "fusion",
            "generation": 4,
            "reason": "budget_exhausted",
            "fault_id": "crash-1",
        },
    )
    for index in range(total):
        release = T0 + index * run.period_us
        finish = release + 500
        degraded = release >= fault_us
        mode = "DEGRADED" if degraded else "NORMAL"
        b.add(
            "control",
            1,
            finish,
            "CONTROL_CYCLE",
            {
                **_cycle_data(index, release, finish, mode, True, _request_id(index)),
                "sample_age_us": 1200,
            },
        )
        if index == (fault_us - T0) // run.period_us:
            b.add(
                "control",
                1,
                finish + 100,
                "FALLBACK_ENTER",
                {"reason": "fusion_exit", "service": "control", "cycle_index": index},
            )
    end_us = T0 + duration_us
    for service in ("sensor", "control"):
        b.add(
            "supervisor",
            1,
            end_us - 1000,
            "PROCESS_EXITED",
            {"service": service, "generation": 1, "pid": 100, "exit_status": 0},
        )
    b.add(
        "supervisor",
        1,
        end_us,
        "CLEANUP_RESULT",
        {"remaining_workloads": 0, "active_faults": 0, "status": "CLEAN"},
    )
    entries = [
        b.summary("sensor", 1, end_us),
        b.summary("fusion", 4, end_us),
        b.summary("control", 1, end_us),
    ]
    entries.append(b.summary("supervisor", 1, end_us))
    b.add(
        "supervisor",
        1,
        end_us,
        "RUN_END",
        {
            "status": "COMPLETED",
            "end_us": end_us,
            "cleanup_ok": True,
            "expected_cycles": total,
            "source_summaries": entries,
        },
    )
    return b.events


def wire(events: list[dict[str, Any]]) -> bytes:
    """Encode events as strict LF-delimited JSON."""
    return ("\n".join(json.dumps(event, separators=(",", ":")) for event in events) + "\n").encode(
        "utf-8"
    )


def yaml_text(mode: str = "protected") -> str:
    """Render the fixture experiment as strict-expression YAML."""
    model = experiment(mode)
    run = model.run
    fault = model.fault
    assert isinstance(fault, c.CrashFault)
    lines = [
        "schema_version: 1",
        f"name: {model.name}",
        "workload: virtual_sdv",
        f"seed: {model.seed}",
        "run:",
        f"  duration_ms: {run.duration_ms}",
        f"  warmup_ms: {run.warmup_ms}",
        f"  period_us: {run.period_us}",
        f"  deadline_us: {run.deadline_us}",
        f"  mode: {run.mode.value}",
        f"  ipc_timeout_us: {run.ipc_timeout_us}",
        f"  max_sample_age_us: {run.max_sample_age_us}",
        "fault:",
        f"  id: {fault.id}",
        "  type: process_crash",
        "  target: fusion",
        f"  at_ms: {fault.at_ms}",
        "recovery:",
        f"  restart: {'true' if model.recovery.restart else 'false'}",
        f"  max_restarts: {model.recovery.max_restarts}",
        f"  backoff_ms: {model.recovery.backoff_ms}",
        f"  stable_cycles: {model.recovery.stable_cycles}",
        "assertions:",
    ]
    for assertion in model.assertions:
        lines.extend(
            (
                f"  - metric: {assertion.metric.value}",
                f'    op: "{assertion.op.value}"',
                f"    value: {format(assertion.value, 'f')}",
            )
        )
    return "\n".join(lines) + "\n"


def delay_yaml_text(mode: str = "protected") -> str:
    """Render the delay fixture experiment as strict-expression YAML."""
    model = delay_experiment(mode)
    run = model.run
    fault = model.fault
    assert isinstance(fault, c.DelayFault)
    lines = [
        "schema_version: 1",
        f"name: {model.name}",
        "workload: virtual_sdv",
        f"seed: {model.seed}",
        "run:",
        f"  duration_ms: {run.duration_ms}",
        f"  warmup_ms: {run.warmup_ms}",
        f"  period_us: {run.period_us}",
        f"  deadline_us: {run.deadline_us}",
        f"  mode: {run.mode.value}",
        f"  ipc_timeout_us: {run.ipc_timeout_us}",
        f"  max_sample_age_us: {run.max_sample_age_us}",
        "fault:",
        f"  id: {fault.id}",
        "  type: ipc_delay",
        "  target: fusion",
        f"  at_ms: {fault.at_ms}",
        f"  delay_ms: {fault.delay_ms}",
        f"  hold_ms: {fault.hold_ms}",
        "recovery:",
        f"  restart: {'true' if model.recovery.restart else 'false'}",
        f"  max_restarts: {model.recovery.max_restarts}",
        f"  backoff_ms: {model.recovery.backoff_ms}",
        f"  stable_cycles: {model.recovery.stable_cycles}",
        "assertions:",
    ]
    for assertion in model.assertions:
        lines.extend(
            (
                f"  - metric: {assertion.metric.value}",
                f'    op: "{assertion.op.value}"',
                f"    value: {format(assertion.value, 'f')}",
            )
        )
    return "\n".join(lines) + "\n"


def remove_event(
    events: list[dict[str, Any]],
    kind: str,
    source: str | None = None,
    **fields: Any,
) -> list[dict[str, Any]]:
    """Remove one event and renumber its source so the log stays contiguous."""
    target = next(
        event
        for event in events
        if event["kind"] == kind
        and (source is None or event["source_id"] == source)
        and all(event["data"].get(key) == value for key, value in fields.items())
    )
    source = target["source_id"]
    generation = target["generation"]
    events.remove(target)
    sequence = 0
    for event in events:
        if event["source_id"] != source or event["generation"] != generation:
            continue
        sequence += 1
        event["seq"] = sequence
        event["event_id"] = f"{RUN_ID}/{source}/{generation}/{sequence}"
    summary = next(
        event
        for event in events
        if event["kind"] == "SOURCE_SUMMARY"
        and event["source_id"] == source
        and event["generation"] == generation
    )
    summary["data"]["last_seq"] = summary["seq"]
    summary["data"]["produced"] = summary["seq"] - 1
    entry = next(
        item
        for item in find(events, "RUN_END")["data"]["source_summaries"]
        if item["source_id"] == source
    )
    entry["last_seq"] = summary["seq"]
    entry["produced"] = summary["seq"] - 1
    return events


def insert_supervisor(
    events: list[dict[str, Any]], kind: str, data: dict[str, Any], mono_us: int
) -> list[dict[str, Any]]:
    """Insert one supervisor event before its summary and renumber that source."""
    index = next(
        position
        for position, event in enumerate(events)
        if event["kind"] == "SOURCE_SUMMARY" and event["source_id"] == "supervisor"
    )
    summary = events[index]
    new_sequence = summary["seq"]
    for event in events[index:]:
        if event["source_id"] != "supervisor":
            continue
        event["seq"] += 1
        event["event_id"] = (
            f"{RUN_ID}/supervisor/{event['generation']}/{event['seq']}"
        )
    events.insert(
        index,
        {
            "schema_version": 1,
            "event_id": f"{RUN_ID}/supervisor/1/{new_sequence}",
            "run_id": RUN_ID,
            "target_boot_id": BOOT_ID,
            "source_id": "supervisor",
            "generation": 1,
            "seq": new_sequence,
            "mono_us": mono_us,
            "kind": kind,
            "severity": "INFO",
            "data": data,
        },
    )
    summary["data"]["last_seq"] += 1
    summary["data"]["produced"] += 1
    run_end = next(event for event in events if event["kind"] == "RUN_END")
    entry = next(
        item
        for item in run_end["data"]["source_summaries"]
        if item["source_id"] == "supervisor"
    )
    entry["last_seq"] += 1
    entry["produced"] += 1
    return events


def find(
    events: list[dict[str, Any]],
    kind: str,
    **fields: Any,
) -> dict[str, Any]:
    """Return the first event matching a kind and data fields."""
    for event in events:
        if event["kind"] != kind:
            continue
        if all(event["data"].get(key) == value for key, value in fields.items()):
            return event
    raise AssertionError(f"no {kind} event matching {fields}")


__all__ = [
    "BOOT_ID",
    "RUN_ID",
    "SOURCES",
    "T0",
    "delay_experiment",
    "delay_protected_events",
    "delay_unprotected_events",
    "delay_yaml_text",
    "experiment",
    "find",
    "insert_supervisor",
    "protected_events",
    "remove_event",
    "unprotected_events",
    "wire",
    "yaml_text",
]
