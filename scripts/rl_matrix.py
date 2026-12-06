"""T10 live matrix runner for ResilienceLab.

The matrix is a fixed, allowlisted sequence of real QNX runs over the pinned
SSH deployment.  Every core case (B01/B02/C01/C02/D01/D02) is repeated for the
requested number of rounds in the plan's fixed alternating order; N01 and
E01-E05 are executed once per matrix.  Raw evidence is downloaded per run,
the host verifier recomputes the verdict from the guest NDJSON, and the bundle
keeps the raw per-round values, cross-round median/range, failures and
INVALIDs.  A PILOT matrix is explicitly labelled and is not G3 evidence.
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import uuid4

import rl_target as target
from rl_evidence import Evidence, write_json

from resiliencelab import contracts as host_contracts
from resiliencelab import orchestrator as host_orchestrator
from resiliencelab.evidence import verify_run

ROOT = Path(__file__).resolve().parent.parent
MATRIX_ROOT = Path("artifacts/matrix")
PARAMETERS_DOC = Path("docs/T10_PERFORMANCE_PARAMETERS.md")
MIN_FREE_KB = 8192
REST_SECONDS = 5.0
RUN_TIMEOUT_S = 75
POLICY_FIFO = 1
RETENTION_BUSY = 75
RETENTION_UNSAFE = 66
RETENTION_MARKER = "RL_RETENTION_OK"
CORE_ORDER = ("B01", "B02", "C01", "C02", "D01", "D02")
EXTRA_ORDER = ("N01", "E01", "E02", "E03", "E04", "E05")
ALL_CASES = (*CORE_ORDER, *EXTRA_ORDER)


@dataclass(frozen=True)
class MatrixCase:
    """One frozen matrix row mapped to an experiment file and a run mode."""

    case: str
    scenario: str
    experiment: str
    protected_hash: str
    mode: str
    preset: str


MATRIX_CASES = {
    "B01": MatrixCase(
        "B01", "baseline", "experiments/baseline.yaml",
        "355121f63820a1b91006bc05b02daceb24498fb7208c3ac015d46cbb0620099b",
        "protected", "baseline-events",
    ),
    "B02": MatrixCase(
        "B02", "baseline", "experiments/baseline.yaml",
        "355121f63820a1b91006bc05b02daceb24498fb7208c3ac015d46cbb0620099b",
        "unprotected", "baseline-events",
    ),
    "C01": MatrixCase(
        "C01", "fusion-crash", "experiments/fusion-crash.yaml",
        "7c3fe4cb4bbd52131e1a30e805001ac702773ec345ab400be383fa2b57ef275f",
        "unprotected", "fusion-crash",
    ),
    "C02": MatrixCase(
        "C02", "fusion-crash", "experiments/fusion-crash.yaml",
        "7c3fe4cb4bbd52131e1a30e805001ac702773ec345ab400be383fa2b57ef275f",
        "protected", "fusion-crash",
    ),
    "D01": MatrixCase(
        "D01", "fusion-delay", "experiments/fusion-delay.yaml",
        "23fb1fc9771562ab6b7ae89f26922f6b397f9dfb072e13790b2b830225de525c",
        "unprotected", "fusion-delay",
    ),
    "D02": MatrixCase(
        "D02", "fusion-delay", "experiments/fusion-delay.yaml",
        "23fb1fc9771562ab6b7ae89f26922f6b397f9dfb072e13790b2b830225de525c",
        "protected", "fusion-delay",
    ),
    "E04": MatrixCase(
        "E04", "fusion-restart-exhaust", "experiments/fusion-restart-exhaust.yaml",
        "087d27874257618f2860a151facbd7c40edf92058e821acc3091736c8eff1678",
        "protected", "fusion-restart-exhaust",
    ),
}
C02_EXPERIMENT = "experiments/fusion-crash.yaml"
BASELINE_EXPERIMENT = "experiments/baseline.yaml"
EXHAUST_EXPERIMENT = "experiments/fusion-restart-exhaust.yaml"


class MatrixBlocked(RuntimeError):
    """The live matrix cannot continue without a new environment decision."""


def _utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_sha(path: Path, destination: Path) -> str:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, destination)
    return _sha(destination)


def _runs_listing() -> str:
    """List safe run entries; a fresh release can have no runs directory yet."""
    return (
        f"if [ -L runs ] || {{ [ -e runs ] && [ ! -d runs ]; }}; then exit {RETENTION_UNSAFE}; fi; "
        "if [ -d runs ]; then ls runs; fi"
    )


def _process_listing(release: str) -> str:
    return (
        f"cd {target._sh_quote(release)} || exit 69; "
        "processes=$(pidin 2>/dev/null) || exit 69; "
        "if printf '%s\\n' \"$processes\" | "
        "grep -E 'rl-(sensor|fusion|control|supervisor|gateway)' >/dev/null 2>&1; then "
    )


def _retention_command(release: str) -> str:
    """Check that the guest is idle and list run entries without writing."""
    return (
        _process_listing(release)
        + f"echo RL_RETENTION_BUSY; exit {RETENTION_BUSY}; fi; "
        + f"echo {RETENTION_MARKER}; "
        + _runs_listing()
    )


def _pidin_command(release: str) -> str:
    return _process_listing(release) + "echo RL_BUSY; else echo RL_IDLE; fi"


def _verify_retained(
    evidence: Evidence, spec: target.LiveTargetSpec
) -> dict[str, Any]:
    """Prove the project is idle and count guest runs without deleting any."""
    run = target._run_remote(
        evidence,
        spec.target,
        _retention_command(spec.release),
        stage="T10",
        label="matrix-retention-check",
        release=spec.release,
        timeout=60,
    )
    if run.timed_out or run.code is None:
        raise MatrixBlocked("guest retention check did not complete")
    if run.code == RETENTION_BUSY:
        raise MatrixBlocked(
            "an rl-* process is still running; no experiment was started"
        )
    if run.code == RETENTION_UNSAFE:
        raise MatrixBlocked("the guest runs path is not a plain directory")
    lines = [line.strip() for line in run.stdout.splitlines() if line.strip()]
    if run.code != 0 or RETENTION_MARKER not in lines:
        raise MatrixBlocked(f"guest retention check exited {run.code}")
    marker_index = lines.index(RETENTION_MARKER)
    retained = lines[marker_index + 1 :]
    return {
        "mode": "read_only",
        "deletes_guest_runs": False,
        "retained_entries": len(retained),
        "exit_code": run.code,
        "stdout": run.stdout.strip(),
        "evidence": run.path,
    }


def _wait_idle(
    evidence: Evidence, spec: target.LiveTargetSpec, timeout: float = 45.0
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = target._run_remote(
            evidence,
            spec.target,
            _pidin_command(spec.release),
            stage="T10",
            label="matrix-idle-check",
            release=spec.release,
            timeout=30,
        )
        if run.code == 0 and "RL_IDLE" in run.stdout:
            return
        time.sleep(1.0)
    raise MatrixBlocked("project rl-* processes did not exit before evidence collection")


def _space(evidence: Evidence, spec: target.LiveTargetSpec) -> dict[str, Any]:
    """Require the retained-run free-space reserve."""
    space = target._read_data_space(
        evidence, spec.target, spec.release, stage="T10"
    )
    if not space.ok:
        raise MatrixBlocked(
            f"guest /data space check failed: {space.reason or 'unusable df result'}"
        )
    available = space.available_kb
    if available is None or available < MIN_FREE_KB:
        shown = "unknown" if available is None else str(available)
        raise MatrixBlocked(
            f"guest /data has {shown} KiB free; {MIN_FREE_KB} KiB "
            "required; the next experiment is refused"
        )
    return space.to_dict()


def _load_experiment(case: MatrixCase) -> host_contracts.Experiment:
    path = ROOT / case.experiment
    experiment = host_contracts.load_experiment_yaml(path.read_bytes())
    if (
        experiment.name != case.scenario
        or host_contracts.config_hash(experiment) != case.protected_hash
    ):
        raise MatrixBlocked(f"{case.experiment} is not the frozen {case.scenario} preset")
    return experiment


def _payload_model(
    case: MatrixCase, experiment: host_contracts.Experiment
) -> host_contracts.Experiment:
    if case.mode == "unprotected":
        return host_contracts.unprotected_comparison(experiment)
    return experiment


_SCHED_RE = re.compile(
    r"service=(?P<service>sensor|fusion|control)\b.*?"
    r"requested_priority=(?P<requested>-?\d+) "
    r"policy=(?P<policy>-?\d+) "
    r"priority=(?P<priority>-?\d+) "
    r"sched_error=(?P<error>-?\d+)"
)


def _scheduler_facts(log_text: str) -> list[dict[str, Any]]:
    facts = []
    for match in _SCHED_RE.finditer(log_text):
        facts.append(
            {
                "service": match.group("service"),
                "requested_priority": int(match.group("requested")),
                "policy": int(match.group("policy")),
                "priority": int(match.group("priority")),
                "sched_error": int(match.group("error")),
            }
        )
    return facts


def _scheduler_ok(facts: list[dict[str, Any]]) -> bool:
    control = [item for item in facts if item["service"] == "control"]
    return bool(control) and all(
        item["policy"] == POLICY_FIFO
        and item["sched_error"] == 0
        and item["priority"] == item["requested_priority"]
        for item in control
    )


def _download_supervisor_log(
    evidence: Evidence, spec: target.LiveTargetSpec, run_id: str, destination: Path
) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise MatrixBlocked("supervisor log destination already exists")
    run, _ = target._scp_transfer(
        evidence,
        spec.target,
        f"{spec.target.alias}:{spec.release}/runs/{run_id}.supervisor.log",
        str(destination),
        label="matrix-download-supervisor-log",
        legacy=spec.scp_mode == "legacy",
        release=spec.release,
    )
    if run.timed_out or run.code is None:
        raise MatrixBlocked("supervisor log download timed out")
    if run.code == 255:
        raise MatrixBlocked("SCP transport failed during supervisor log download")
    if run.code != 0:
        raise MatrixBlocked("supervisor log download failed")
    target._assert_regular(destination, "supervisor log")
    return destination


def _start_host_load(path: Path) -> subprocess.Popen[bytes] | None:
    """Start one bounded typeperf sampler; never fail the matrix on Windows quirks."""
    try:
        return subprocess.Popen(
            [
                "typeperf",
                "\\Processor(_Total)\\% Processor Time",
                "-sc",
                "3600",
                "-si",
                "2",
                "-f",
                "CSV",
                "-o",
                str(path),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
        )
    except OSError:
        return None


def _stop_host_load(process: subprocess.Popen[bytes] | None) -> None:
    if process is None:
        return
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _read_host_load(path: Path) -> dict[str, Any]:
    samples: list[Decimal] = []
    if path.exists():
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        for line in text.splitlines():
            if "%" in line or not line.startswith('"'):
                continue
            parts = line.rsplit(",", 1)
            if len(parts) != 2:
                continue
            try:
                value = Decimal(parts[1].strip().strip('"').strip())
            except InvalidOperation:
                continue
            if value >= 0:
                samples.append(value)
    if not samples:
        return {"samples": [], "count": 0, "median": None, "min": None, "max": None}
    ordered = sorted(samples)
    middle = len(ordered) // 2
    median = (
        ordered[middle]
        if len(ordered) % 2
        else (ordered[middle - 1] + ordered[middle]) / Decimal(2)
    )
    return {
        "samples": [str(value) for value in samples],
        "count": len(samples),
        "median": str(median),
        "min": str(ordered[0]),
        "max": str(ordered[-1]),
    }


def _sanitize_cpu_file(path: Path, samples: list[str]) -> None:
    """Replace typeperf's CSV (which contains the host name) with raw samples."""
    path.write_text("\n".join(samples) + ("\n" if samples else ""), encoding="utf-8")


