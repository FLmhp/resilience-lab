"""Host-only contract tests for the frozen v1 surface."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from resiliencelab import contracts as c

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = (
    ROOT / "tests" / "fixtures" / "contract" / "v1.ndjson",
    ROOT / "tests" / "fixtures" / "contract" / "p1.ndjson",
)
SCHEMAS = ROOT / "schemas"
CRASH_UUID = "d372f099-8a02-4f63-abbb-9be6b4cf6418"
BOOT_UUID = "d38984f9-4e5d-461c-a500-debb606a0af2"
REQUEST_UUID = "36a81d4e-5627-4bff-86bb-ed4adc0f81dc"


def _cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for fixture in FIXTURES:
        cases.extend(
            json.loads(line)
            for line in fixture.read_text(encoding="utf-8").splitlines()
            if line
        )
    return cases


CASES = _cases()


def _wire_bytes(case: dict[str, Any]) -> bytes:
    data = case["wire"].encode("utf-8")
    if "pad_to" in case:
        target = case["pad_to"]
        assert data.endswith(b"\n")
        data = data[:-1] + b" " * (target - len(data)) + b"\n"
    return data


def _parse(case: dict[str, Any]) -> Any:
    kind = case["kind"]
    data = _wire_bytes(case)
    if kind == "experiment":
        return c.load_experiment_json(data)
    if kind == "yaml_subset":
        return c.load_experiment_yaml(data)
    if kind == "event":
        return c.parse_event(data)
    if kind == "frame":
        return c.parse_frame(data)
    raise AssertionError(f"unsupported fixture kind {kind!r}")


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_contract_fixture_matrix(case: dict[str, Any]) -> None:
    if case["kind"] == "transition":
        source, target = json.loads(case["wire"])
        assert c.valid_transition(source, target) is case["accept"]
        return

    if not case["accept"]:
        with pytest.raises(c.ContractError):
            _parse(case)
        return

    parsed = _parse(case)
    if case["kind"] in {"experiment", "yaml_subset"}:
        assert isinstance(parsed, c.Experiment)
        digest = hashlib.sha256(c.canonical_config(parsed)).hexdigest()
        assert c.config_hash(parsed) == digest
        if "canonical" in case:
            assert c.canonical_config(parsed).decode("utf-8") == case["canonical"]
        if "sha256" in case:
            assert c.config_hash(parsed) == case["sha256"]


def test_canonical_crash_matches_frozen_hash() -> None:
    case = next(case for case in CASES if case["id"] == "canonical-crash")
    experiment = c.load_experiment_json(_wire_bytes(case))
    assert c.canonical_config(experiment).decode("utf-8") == case["canonical"]
    assert c.config_hash(experiment) == case["sha256"]
    assert c.config_hash(experiment) == "7c3fe4cb4bbd52131e1a30e805001ac702773ec345ab400be383fa2b57ef275f"


def test_yaml_only_negatives() -> None:
    crash = next(case for case in CASES if case["id"] == "canonical-crash")
    valid = crash["wire"]
    with_duplicate = valid.replace('"seed":42', '"seed":42,"seed":42', 1)
    with pytest.raises(c.ContractError):
        c.load_experiment_yaml(with_duplicate.encode("utf-8"))

    multi_document = f"{valid}\n---\n{valid}\n".encode("utf-8")
    with pytest.raises(c.ContractError):
        c.load_experiment_yaml(multi_document)

    arbitrary_tag = valid.replace(
        '"name":"fusion-crash"', '"name":!custom "fusion-crash"', 1
    )
    with pytest.raises(c.ContractError):
        c.load_experiment_yaml(arbitrary_tag.encode("utf-8"))

    unsafe_tag = valid.replace(
        '"name":"fusion-crash"',
        '"name":!!python/object/apply:os.system ["echo"]',
        1,
    )
    with pytest.raises(c.ContractError):
        c.load_experiment_yaml(unsafe_tag.encode("utf-8"))


def test_yaml_decimal_lexemes_match_json_canonical_form() -> None:
    case = next(case for case in CASES if case["id"] == "canonical-crash")
    text = case["wire"]
    experiment = c.load_experiment_yaml(text.encode("utf-8"))
    assert c.canonical_config(experiment) == case["canonical"].encode("utf-8")


def test_unprotected_comparison_is_deterministic_and_non_mutating() -> None:
    case = next(case for case in CASES if case["id"] == "canonical-crash")
    protected = c.load_experiment_json(_wire_bytes(case))
    before = protected.model_dump()
    comparison = c.unprotected_comparison(protected)

    assert protected.model_dump() == before
    assert comparison is not protected
    assert comparison.run.mode is c.Mode.UNPROTECTED
    assert comparison.run.ipc_timeout_us == 30_000
    assert comparison.recovery.restart is False
    assert comparison.recovery.max_restarts == 0
    assert [a.metric for a in comparison.assertions] == [
        c.Metric.DEADLINE_MISS_RATE,
        c.Metric.VALID_OUTPUT_RATE,
        c.Metric.TELEMETRY_REQUIRED_DROPPED,
    ]
    assert c.config_hash(comparison) != c.config_hash(protected)
    assert c.load_experiment_json(json.dumps(
        json.loads(c.canonical_config(comparison)), separators=(",", ":")
    ).encode("utf-8")) == comparison


def _valid_report_document() -> dict[str, Any]:
    case = next(case for case in CASES if case["id"] == "canonical-crash")
    config = c.load_experiment_json(case["wire"].encode("utf-8"))
    return {
        "schema_version": 1,
        "run_id": CRASH_UUID,
        "config": config,
        "config_hash": "7c3fe4cb4bbd52131e1a30e805001ac702773ec345ab400be383fa2b57ef275f",
        "mode": "protected",
        "state": "COMPLETED",
        "verdict": "PASS",
        "environment_id": "env-local",
        "boot_id": BOOT_UUID,
        "window": {
            "start_us": 0,
            "duration_ms": 12000,
            "warmup_ms": 2000,
            "expected_cycles": 1000,
        },
        "metrics": {
            "control.deadline_miss_rate": Decimal("0.0"),
            "control.valid_output_rate": Decimal("1.0"),
            "recovery.duration_ms": Decimal("420"),
            "telemetry.required_dropped": 0,
        },
        "samples": {
            "completed_cycles": 1000,
            "skipped_cycles": 0,
            "latency_samples": 1000,
        },
        "assertions": [
            {
                "metric": "control.deadline_miss_rate",
                "op": "<=",
                "expected": Decimal("0.01"),
                "actual": Decimal("0.0"),
                "status": "PASS",
            }
        ],
        "evidence": [],
        "verdict_reasons": [],
    }


def test_report_document_round_trips_and_matches_schema() -> None:
    report = c.Report.model_validate(_valid_report_document())
    payload = report.model_dump(mode="python", by_alias=True)
    jsonschema.Draft202012Validator(c.schema_for("report")).validate(payload)


def test_checked_in_schemas_match_generated_models() -> None:
    for name in ("event", "experiment", "protocol", "report"):
        checked_in = json.loads(
            (SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8")
        )
        assert checked_in == c.schema_for(name)
        assert checked_in["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_accepted_fixtures_validate_against_exported_schemas() -> None:
    surface = {
        "event": "event",
        "frame": "protocol",
        "experiment": "experiment",
        "yaml_subset": "experiment",
    }
    for case in CASES:
        if not case["accept"] or case["kind"] not in surface:
            continue
        parsed = _parse(case)
        document = parsed.model_dump(mode="python", by_alias=True)
        jsonschema.Draft202012Validator(
            c.schema_for(surface[case["kind"]])
        ).validate(document)


def test_export_schemas_writes_all_surfaces(tmp_path: Path) -> None:
    written = c.export_schemas(tmp_path)
    assert [path.name for path in written] == [
        "event.schema.json",
        "experiment.schema.json",
        "protocol.schema.json",
        "report.schema.json",
    ]
    for path in written:
        assert json.loads(path.read_text(encoding="utf-8"))["$schema"] == (
            "https://json-schema.org/draft/2020-12/schema"
        )
