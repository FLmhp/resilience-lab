"""Synthetic checks for the release package builder and offline verifier."""

import hashlib
import json
import shutil
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

import rl_package

MATRIX_ID = "20261206T160300Z-a3b00233"
BUILD_ID = "20261206T095529Z-f60ac6a6"
RUN_ID = "01234567-89ab-4cde-8f01-23456789abcd"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _public_list(*paths: str) -> str:
    return (
        "# Public file list\n\n## Complete public file list\n\n```text\n"
        + "\n".join(paths)
        + "\n```\n"
    )


def _git_repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    repo = tmp_path / "repo"
    repo.mkdir()
    run = ["git", "-C", str(repo)]
    subprocess.run([*run, "init", "-q"], check=True)
    subprocess.run([*run, "config", "user.email", "fixture@example.invalid"], check=True)
    subprocess.run([*run, "config", "user.name", "Fixture"], check=True)
    return repo


def _commit(repo: Path, message: str = "fixture") -> str:
    run = ["git", "-C", str(repo)]
    subprocess.run([*run, "add", "-A"], check=True)
    subprocess.run([*run, "commit", "-q", "-m", message], check=True)
    return subprocess.run(
        [*run, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def test_public_list_parser_reads_only_the_complete_block() -> None:
    text = (
        "# Intro\n\n```text\nnot/a/file\n```\n\n"
        "## Complete public file list\n\n```text\nb.py\na.md\n```\n\nAfter\n"
    )
    assert rl_package.parse_public_list(text) == ["a.md", "b.py"]


def test_public_list_parser_rejects_unsafe_paths() -> None:
    with pytest.raises(rl_package.PackageError):
        rl_package.parse_public_list(
            "## Complete public file list\n\n```text\n../escape\n```\n"
        )


def test_source_plan_reports_listed_and_tracked_gaps(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    (repo / "README.md").write_text("readme\n", encoding="utf-8")
    (repo / "private.txt").write_text("private\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs/PUBLIC_FILE_LIST.md").write_text(
        _public_list("README.md", "docs/PUBLIC_FILE_LIST.md", "missing.md"),
        encoding="utf-8",
    )
    _commit(repo)
    plan = rl_package.plan_source(repo, "HEAD")
    assert plan.shippable == ("README.md", "docs/PUBLIC_FILE_LIST.md")
    assert plan.listed_not_in_ref == ("missing.md",)
    assert plan.tracked_not_listed == ("private.txt",)


def test_source_archive_is_deterministic_and_restricted(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    (repo / "README.md").write_text("readme\n", encoding="utf-8")
    (repo / "private.txt").write_text("private\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs/PUBLIC_FILE_LIST.md").write_text(
        _public_list("README.md", "docs/PUBLIC_FILE_LIST.md"), encoding="utf-8"
    )
    _commit(repo)
    plan = rl_package.plan_source(repo, "HEAD")
    first = tmp_path / "first.tar.gz"
    second = tmp_path / "second.tar.gz"
    info = rl_package.build_source_archive(repo, plan, first)
    rl_package.build_source_archive(repo, plan, second)
    assert first.read_bytes() == second.read_bytes()
    assert info["files"] == 2
    with tarfile.open(first, "r:gz") as archive:
        names = {
            member.name.split("/", 1)[1]
            for member in archive.getmembers()
            if member.isfile() and "/" in member.name
        }
    assert names == {"README.md", "docs/PUBLIC_FILE_LIST.md"}


def test_scan_counts_categories_without_retaining_values() -> None:
    identity = rl_package.PrivateIdentity(
        profile="FixtureProfile", guest_account="FixtureGuest"
    )
    text = "\n".join([
        "C:" + "\\" + "Users" + "\\FixtureProfile\\notes.txt",
        "address " + ".".join(("198", "51", "100", "7")),
        "fingerprint SHA256:" + "A" * 43,
        "account FixtureGuest",
        '"target_boot_id": "00000000-0000-0000-0000-000000000000"',
        '"alias": "fixture-alias"',
    ])
    result = rl_package.scan_bytes(text.encode("utf-8"), identity)
    assert result.private["windows-user-path"] == 1
    assert result.private["windows-profile"] == 1
    assert result.private["non-loopback-ipv4"] == 1
    assert result.private["ssh-fingerprint"] == 1
    assert result.private["guest-account"] == 1
    assert result.private["target-alias-field"] == 1
    assert result.informational["boot-id"] == 1
    assert result.distinct["boot-id"] == 1
    rendered = json.dumps({"private": result.private, "distinct": result.distinct})
    assert "FixtureProfile" not in rendered
    assert ".".join(("198", "51", "100", "7")) not in rendered


def test_sanitize_document_replaces_fields_deterministically() -> None:
    raw = json.dumps({"target": {"alias": "fixture-alias"}, "run_id": "r"}).encode()
    first, rules = rl_package.sanitize_document("p1-03-trace-guest-check.json", raw)
    second, rules_again = rl_package.sanitize_document(
        "p1-03-trace-guest-check.json", raw
    )
    assert first == second
    assert rules == rules_again
    assert b"fixture-alias" not in first
    assert b"<target-alias>" in first
    assert rules[0]["pointer"] == "/target/alias"
    identity = rl_package.PrivateIdentity(guest_host="fixture-alias")
    assert not rl_package.scan_bytes(first, identity).private
    qemu = json.dumps({
        "release": "/data/home/FixtureGuest/resiliencelab/bin/rl-x"
    }).encode()
    sanitized, qemu_rules = rl_package.sanitize_document("qemu-c02.json", qemu)
    assert b"FixtureGuest" not in sanitized
    assert b"<target-release>" in sanitized
    assert qemu_rules[0]["pointer"] == "/release"


def test_sanitize_document_passes_through_receipts_without_rules() -> None:
    data = b"# text"
    assert rl_package.sanitize_document("LLM_DIAGNOSTICS_RECEIPT.md", data) == (data, [])


def test_manifest_check_rejects_hash_mismatch_and_path_escape(tmp_path: Path) -> None:
    base = tmp_path / "bundle"
    base.mkdir()
    (base / "a.txt").write_bytes(b"a")
    digest = _sha(b"a")
    manifest = tmp_path / "MANIFEST.sha256"
    manifest.write_text(f"{digest}  a.txt\n", encoding="utf-8")
    problems: list[str] = []
    assert rl_package._check_manifest(base, manifest, problems, "test") == 1
    assert problems == []
    manifest.write_text(f"{'0' * 64}  a.txt\n", encoding="utf-8")
    problems = []
    assert rl_package._check_manifest(base, manifest, problems, "test") == 0
    assert any("hash mismatch" in problem for problem in problems)
    manifest.write_text(f"{digest}  ../a.txt\n", encoding="utf-8")
    problems = []
    rl_package._check_manifest(base, manifest, problems, "test")
    assert problems


def test_manifest_coverage_rejects_unlisted_files(tmp_path: Path) -> None:
    base = tmp_path / "bundle"
    base.mkdir()
    (base / "a.txt").write_bytes(b"a")
    (base / "extra.txt").write_bytes(b"extra")
    manifest = tmp_path / "MANIFEST.sha256"
    manifest.write_text(f"{_sha(b'a')}  a.txt\n", encoding="utf-8")
    problems: list[str] = []
    rl_package._manifest_coverage(base, manifest, problems, "test", "MANIFEST.sha256")
    assert any("unlisted" in problem for problem in problems)


def _mini_evidence(tmp_path: Path) -> tuple[Path, bytes]:
    evidence = tmp_path / "evidence"
    run_dir = evidence / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    events = b'{"schema_version":1}\n'
    (run_dir / "events.ndjson").write_bytes(events)
    matrix = {
        "matrix_id": MATRIX_ID,
        "environment": {"build_id": BUILD_ID, "source_revision": "0" * 40},
        "rows": [{
            "case": "B01",
            "round": 1,
            "scenario": "baseline",
            "mode": "protected",
            "run_id": RUN_ID,
            "events": {
                "bundle_path": f"runs/{RUN_ID}/events.ndjson",
                "sha256": _sha(events),
            },
            "verification": {"verdict": "PASS", "metrics": {}},
        }],
    }
    (evidence / "matrix.json").write_text(json.dumps(matrix), encoding="utf-8")
    verification = {
        "run_id": RUN_ID,
        "experiment": "experiments/baseline.yaml",
        "mode": "protected",
        "verdict": "PASS",
        "events_sha256_recorded": _sha(events),
        "events_sha256_shipped": _sha(events),
        "raw_log_modified": False,
        "verification": {"verdict": "PASS", "metrics": {}},
    }
    (run_dir / "verification.json").write_text(
        json.dumps(verification), encoding="utf-8"
    )
    (evidence / "MANIFEST.sha256").write_text(
        f"{_sha(events)}  runs/{RUN_ID}/events.ndjson\n", encoding="utf-8"
    )
    files = {
        "matrix.json": (evidence / "matrix.json").read_bytes(),
        "MANIFEST.sha256": (evidence / "MANIFEST.sha256").read_bytes(),
        f"runs/{RUN_ID}/events.ndjson": events,
        f"runs/{RUN_ID}/verification.json": (run_dir / "verification.json").read_bytes(),
    }
    (evidence / "MANIFEST.release.sha256").write_text(
        "".join(f"{_sha(data)}  {name}\n" for name, data in sorted(files.items())),
        encoding="utf-8",
    )
    return evidence, events


def test_check_release_compares_verifier_verdict(tmp_path: Path) -> None:
    evidence, _events = _mini_evidence(tmp_path)
    fake = SimpleNamespace(
        verdict=SimpleNamespace(value="PASS"), run_id=RUN_ID, metrics={}
    )
    with (
        mock.patch.object(rl_package, "verify_run", return_value=fake),
        mock.patch.object(rl_package, "_load_experiment", return_value=object()),
    ):
        problems, counts = rl_package.check_release(evidence, root=tmp_path)
    assert problems == []
    assert counts["runs"] == 1
    assert counts["verdicts"] == 1
    record = evidence / "runs" / RUN_ID / "verification.json"
    data = json.loads(record.read_text(encoding="utf-8"))
    data["verdict"] = "FAIL"
    record.write_text(json.dumps(data), encoding="utf-8")
    manifest = evidence / "MANIFEST.release.sha256"
    entries = manifest.read_text(encoding="utf-8").splitlines()
    manifest.write_text(
        "".join(
            f"{_sha(record.read_bytes())}  runs/{RUN_ID}/verification.json\n"
            if line.endswith(f"runs/{RUN_ID}/verification.json")
            else line + "\n"
            for line in entries
        ),
        encoding="utf-8",
    )
    with (
        mock.patch.object(rl_package, "verify_run", return_value=fake),
        mock.patch.object(rl_package, "_load_experiment", return_value=object()),
    ):
        problems, _counts = rl_package.check_release(evidence, root=tmp_path)
    assert any("differs from recorded" in problem for problem in problems)


def _release_repo(tmp_path: Path) -> Path:
    repo = _git_repo(tmp_path)
    (repo / "README.md").write_text("# Fixture\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs/RELEASE_PACKAGE.md").write_text("# Package\n", encoding="utf-8")
    (repo / "docs/PUBLIC_FILE_LIST.md").write_text(
        _public_list(
            "README.md", "docs/RELEASE_PACKAGE.md", "docs/PUBLIC_FILE_LIST.md"
        ),
        encoding="utf-8",
    )
    (repo / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- one change\n\n## [Old]\n\n- old change\n",
        encoding="utf-8",
    )
    (repo / "docs/FINAL_ACCEPTANCE_REPORT.md").write_text(
        "# Final\n\n## Frozen identity\n\n| Item | Value |\n\n"
        "## Gate summary\n\n| Gate | Result |\n| --- | --- |\n| G0 | PASS |\n\n"
        "## Final matrix results (VMware, 2 vCPU / 2 GiB, 3 rounds)\n\n"
        "| Case | Mode |\n| --- | --- |\n| B01 | protected |\n\n"
        "## Residual risks\n\n- one risk\n\n## Freeze statement\n\n- not quoted\n",
        encoding="utf-8",
    )
    commit = _commit(repo)
    matrix = repo / "artifacts/matrix" / MATRIX_ID
    run_dir = matrix / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    events = b'{"schema_version":1}\n'
    (run_dir / "events.ndjson").write_bytes(events)
    (matrix / "SUMMARY.md").write_text(
        f"| Item | Value |\n| --- | --- |\n| Build ID | `{BUILD_ID}` |\n"
        f"| Source revision | `{commit}` |\n",
        encoding="utf-8",
    )
    (matrix / "matrix.json").write_text(json.dumps({
        "matrix_id": MATRIX_ID,
        "environment": {"build_id": BUILD_ID, "source_revision": commit},
        "rows": [{
            "case": "B01",
            "round": 1,
            "scenario": "baseline",
            "mode": "protected",
            "run_id": RUN_ID,
            "events": {
                "bundle_path": f"runs/{RUN_ID}/events.ndjson",
                "sha256": _sha(events),
            },
            "verification": {
                "verdict": "PASS",
                "events_sha256": _sha(events),
                "metrics": {},
            },
        }],
    }), encoding="utf-8")
    (matrix / "MANIFEST.sha256").write_text(
        f"{_sha(events)}  runs/{RUN_ID}/events.ndjson\n", encoding="utf-8"
    )
    build_dir = repo / "artifacts/build" / BUILD_ID
    build_dir.mkdir(parents=True)
    (build_dir / "manifest.json").write_text(json.dumps({
        "build_id": BUILD_ID, "source_revision": commit
    }), encoding="utf-8")
    baseline = repo / "artifacts/baseline/p0-g3"
    baseline.mkdir(parents=True)
    manifest_sha = _sha((matrix / "MANIFEST.sha256").read_bytes())
    (baseline / "provenance-chain.json").write_text(json.dumps({
        "matrix_id": MATRIX_ID,
        "build_id": BUILD_ID,
        "git_sha": commit,
        "matrix_manifest_sha256": manifest_sha,
        "result": "PASS",
    }), encoding="utf-8")
    return repo


def test_package_builds_a_verifiable_bundle(tmp_path: Path) -> None:
    repo = _release_repo(tmp_path)
    release_root = repo / "artifacts/release"
    code = rl_package.package(
        "HEAD", MATRIX_ID, "test", root=repo, release_root=release_root
    )
    assert code == rl_package.PASS
    out = release_root / "test"
    assert (out / "SHA256SUMS").is_file()
    assert (out / "evidence/runs" / RUN_ID / "events.ndjson").read_bytes() == (
        b'{"schema_version":1}\n'
    )
    with tarfile.open(next((out / "source").glob("*.tar.gz")), "r:gz") as archive:
        names = {
            member.name.split("/", 1)[1]
            for member in archive.getmembers()
            if member.isfile() and "/" in member.name
        }
    assert names == {"README.md", "docs/PUBLIC_FILE_LIST.md", "docs/RELEASE_PACKAGE.md"}
    record = json.loads((out / "BUILD_RECORD.json").read_text(encoding="utf-8"))
    assert record["privacy_scan"]["findings_remaining"] == {}
    assert record["tag"]["created"] is False
    fake = SimpleNamespace(
        verdict=SimpleNamespace(value="PASS"), run_id=RUN_ID, metrics={}
    )
    with (
        mock.patch.object(rl_package, "verify_run", return_value=fake),
        mock.patch.object(rl_package, "_load_experiment", return_value=object()),
    ):
        problems, counts = rl_package.check_release(out, root=repo)
    assert problems == []
    assert counts["runs"] == 1


def test_release_notes_quote_only_named_sections(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- one change\n\n"
        "## [Old]\n\n- old change\n",
        encoding="utf-8",
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/FINAL_ACCEPTANCE_REPORT.md").write_text(
        "# Final\n\n## Frozen identity\n\n| Item | Value |\n\n"
        "## Gate summary\n\n| Gate | Result |\n| --- | --- |\n| G0 | PASS |\n\n"
        "## Final matrix results (VMware, 2 vCPU / 2 GiB, 3 rounds)\n\n"
        "| Case | Mode |\n\n## Residual risks\n\n- one risk\n\n"
        "## Freeze statement\n\n- not quoted\n",
        encoding="utf-8",
    )
    plan = rl_package.SourcePlan(
        ref="HEAD",
        commit="1" * 40,
        listed=(),
        shippable=(),
        listed_not_in_ref=(),
        tracked_not_listed=(),
    )
    bundle = rl_package.MatrixBundle(
        root=tmp_path,
        matrix_id=MATRIX_ID,
        data={},
        summary="",
        build_id=BUILD_ID,
        source_revision="0" * 40,
        manifest_sha256="",
        build_manifest=tmp_path / "manifest.json",
    )
    notes = rl_package._release_notes(tmp_path, plan, bundle, "test")
    assert "one change" in notes
    assert "| G0 | PASS |" in notes
    assert "one risk" in notes
    assert "old change" not in notes
    assert "not quoted" not in notes