def _vmx_facts(vmx: Path) -> dict[str, Any]:
    values: dict[str, str] = {}
    try:
        text = vmx.read_text(encoding="utf-8", errors="replace")[:2_000_000]
    except OSError:
        text = ""
    for line in text.splitlines():
        key, separator, value = line.partition("=")
        if not separator:
            continue
        values[key.strip().lower()] = value.strip().strip('"')
    def integer(*keys: str) -> int | None:
        for key in keys:
            try:
                return int(values[key])
            except (KeyError, ValueError):
                continue
        return None
    return {
        "vmx": vmx.name,
        "vcpus": integer("numvcpus"),
        "memory_mib": integer("memsize"),
        "cores_per_socket": integer("cpuid.corespersocket"),
        "nested_virtualization": values.get("vhv.enable", "absent"),
        "cpuid_v0": values.get("hypervisor.cpuid.v0", "absent"),
        "firmware": values.get("firmware", "bios"),
    }


def _environment(
    evidence: Evidence,
    spec: target.LiveTargetSpec,
    manifest: dict[str, Any],
    *,
    rounds: int,
    cases: tuple[str, ...],
    pilot: bool,
    parameters_sha: str,
) -> dict[str, Any]:
    return {
        "matrix": "PILOT" if pilot else "FORMAL",
        "started_utc": _utc(),
        "build_id": spec.build_id,
        "source_revision": spec.source_revision,
        "release_manifest_sha256": manifest.get("manifest_sha256"),
        "files": dict(spec.files),
        "parameters_doc": PARAMETERS_DOC.as_posix(),
        "parameters_sha256": parameters_sha,
        "rounds": rounds,
        "cases": list(cases),
        "core_order": list(CORE_ORDER),
        "rest_seconds": REST_SECONDS,
        "min_free_kb": MIN_FREE_KB,
        "space_refusal": (
            f"no experiment starts while /data has fewer than {MIN_FREE_KB} KiB free"
        ),
        "retention": {
            "mode": "read_only",
            "deletes_guest_runs": False,
            "original_runs": "retained unchanged",
            "policy": (
                "pidin idle guard plus runs inventory before and after each case; "
                "guest runs and downloaded evidence are never removed"
            ),
        },
        "vm": _vmx_facts(spec.target.vmx),
        "host": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "processor": platform.processor() or None,
        },
        "scheduling": {
            "requested_policy": "SCHED_FIFO",
            "requested_priority": 10,
            "policy_code_fifo": POLICY_FIFO,
        },
        "guest_data_before": None,
        "guest_data_after": None,
        "host_load": None,
    }


