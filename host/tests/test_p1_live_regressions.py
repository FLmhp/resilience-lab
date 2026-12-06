"""HOST_ONLY regressions for the first live P1 attempt (build 20261206T071926Z).

The files under ``fixtures/p1_live_20261206T071926Z/`` are the verbatim
offending lines cut from the real run logs, plus one clearly-named expected
line for the corrected emitter output.  They are evidence shapes for the host
contract, not a complete run; nothing here claims live QNX behaviour.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from resiliencelab import contracts as c

FIXTURES = Path(__file__).parent / "fixtures" / "p1_live_20261206T071926Z"


def _lines(name: str) -> list[bytes]:
    data = (FIXTURES / name).read_bytes()
    return [line for line in data.splitlines() if line]


def test_live_cpuload_process_events_are_rejected_as_unknown_service() -> None:
    """The emitter named the cpuload child 'unknown'; the host must reject it.

    Widening Service to accept 'unknown' would hide the emitter defect, so this
    regression pins the real raw lines to a contract failure.
    """
    started, exited = _lines("cpu-load-process-events.ndjson")
    for raw in (started, exited):
        with pytest.raises(c.ContractError) as caught:
            c.parse_event(raw)
        assert "'unknown'" in str(caught.value)
    assert {service.value for service in c.Service} == {
        "sensor",
        "fusion",
        "control",
        "supervisor",
        "cpuload",
    }


def test_live_cpuload_process_events_parse_with_the_contract_service() -> None:
    """The corrected SERVICE_CODE emits 'cpuload' on the unchanged v1 envelope."""
    started, exited = _lines("cpu-load-process-events-expected.ndjson")
    started_event = c.parse_event(started)
    exited_event = c.parse_event(exited)
    assert started_event.kind == "PROCESS_STARTED"
    assert exited_event.kind == "PROCESS_EXITED"
    assert started_event.data.service is c.Service.CPULOAD
    assert exited_event.data.service is c.Service.CPULOAD
    assert started_event.schema_version == 1


def test_live_sensor_fault_logs_the_generic_no_sample_fallback() -> None:
    """The real protected log entered fallback as 'no_sample', not the mode.

    Sensor's stale_timestamp fault was injected, so the protected verifier
    requires the exact 'stale_timestamp' reason; Fusion dropped the injected
    fault kind in its SampleSlot cache and Control only saw NO_SAMPLE.
    """
    sensor_fault, ipc_result, fallback_enter, fallback_exit = _lines(
        "sensor-fault-fallback-events.ndjson"
    )
    fault = c.parse_event(sensor_fault)
    ipc = c.parse_event(ipc_result)
    enter = c.parse_event(fallback_enter)
    exit_event = c.parse_event(fallback_exit)
    assert fault.data.mode is c.SensorFaultMode.STALE_TIMESTAMP
    assert fault.data.reason == "stale_timestamp"
    assert ipc.data.result == "NO_SAMPLE"
    assert enter.data.reason == "no_sample"
    assert enter.data.reason != fault.data.reason
    assert exit_event.data.reason == "recovered"
