"""QA-03: rebuild the evidence chain for a matrix bundle and verify it independently.

For every live row this re-reads the raw event log from the bundle, recomputes
its SHA-256, runs the host verifier in a fresh pass, and compares the verdict
and metrics with what the matrix recorded. It also links the chain

    Git SHA -> build id -> target binary hashes -> experiment config hash
    -> run id -> raw event log -> verification verdict -> manifest hash

Usage: python scripts/rl_provenance.py <matrix-id> [--out PATH]

Nothing in the bundle is modified. The result is a derived report.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "host"))

from resiliencelab.evidence import verify_run  # noqa: E402

# Scenario name -> frozen experiment file. An unknown scenario is an error.
SCENARIO_FILES = {
    "baseline": "experiments/baseline.yaml",
    "fusion-crash": "experiments/fusion-crash.yaml",
    "fusion-delay": "experiments/fusion-delay.yaml",
    "fusion-restart-exhaust": "experiments/fusion-restart-exhaust.yaml",
}
# Rows that do not record a scenario or mode: E02 runs the protected baseline
# (see scripts/rl_matrix.py _e02).
ROW_DEFAULTS = {"E02": ("baseline", "protected")}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()


def build(matrix_id: str) -> dict:
    bundle = ROOT / "artifacts" / "matrix" / matrix_id
    matrix = json.loads((bundle / "matrix.json").read_text(encoding="utf-8"))
    summary = (bundle / "SUMMARY.md").read_text(encoding="utf-8")
    build_id = next(
        line.split("`")[1] for line in summary.splitlines() if line.startswith("| Build ID |")
    )
    source = next(
        line.split("`")[1]
        for line in summary.splitlines()
        if line.startswith("| Source revision |")
    )
    manifest = json.loads(
        (ROOT / "artifacts" / "build" / build_id / "manifest.json").read_text(encoding="utf-8")
    )
    problems: list[str] = []
    if manifest.get("source_revision") != source:
        problems.append("build manifest source revision differs from the matrix summary")
    code_diff: list[str] | None = None
    try:
        _git("cat-file", "-e", f"{source}^{{commit}}")
    except subprocess.CalledProcessError:
        problems.append("source revision is not a commit in this repository")
    else:
        # Program-code differences between the tested commit and HEAD.
        changed = _git("diff", "--name-only", source, "HEAD", "--", "target", "host", "ui")
        code_diff = [name for name in changed.splitlines() if name]
    manifest_sha = _sha256(bundle / "MANIFEST.sha256")

    # Manifest hashes: every listed file must exist and hash to its entry.
    manifest_entries = 0
    for line in (bundle / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, rel = line.split("  ", 1)
        manifest_entries += 1
        target = bundle / rel
        if not target.is_file() or _sha256(target) != digest:
            problems.append(f"manifest mismatch: {rel}")

    rows = []
    for row in matrix["rows"]:
        run_id = row.get("run_id")
        if not run_id:
            rows.append({"case": row["case"], "live": False, "note": "no live run in this row"})
            continue
        log = bundle / row["events"]["bundle_path"]
        entry = {
            "case": row["case"],
            "round": row.get("round"),
            "run_id": run_id,
            "config_hash_expected": row.get("expected_config_hash"),
            "events_path": row["events"]["bundle_path"],
        }
        if not log.is_file():
            problems.append(f"{row['case']}: raw log missing")
            entry["verdict_independent"] = "MISSING"
            rows.append(entry)
            continue
        recomputed = _sha256(log)
        entry["events_sha256"] = recomputed
        entry["sha256_matches_matrix"] = recomputed == row["events"]["sha256"]
        default_scenario, default_mode = ROW_DEFAULTS.get(row["case"], (None, None))
        scenario = row.get("scenario") or default_scenario
        mode = row.get("mode") or default_mode
        if scenario not in SCENARIO_FILES or mode not in ("protected", "unprotected"):
            problems.append(f"{row['case']}: unknown scenario {scenario!r} or mode {mode!r}")
            entry["verdict_independent"] = "NOT_VERIFIED"
            rows.append(entry)
            continue
        evidence = verify_run(log.read_bytes(), ROOT / SCENARIO_FILES[scenario], mode)
        entry["verdict_independent"] = evidence.verdict.value
        entry["verdict_recorded"] = row["verdict"]
        entry["metrics_independent"] = {k: str(v) for k, v in evidence.metrics.items()}
        entry["metrics_match"] = all(
            str(evidence.metrics.get(k)) == str(v)
            for k, v in row["verification"]["metrics"].items()
            if k in evidence.metrics
        )
        entry["reasons"] = [r.code for r in evidence.reasons]
        if not entry["sha256_matches_matrix"]:
            problems.append(f"{row['case']}/{run_id}: log hash differs from the matrix record")
        if evidence.verdict.value != row["verdict"]:
            problems.append(f"{row['case']}/{run_id}: independent verdict differs")
        if not entry["metrics_match"]:
            problems.append(f"{row['case']}/{run_id}: metrics differ")
        rows.append(entry)

    return {
        "schema": "resiliencelab.provenance/1",
        "matrix_id": matrix_id,
        "git_sha": source,
        "build_id": build_id,
        "target_binary_sha256": dict(manifest.get("files", {})),
        "matrix_manifest_sha256": manifest_sha,
        "matrix_manifest_entries": manifest_entries,
        "head_sha": _git("rev-parse", "HEAD"),
        "program_code_changed_since_tested_commit": code_diff,
        "verifier": "host/resiliencelab/evidence.py verify_run",
        "rows": rows,
        "live_rows": sum(1 for r in rows if r.get("run_id")),
        "problems": problems,
        "result": "PASS" if not problems else "FAIL",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("matrix_id")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = build(args.matrix_id)
    out = args.out or ROOT / "artifacts" / "baseline" / "p0-g3" / "provenance-chain.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"provenance {report['result']}: {report['live_rows']} live rows, "
        f"{len(report['problems'])} problems, report {out.relative_to(ROOT)}"
    )
    for problem in report["problems"]:
        print(f"  - {problem}")
    return 0 if report["result"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