def _run_one(
    evidence: Evidence,
    spec: target.LiveTargetSpec,
    bundle: Path,
    case: MatrixCase,
    round_number: int | None,
) -> dict[str, Any]:
    """Execute one case, download authoritative evidence and verify it."""
    experiment = _load_experiment(case)
    payload = _payload_model(case, experiment)
    record: dict[str, Any] = {
        "case": case.case,
        "round": round_number,
        "scenario": case.scenario,
        "preset": case.preset,
        "mode": case.mode,
        "expected_config_hash": host_contracts.config_hash(payload),
        "started_utc": _utc(),
    }
    record["retention_before"] = _verify_retained(evidence, spec)
    record["space_before"] = _space(evidence, spec)
    run_id = str(uuid4())
    record["run_id"] = run_id
    started = time.monotonic()
    token_free_detail: dict[str, Any] = {}

    session = target.open_live_gateway(evidence, spec, _token(), stage="T10")
    try:
        client = session.client
        ack = client.start_run(run_id, payload)
        record["start_status"] = ack.status.value
        collected: list[host_contracts.Event] = []
        stream = target.host_gateway.GatewayEventStream(
            client, run_id, limit=200, on_event=collected.append
        )
        deadline = time.monotonic() + RUN_TIMEOUT_S
        status = None
        while time.monotonic() < deadline:
            batch = stream.poll_once()
            if batch.has_more:
                continue
            status = client.get_status(run_id)
            stream.status = status.status
            if status.status in host_contracts.TERMINAL_STATES:
                break
            time.sleep(0.2)
        if status is None or status.status not in host_contracts.TERMINAL_STATES:
            raise target._Failed("run did not reach a terminal state in time")
        record["terminal_status"] = status.status.value
        if stream.invalid:
            raise target._Failed(f"gateway event stream is INVALID: {stream.invalid_reason}")
        if stream.duplicates:
            raise target._Failed("gateway replayed duplicate events")
        stop_first = client.stop_run(run_id)
        stop_second = client.stop_run(run_id)
        record["stop_idempotent"] = bool(
            stop_first.ok
            and stop_second.ok
            and stop_first.status is stop_second.status
        )
        token_free_detail = {
            "transport": session.transport,
            "local_port": session.local_port,
            "streamed_events": stream.events_seen,
            "cursor": stream.cursor,
            "batches": stream.batches,
        }
    finally:
        session.close()

    _wait_idle(evidence, spec)
    destination = evidence.root / target.T04_RUNS / run_id / "events.ndjson"
    downloaded = target.download_live_events(
        evidence, spec, run_id, destination, stage="T10"
    )
    data = downloaded.read_bytes()
    file_digest = target._sha256_file(downloaded)
    if len(data) > target.T04_EVENTS_LIMIT or not data:
        raise target._Failed("downloaded event log is outside the 50 MiB bound")
    bundle_run = bundle / "runs" / run_id
    bundle_run.mkdir(parents=True, exist_ok=True)
    bundle_events = bundle_run / "events.ndjson"
    shutil.copy2(downloaded, bundle_events)
    record["events"] = {
        "path": (Path(target.T04_RUNS) / run_id / "events.ndjson").as_posix(),
        "bundle_path": bundle_events.relative_to(bundle).as_posix(),
        "sha256": file_digest,
        "bytes": len(data),
        "count": data.count(b"\n"),
    }
    if (
        token_free_detail["streamed_events"] != record["events"]["count"]
        or token_free_detail["cursor"] != len(data)
    ):
        raise target._Failed("gateway stream does not match the guest events file")
    record["stream"] = token_free_detail
    log_path = evidence.root / target.T04_RUNS / run_id / "supervisor.log"
    _download_supervisor_log(evidence, spec, run_id, log_path)
    bundle_log = bundle_run / "supervisor.log"
    shutil.copy2(log_path, bundle_log)
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    record["supervisor_log"] = {
        "path": (Path(target.T04_RUNS) / run_id / "supervisor.log").as_posix(),
        "bundle_path": bundle_log.relative_to(bundle).as_posix(),
        "sha256": target._sha256_file(log_path),
        "terminal_marker": next(
            (
                line
                for line in log_text.splitlines()
                if line.startswith("T04 run result=")
            ),
            None,
        ),
    }
    scheduler = _scheduler_facts(log_text)
    record["scheduler"] = {
        "facts": scheduler,
        "fifo_ok": _scheduler_ok(scheduler),
    }
    verification = verify_run(data, experiment, case.mode)
    record["verification"] = verification.to_dict()
    record["verdict"] = verification.verdict.value
    record["metrics"] = verification.to_dict()["metrics"]
    record["duration_s"] = round(time.monotonic() - started, 3)
    record["finished_utc"] = _utc()
    record["retention_after"] = _verify_retained(evidence, spec)
    record["space_after"] = _space(evidence, spec)
    if not record["scheduler"]["fifo_ok"]:
        record["verdict"] = "BLOCKED"
        record["reason"] = "SCHEDULER_NOT_FIFO"
    return record


def _token() -> str:
    return secrets.token_hex(32)


def _verify_subchecks(
    case_id: str, bundle: Path, run_record: dict[str, Any], mode: str
) -> dict[str, Any]:
    """Verify one protected crash log's already downloaded bundle evidence."""
    case = MATRIX_CASES["C02"]
    experiment = _load_experiment(case)
    data = (bundle / run_record["events"]["bundle_path"]).read_bytes()
    result = verify_run(data, experiment, mode)
    return {
        "verdict": result.verdict.value,
        "codes": [reason.code for reason in result.reasons],
        "metrics": result.to_dict()["metrics"],
    }


def _n01(
    evidence: Evidence, spec: target.LiveTargetSpec, bundle: Path
) -> dict[str, Any]:
    """Protected crash with a host tunnel disconnect and reconnect."""
    case = MATRIX_CASES["C02"]
    experiment = _load_experiment(case)
    run_id = str(uuid4())
    record: dict[str, Any] = {
        "case": "N01",
        "run_id": run_id,
        "scenario": case.scenario,
        "mode": case.mode,
        "started_utc": _utc(),
        "retention_before": _verify_retained(evidence, spec),
        "space_before": _space(evidence, spec),
    }
    token = _token()
    session = target.open_live_gateway(evidence, spec, token, stage="T10")
    stream = None
    last_before = None
    cursor_before = 0
    try:
        client = session.client
        client.start_run(run_id, experiment)
        collected: list[host_contracts.Event] = []
        stream = target.host_gateway.GatewayEventStream(
            client, run_id, limit=200, on_event=collected.append
        )
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            stream.poll_once()
            if any(event.kind == "FAULT_APPLIED" for event in collected):
                break
            time.sleep(0.05)
        if not any(event.kind == "FAULT_APPLIED" for event in collected):
            raise target._Failed("N01 never observed FAULT_APPLIED")
        last_before = collected[-1]
        cursor_before = stream.cursor
        streamed_before = len(collected)
        dropped_utc = _utc()
        target.drop_live_tunnel(session)
        time.sleep(3.0)
        reconnect = target.reconnect_live_gateway(
            evidence, spec, session, token, stage="T10"
        )
        stream.rebind(session.client)
        reconnected_utc = _utc()
        status = None
        deadline = time.monotonic() + RUN_TIMEOUT_S
        while time.monotonic() < deadline:
            batch = stream.poll_once()
            if batch.has_more:
                continue
            status = session.client.get_status(run_id)
            stream.status = status.status
            if status.status in host_contracts.TERMINAL_STATES:
                break
            time.sleep(0.2)
        if status is None or status.status not in host_contracts.TERMINAL_STATES:
            raise target._Failed("N01 run did not reach a terminal state in time")
        if stream.invalid:
            raise target._Failed("N01 event stream is INVALID after reconnect")
        record["disconnect"] = {
            "dropped_utc": dropped_utc,
            "reconnected_utc": reconnected_utc,
            "last_event_mono_us": last_before.mono_us,
            "cursor_before": cursor_before,
            "reconnect": reconnect,
        }
    finally:
        session.close()
    _wait_idle(evidence, spec)
    destination = evidence.root / target.T04_RUNS / run_id / "events.ndjson"
    downloaded = target.download_live_events(
        evidence, spec, run_id, destination, stage="T10"
    )
    data = downloaded.read_bytes()
    bundle_run = bundle / "runs" / run_id
    bundle_run.mkdir(parents=True, exist_ok=True)
    events_bundle = bundle_run / "events.ndjson"
    shutil.copy2(downloaded, events_bundle)
    log_path = evidence.root / target.T04_RUNS / run_id / "supervisor.log"
    _download_supervisor_log(evidence, spec, run_id, log_path)
    shutil.copy2(log_path, bundle_run / "supervisor.log")
    events = [
        host_contracts.parse_event(line)
        for line in data.splitlines()
        if line
    ]
    first_after = next(
        (
            event
            for event in events
            if last_before is not None and event.mono_us > last_before.mono_us
        ),
        None,
    )
    verification = verify_run(data, experiment, "protected")
    record.update(
        events={
            "path": (Path(target.T04_RUNS) / run_id / "events.ndjson").as_posix(),
            "bundle_path": events_bundle.relative_to(bundle).as_posix(),
            "sha256": target._sha256_file(downloaded),
            "bytes": len(data),
            "count": len(events),
        },
        gap={
            "streamed_before_drop": streamed_before,
            "events_after_last_streamed_event": len(
                [event for event in events if last_before is not None and event.mono_us > last_before.mono_us]
            ),
            "first_resumed_mono_us": first_after.mono_us if first_after else None,
            "cursor_before": cursor_before,
            "collection_note": (
                "Host streaming paused while the local forward was down; the "
                "guest NDJSON stayed authoritative and was verified after resume."
            ),
        },
        verification=verification.to_dict(),
        verdict=verification.verdict.value,
        metrics=verification.to_dict()["metrics"],
        retention_after=_verify_retained(evidence, spec),
        space_after=_space(evidence, spec),
        finished_utc=_utc(),
    )
    return record


def _e05(
    evidence: Evidence, spec: target.LiveTargetSpec, bundle: Path
) -> dict[str, Any]:
    """Replace the gateway during a real run and resume its existing stream."""
    case = MATRIX_CASES["C02"]
    experiment = _load_experiment(case)
    run_id = str(uuid4())
    record: dict[str, Any] = {
        "case": "E05",
        "run_id": run_id,
        "scenario": case.scenario,
        "mode": case.mode,
        "started_utc": _utc(),
        "retention_before": _verify_retained(evidence, spec),
        "space_before": _space(evidence, spec),
    }
    session = target.open_live_gateway(evidence, spec, _token(), stage="T10")
    collected: list[host_contracts.Event] = []
    if session.client.hello is None:
        session.close()
        raise target._Failed("E05 initial gateway did not authenticate")
    old_hello = session.client.hello
    try:
        client = session.client
        client.start_run(run_id, experiment)
        stream = target.host_gateway.GatewayEventStream(
            client, run_id, limit=200, on_event=collected.append
        )
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            stream.poll_once()
            if any(event.kind == "FAULT_APPLIED" for event in collected):
                break
            time.sleep(0.05)
        if not any(event.kind == "FAULT_APPLIED" for event in collected):
            raise target._Failed("E05 never observed FAULT_APPLIED")
        record["gateway_kill"] = {
            "killed_utc": _utc(),
            "cursor_before": stream.cursor,
            "streamed_events": len(collected),
            "old_gateway_boot_id": old_hello.boot_id,
            "old_session_id": old_hello.session_id,
        }
        target.kill_live_gateway(session)
        record["gateway_kill"].update(
            server_exit=session.server.returncode if session.server is not None else None,
            tunnel_exit=session.tunnel.returncode if session.tunnel is not None else None,
        )
    finally:
        session.close()

    # A new HELLO starts a transport session, not an experiment. The gateway
    # reads the original run's durable marker; never replay START_RUN here.
    recovery: dict[str, Any] = {}
    fresh = None
    try:
        fresh = target.open_live_gateway(evidence, spec, _token(), stage="T10")
        hello = fresh.client.hello
        if hello is None or hello.boot_id == old_hello.boot_id:
            raise target._Failed("E05 did not reach a new gateway process")
        status = fresh.client.get_status(run_id, retry=False)
        recovery.update(
            gateway_boot_id=hello.boot_id,
            session_id=hello.session_id,
            reconnected_utc=_utc(),
            fresh_session_status=status.status.value,
            run_id=status.run_id,
        )
        if status.status is not host_contracts.RunState.RUNNING or status.run_id != run_id:
            raise target._Failed("E05 could not reattach to the original run while active")
        stream.rebind(fresh.client)
        stream.poll_until_terminal(timeout_s=RUN_TIMEOUT_S)
        recovery["terminal_status"] = stream.status.value if stream.status is not None else None
    except (target.LiveTargetError, target._Failed, target.host_gateway.GatewayError) as exc:
        recovery["error"] = {
            "code": getattr(exc, "code", type(exc).__name__),
            "detail": str(exc),
        }
    finally:
        if fresh is not None:
            fresh.close()

    _wait_idle(evidence, spec, timeout=60.0)
    destination = evidence.root / target.T04_RUNS / run_id / "events.ndjson"
    downloaded = target.download_live_events(
        evidence, spec, run_id, destination, stage="T10"
    )
    data = downloaded.read_bytes()
    bundle_run = bundle / "runs" / run_id
    bundle_run.mkdir(parents=True, exist_ok=True)
    events_bundle = bundle_run / "events.ndjson"
    shutil.copy2(downloaded, events_bundle)
    log_path = evidence.root / target.T04_RUNS / run_id / "supervisor.log"
    _download_supervisor_log(evidence, spec, run_id, log_path)
    shutil.copy2(log_path, bundle_run / "supervisor.log")
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    events = [
        host_contracts.parse_event(line)
        for line in data.splitlines()
        if line
    ]
    verification = verify_run(data, experiment, "protected")
    supervisor_completed = "T04 run result=COMPLETED" in log_text
    stream_matches = (
        recovery.get("terminal_status") == host_contracts.RunState.COMPLETED.value
        and supervisor_completed
        and not stream.invalid
        and stream.cursor == len(data)
        and collected == events
        and len(collected) > record["gateway_kill"]["streamed_events"]
    )
    record.update(
        gateway_recovery=recovery,
        events={
            "path": (Path(target.T04_RUNS) / run_id / "events.ndjson").as_posix(),
            "bundle_path": events_bundle.relative_to(bundle).as_posix(),
            "sha256": target._sha256_file(downloaded),
            "bytes": len(data),
            "count": len(events),
        },
        stream={
            "streamed_events": len(collected),
            "cursor": stream.cursor,
            "duplicates_observed": stream.duplicates,
            "invalid_reason": stream.invalid_reason,
            "matches_guest_events": stream_matches,
            "supervisor_completed": supervisor_completed,
        },
        verification=verification.to_dict(),
        verdict=verification.verdict.value if stream_matches else "INVALID",
        metrics=verification.to_dict()["metrics"],
        retention_after=_verify_retained(evidence, spec),
        space_after=_space(evidence, spec),
        finished_utc=_utc(),
    )
    return record


def _e01(
    evidence: Evidence, spec: target.LiveTargetSpec, bundle: Path
) -> dict[str, Any]:
    """Illegal target/mode/size are rejected; no run and no fault is created."""
    record: dict[str, Any] = {
        "case": "E01",
        "started_utc": _utc(),
        "subchecks": [],
        "mode": "live+host",
    }
    baseline = _load_experiment(MATRIX_CASES["B01"])

    # A fresh python-mode dump keeps assertion values as Decimal; copying via
    # JSON would turn them into strings, which the strict v1 model rejects.
    illegal_target = baseline.model_dump(mode="python")
    illegal_target["fault"] = {
        "id": "crash-1",
        "type": "process_crash",
        "target": "control",
        "at_ms": 4000,
    }
    target_rejected = False
    try:
        host_contracts.Experiment(**illegal_target)
    except ValueError:
        target_rejected = True
    record["subchecks"].append(
        {"check": "illegal-target", "rejected": target_rejected, "layer": "host-model"}
    )

    illegal_mode = baseline.model_dump(mode="python")
    illegal_mode["run"]["mode"] = "realtime"
    mode_rejected = False
    try:
        host_contracts.Experiment(**illegal_mode)
    except ValueError:
        mode_rejected = True
    record["subchecks"].append(
        {"check": "illegal-mode", "rejected": mode_rejected, "layer": "host-model"}
    )

    size_rejected = False
    try:
        host_orchestrator.ScenarioRepository(ROOT).resolve_config(
            "x" * 65_537, None
        )
    except host_orchestrator.InvalidRequest:
        size_rejected = True
    record["subchecks"].append(
        {"check": "oversize-config", "rejected": size_rejected, "layer": "host-config"}
    )

    runs_before = _count_runs(evidence, spec)
    unknown_model = baseline.model_copy(update={"seed": 43})
    session = target.open_live_gateway(evidence, spec, _token(), stage="T10")
    unknown_code = None
    attempted_run = str(uuid4())
    try:
        try:
            session.client.start_run(attempted_run, unknown_model)
        except target.host_gateway.GatewayRemoteError as exc:
            unknown_code = exc.code
        try:
            session.client.get_status(attempted_run)
        except target.host_gateway.GatewayRemoteError as exc:
            status_code = exc.code
        else:
            status_code = None
    finally:
        session.close()
    runs_after = _count_runs(evidence, spec)
    _wait_idle(evidence, spec)
    record["subchecks"].append(
        {
            "check": "unknown-config-hash",
            "rejected": unknown_code in {"VALIDATION_ERROR"},
            "layer": "live-gateway",
            "code": unknown_code,
        }
    )
    record["subchecks"].append(
        {
            "check": "no-run-created",
            "rejected": runs_before == runs_after,
            "layer": "guest",
            "runs_before": runs_before,
            "runs_after": runs_after,
            "status_for_unknown_run": status_code,
        }
    )
    ok = all(item["rejected"] for item in record["subchecks"])
    record["verdict"] = "PASS" if ok else "FAIL"
    record["retention_after"] = _verify_retained(evidence, spec)
    record["space_after"] = _space(evidence, spec)
    record["finished_utc"] = _utc()
    return record


def _count_runs(evidence: Evidence, spec: target.LiveTargetSpec) -> int:
    run = target._run_remote(
        evidence,
        spec.target,
        f"cd {target._sh_quote(spec.release)} || exit 69; " + _runs_listing(),
        stage="T10",
        label="matrix-count-runs",
        release=spec.release,
        timeout=30,
    )
    if run.code != 0:
        raise MatrixBlocked("guest runs directory could not be listed")
    return len([line for line in run.stdout.splitlines() if line.strip()])


def _e02(
    evidence: Evidence, spec: target.LiveTargetSpec, bundle: Path
) -> dict[str, Any]:
    """Duplicate START/STOP is idempotent and starts no second workload."""
    case = MatrixCase(
        "E02",
        "baseline",
        BASELINE_EXPERIMENT,
        MATRIX_CASES["B01"].protected_hash,
        "protected",
        "baseline-events",
    )
    experiment = _load_experiment(case)
    record: dict[str, Any] = {
        "case": "E02",
        "started_utc": _utc(),
        "retention_before": _verify_retained(evidence, spec),
        "space_before": _space(evidence, spec),
    }
    run_id = str(uuid4())
    request_id = str(uuid4())
    session = target.open_live_gateway(evidence, spec, _token(), stage="T10")
    try:
        client = session.client
        first = client.start_run(run_id, experiment, request_id=request_id)
        replay = client.start_run(run_id, experiment, request_id=request_id)
        duplicate = client.start_run(run_id, experiment)
        other = str(uuid4())
        busy_code = None
        try:
            client.start_run(other, experiment)
        except target.host_gateway.GatewayRemoteError as exc:
            busy_code = exc.code
        other_status = None
        try:
            client.get_status(other)
        except target.host_gateway.GatewayRemoteError as exc:
            other_status = exc.code
        stream = target.host_gateway.GatewayEventStream(client, run_id, limit=200)
        collected = 0
        status = None
        deadline = time.monotonic() + RUN_TIMEOUT_S
        while time.monotonic() < deadline:
            batch = stream.poll_once()
            collected += len(batch.events)
            if batch.has_more:
                continue
            status = client.get_status(run_id)
            if status.status in host_contracts.TERMINAL_STATES:
                break
            time.sleep(0.2)
        if status is None or status.status not in host_contracts.TERMINAL_STATES:
            raise target._Failed("E02 run did not reach a terminal state in time")
        stop_first = client.stop_run(run_id)
        stop_second = client.stop_run(run_id)
        record["protocol"] = {
            "first_status": first.status.value,
            "cached_replay_identical": replay == first,
            "duplicate_same_run": duplicate.run_id == run_id,
            "busy_code": busy_code,
            "unstarted_status": other_status,
            "terminal_status": status.status.value,
            "stop_first": stop_first.status.value,
            "stop_second": stop_second.status.value,
            "stop_idempotent": stop_first.status is stop_second.status,
            "events_streamed": collected,
        }
    finally:
        session.close()
    record["run_id"] = run_id
    _wait_idle(evidence, spec)
    destination = evidence.root / target.T04_RUNS / run_id / "events.ndjson"
    downloaded = target.download_live_events(
        evidence, spec, run_id, destination, stage="T10"
    )
    data = downloaded.read_bytes()
    bundle_run = bundle / "runs" / run_id
    bundle_run.mkdir(parents=True, exist_ok=True)
    shutil.copy2(downloaded, bundle_run / "events.ndjson")
    verification = verify_run(data, experiment, "protected")
    events = [host_contracts.parse_event(line) for line in data.splitlines() if line]
    fusion_starts = [
        event
        for event in events
        if event.kind == "PROCESS_STARTED"
        and event.data.service is host_contracts.Service.FUSION
    ]
    record.update(
        events={
            "path": (Path(target.T04_RUNS) / run_id / "events.ndjson").as_posix(),
            "bundle_path": (bundle_run / "events.ndjson").relative_to(bundle).as_posix(),
            "sha256": target._sha256_file(downloaded),
            "bytes": len(data),
            "count": len(events),
            "fusion_generations": [event.data.generation for event in fusion_starts],
        },
        verification=verification.to_dict(),
        verdict=verification.verdict.value,
        metrics=verification.to_dict()["metrics"],
        retention_after=_verify_retained(evidence, spec),
        space_after=_space(evidence, spec),
        finished_utc=_utc(),
    )
    protocol = record["protocol"]
    if not (
        protocol["cached_replay_identical"]
        and protocol["duplicate_same_run"]
        and protocol["busy_code"] == "BUSY"
        and protocol["unstarted_status"] == "NOT_FOUND"
        and protocol["stop_idempotent"]
        and record["events"]["fusion_generations"] == [1]
    ):
        record["verdict"] = "FAIL"
    return record


def _e03(
    evidence: Evidence,
    spec: target.LiveTargetSpec,
    bundle: Path,
    source_run: dict[str, Any] | None,
) -> dict[str, Any]:
    """Host-only replay of missing telemetry and unknown schema -> INVALID."""
    if source_run is None:
        raise MatrixBlocked("E03 needs a real C02 event stream")
    source = evidence.root / target.T04_RUNS / source_run["run_id"] / "events.ndjson"
    data = source.read_bytes()
    experiment = _load_experiment(MATRIX_CASES["C02"])
    e03_dir = bundle / "e03"
    e03_dir.mkdir(parents=True, exist_ok=True)
    checks: list[dict[str, Any]] = []

    def write_case(name: str, payload: bytes) -> dict[str, Any]:
        path = e03_dir / f"{name}.ndjson"
        path.write_bytes(payload)
        result = verify_run(payload, experiment, "protected")
        item = {
            "name": name,
            "sha256": _sha(path),
            "bytes": len(payload),
            "verdict": result.verdict.value,
            "codes": [reason.code for reason in result.reasons],
            "preview": [reason.code for reason in result.reasons][:4],
        }
        checks.append(item)
        return item

    lines = [line for line in data.splitlines() if line]
    write_case(
        "missing-telemetry",
        b"\n".join(
            line
            for line in lines
            if json.loads(line.decode("utf-8")).get("source_id") != "control"
        )
        + b"\n",
    )
    unknown = []
    for index, line in enumerate(lines):
        if index == 0:
            unknown.append(
                line.replace(b'"schema_version":1', b'"schema_version":2', 1)
            )
        else:
            unknown.append(line)
    write_case("unknown-schema", b"\n".join(unknown) + b"\n")
    write_case("truncated", data[:-1])
    write_case("duplicate-event", lines[0] + b"\n" + b"\n".join(lines) + b"\n")
    host_only = all(item["verdict"] == "INVALID" for item in checks)
    record = {
        "case": "E03",
        "mode": "host_only",
        "started_utc": _utc(),
        "source_run_id": source_run["run_id"],
        "checks": checks,
        "verdict": "PASS" if host_only else "FAIL",
        "note": "HOST_ONLY; crafted replays of a real C02 log, not live runs.",
        "finished_utc": _utc(),
    }
    return record


def _mean_range(records: list[dict[str, Any]], key: str) -> dict[str, Any]:
    values: list[Decimal] = []
    for record in records:
        value = record.get("metrics", {}).get(key)
        if value is None:
            continue
        try:
            values.append(Decimal(value))
        except InvalidOperation:
            continue
    if not values:
        return {"n": 0, "missing": len(records), "median": None, "min": None, "max": None}
    ordered = sorted(values)
    middle = len(ordered) // 2
    median = (
        ordered[middle]
        if len(ordered) % 2
        else (ordered[middle - 1] + ordered[middle]) / Decimal(2)
    )
    return {
        "n": len(ordered),
        "missing": len(records) - len(ordered),
        "median": str(median),
        "min": str(ordered[0]),
        "max": str(ordered[-1]),
    }


def _aggregate(records: list[dict[str, Any]]) -> dict[str, Any]:
    names = (
        "control.deadline_miss_rate",
        "control.valid_output_rate",
        "recovery.duration_ms",
        "telemetry.required_dropped",
    )
    return {name: _mean_range(records, name) for name in names}


def _environment_table(environment: dict[str, Any]) -> list[str]:
    host = environment.get("host", {})
    vm = environment.get("vm", {})
    load = environment.get("host_load") or {}
    retention = environment.get("retention") or {}
    lines = [
        "| Item | Value |",
        "| --- | --- |",
        f"| Matrix kind | {environment.get('matrix')} |",
        f"| Build ID | `{environment.get('build_id')}` |",
        f"| Source revision | `{environment.get('source_revision')}` |",
        f"| Rounds | {environment.get('rounds')} |",
        f"| Order | {', '.join(environment.get('core_order', []))} |",
        f"| Rest interval | {environment.get('rest_seconds')} s |",
        f"| VM vCPU / memory | {vm.get('vcpus')} / {vm.get('memory_mib')} MiB |",
        f"| Nested virtualization | {vm.get('nested_virtualization')} |",
        f"| Host OS | {host.get('system')} {host.get('release')} ({host.get('machine')}) |",
        f"| Scheduling | {environment.get('scheduling')} |",
        f"| Disk guard | BLOCKED before any experiment below "
        f"{environment.get('min_free_kb')} KiB free on `/data` |",
        f"| Guest runs | {retention.get('original_runs', 'retained unchanged')}; "
        f"{retention.get('mode', 'read_only')}; no guest run deleted |",
        f"| Performance parameters | `{environment.get('parameters_doc')}` "
        f"SHA-256 `{environment.get('parameters_sha256')}` |",
    ]
    if load.get("count"):
        lines.append(
            f"| Host CPU load (n={load['count']}) | median {load['median']}%, "
            f"min {load['min']}%, max {load['max']}% |"
        )
    else:
        lines.append("| Host CPU load | not sampled |")
    return lines


def _write_summary(
    path: Path,
    environment: dict[str, Any],
    rows: list[dict[str, Any]],
    aggregates: dict[str, Any],
    *,
    pilot: bool,
) -> None:
    lines = [
        f"# T10 matrix {environment.get('started_utc')}",
        "",
        "PILOT: this bundle is development evidence and is excluded from G3 statistics."
        if pilot
        else "FORMAL: this bundle is the T10 G3 evidence candidate; G3 status is PENDING_PARENT_REVIEW.",
        "",
    ]
    lines.extend(_environment_table(environment))
    lines.extend(
        [
            "",
            "## Runs",
            "",
            "| Case | Round | Run ID | Verdict | Miss rate | Valid rate | Recovery ms | Dropped | Cycles | Evidence |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for row in rows:
        metrics = row.get("metrics") or {}
        evidence_path = (
            row.get("events", {}).get("bundle_path")
            or row.get("note")
            or "-"
        )
        run_id = row.get("run_id") or "-"
        lines.append(
            "| {case} | {round} | `{run}` | {verdict} | {miss} | {valid} | "
            "{recovery} | {dropped} | {cycles} | `{evidence}` |".format(
                case=row.get("case", "-"),
                round=row.get("round") if row.get("round") is not None else "-",
                run=run_id,
                verdict=row.get("verdict", "NOT_RUN"),
                miss=metrics.get("control.deadline_miss_rate", "-"),
                valid=metrics.get("control.valid_output_rate", "-"),
                recovery=metrics.get("recovery.duration_ms", "null"),
                dropped=metrics.get("telemetry.required_dropped", "-"),
                cycles=(
                    f"{row.get('verification', {}).get('cycles', {}).get('completed', '-')}"
                    f"/{row.get('verification', {}).get('cycles', {}).get('expected', '-')}"
                ),
                evidence=evidence_path,
            )
        )
    lines.extend(["", "## Cross-round median / range", ""])
    for case_id, cases in aggregates.items():
        lines.append(f"### {case_id}")
        lines.append("")
        lines.append("| Metric | n / missing | Median | Min | Max |")
        lines.append("| --- | --- | --- | --- | --- |")
        for name, entry in cases.items():
            lines.append(
                f"| {name} | {entry['n']} / {entry['missing']} | {entry['median']} | "
                f"{entry['min']} | {entry['max']} |"
            )
        lines.append("")
    failures = [
        row
        for row in rows
        if row.get("verdict") not in {"PASS", "NOT_RUN", None}
    ]
    lines.extend(["## Failures and INVALIDs", ""])
    if failures:
        for row in failures:
            codes = [
                reason.get("code")
                for reason in (row.get("verification") or {}).get("reasons", [])
            ]
            lines.append(
                f"- {row.get('case')} round {row.get('round')}: "
                f"{row.get('verdict')} {codes or row.get('reason', '')}"
            )
    else:
        lines.append("- none")
    lines.extend(
        [
            "",
            "## Limitations",
            "",
            "- VMware/QNX virtual timing is not a hardware real-time guarantee.",
            "- Percentiles are never averaged; the cross-round table uses median and range.",
            "- A FAIL or INVALID row above is retained and was not replaced by a rerun.",
            "- Guest runs and downloaded NDJSON bundles are retained unchanged; the matrix "
            "does not delete guest files. A busy project process or insufficient /data "
            "space blocks the next experiment instead.",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


def _write_manifest(root: Path) -> str:
    entries = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name == "MANIFEST.sha256":
            continue
        entries.append(f"{_sha(path)}  {path.relative_to(root).as_posix()}")
    manifest_path = root / "MANIFEST.sha256"
    manifest_path.write_text("\n".join(entries) + "\n", encoding="utf-8")
    return _sha(manifest_path)


def matrix(
    evidence: Evidence,
    config: dict[str, str],
    manifest: dict[str, Any],
    rounds: int,
    cases_arg: str | None,
    pilot: bool,
) -> int:
    """Run the fixed T10 live matrix and return 0/2/3."""
    if not 1 <= rounds <= 10:
        print("matrix: --rounds must be in 1..10", file=sys.stderr)
        return 64
    if pilot:
        rounds = 1
    selected = ALL_CASES
    if cases_arg:
        requested = tuple(
            part.strip().upper() for part in cases_arg.split(",") if part.strip()
        )
        unknown = [part for part in requested if part not in ALL_CASES]
        if unknown:
            print(f"matrix: unknown cases {unknown}", file=sys.stderr)
            return 64
        selected = requested
    matrix_id = ("pilot-" if pilot else "") + evidence.session
    bundle = evidence.root / MATRIX_ROOT / matrix_id
    bundle.mkdir(parents=True, exist_ok=False)
    params = evidence.root / PARAMETERS_DOC
    if not params.is_file():
        print(
            f"matrix: BLOCKED - {PARAMETERS_DOC.as_posix()} is missing; "
            "the performance parameters must be frozen before round 1",
            file=sys.stderr,
        )
        return 3
    parameters_sha = _sha(params)
    spec = target.prepare_live_target(evidence, config, manifest)
    environment = _environment(
        evidence,
        spec,
        manifest,
        rounds=rounds,
        cases=selected,
        pilot=pilot,
        parameters_sha=parameters_sha,
    )
    cpu_path = bundle / "host-cpu.csv"
    cpu_process = _start_host_load(cpu_path)
    rows: list[dict[str, Any]] = []
    failures: list[str] = []
    blocked: str | None = None
    try:
        environment["guest_data_before"] = _space(evidence, spec)
        for round_number in range(1, rounds + 1):
            for case_id in CORE_ORDER:
                if case_id not in selected:
                    continue
                try:
                    row = _run_one(
                        evidence,
                        spec,
                        bundle,
                        MATRIX_CASES[case_id],
                        round_number,
                    )
                except (
                    target._Failed,
                    target.LiveTargetError,
                    target.host_gateway.GatewayError,
                ) as exc:
                    row = {
                        "case": case_id,
                        "round": round_number,
                        "verdict": "FAIL",
                        "reason": f"{type(exc).__name__}: {exc}",
                        "finished_utc": _utc(),
                    }
                except MatrixBlocked:
                    raise
                rows.append(row)
                write_json(bundle / "runs" / f"{case_id}-r{round_number}.json", row)
                print(
                    f"T10 {case_id} round {round_number}: {row.get('verdict')} "
                    f"run={row.get('run_id', '-')}"
                )
            if round_number < rounds:
                time.sleep(REST_SECONDS)
        for case_id in EXTRA_ORDER:
            if case_id not in selected:
                continue
            try:
                if case_id == "N01":
                    row = _n01(evidence, spec, bundle)
                elif case_id == "E01":
                    row = _e01(evidence, spec, bundle)
                elif case_id == "E02":
                    row = _e02(evidence, spec, bundle)
                elif case_id == "E03":
                    source = next(
                        (
                            item
                            for item in rows
                            if item.get("case") == "C02"
                            and item.get("verdict") == "PASS"
                        ),
                        None,
                    )
                    row = _e03(evidence, spec, bundle, source)
                elif case_id == "E04":
                    row = _run_one(
                        evidence, spec, bundle, MATRIX_CASES["E04"], None
                    )
                else:
                    row = _e05(evidence, spec, bundle)
            except (
                target._Failed,
                target.LiveTargetError,
                target.host_gateway.GatewayError,
            ) as exc:
                row = {
                    "case": case_id,
                    "verdict": "FAIL",
                    "reason": f"{type(exc).__name__}: {exc}",
                    "finished_utc": _utc(),
                }
            rows.append(row)
            write_json(bundle / f"{case_id}.json", row)
            print(f"T10 {case_id}: {row.get('verdict')} run={row.get('run_id', '-')}")
        environment["guest_data_after"] = _space(evidence, spec)
    except MatrixBlocked as exc:
        blocked = str(exc)
    finally:
        _stop_host_load(cpu_process)
        environment["host_load"] = _read_host_load(cpu_path)
        _sanitize_cpu_file(cpu_path, environment["host_load"].get("samples", []))
        environment["finished_utc"] = _utc()
    aggregates: dict[str, Any] = {}
    for case_id in CORE_ORDER:
        case_rows = [
            row
            for row in rows
            if row.get("case") == case_id and row.get("round") is not None
        ]
        aggregates[case_id] = _aggregate(case_rows)
    write_json(
        bundle / "matrix.json",
        {
            "matrix_id": matrix_id,
            "pilot": pilot,
            "environment": environment,
            "rows": rows,
            "aggregates": aggregates,
            "blocked": blocked,
            "parameters_sha256": parameters_sha,
        },
    )
    _write_summary(bundle / "SUMMARY.md", environment, rows, aggregates, pilot=pilot)
    manifest_sha = _write_manifest(bundle)
    print(
        f"T10 matrix {'PILOT' if pilot else 'FORMAL'} {matrix_id}: "
        f"runs={len([row for row in rows if row.get('run_id')])} "
        f"manifest_sha256={manifest_sha}"
    )
    if blocked is not None:
        print(f"T10 matrix BLOCKED: {blocked}", file=sys.stderr)
        return 3
    bad = [
        row
        for row in rows
        if row.get("verdict") not in {"PASS"}
    ]
    if pilot:
        # The pilot exists to debug; still fail the action on a real problem.
        if bad:
            for row in bad:
                print(
                    f"T10 pilot issue: {row.get('case')} "
                    f"{row.get('verdict')} {row.get('reason', '')}"
                )
            return 2
        return 0
    if any(
        row.get("verdict") == "BLOCKED"
        and row.get("reason") == "SCHEDULER_NOT_FIFO"
        for row in rows
    ):
        print(
            "T10 matrix BLOCKED: the workloads did not run under SCHED_FIFO; "
            "real-time acceptance cannot be claimed",
            file=sys.stderr,
        )
        return 3
    if bad:
        for row in bad:
            failures.append(
                f"{row.get('case')}: {row.get('verdict')} {row.get('reason', '')}"
            )
        print("T10 matrix FAIL: " + "; ".join(failures), file=sys.stderr)
        return 2
    complete = (
        rounds >= 3
        and set(selected) == set(ALL_CASES)
        and all(
            len([row for row in rows if row.get("case") == case_id and row.get("verdict") == "PASS"])
            >= rounds
            for case_id in CORE_ORDER
        )
        and all(
            any(row.get("case") == case_id for row in rows)
            for case_id in EXTRA_ORDER
        )
    )
    if not complete:
        print(
            "T10 matrix FAIL: the formal matrix is incomplete "
            f"(rounds={rounds}, cases={', '.join(selected)})",
            file=sys.stderr,
        )
        return 2
    print(f"T10 matrix PASS: {bundle.relative_to(evidence.root).as_posix()}")
    return 0
