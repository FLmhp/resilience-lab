"""Unit tests for optional HAM backend selection and single-owner guard."""

from __future__ import annotations

from pathlib import Path

import pytest

from resiliencelab import ham


def test_supervisor_is_the_default_even_when_ham_exists() -> None:
    assert ham.default_backend() == "supervisor"
    assert ham.select_backend(None, ham_available=True) == "supervisor"
    assert ham.select_backend("", ham_available=True) == "supervisor"
    assert ham.select_backend("supervisor", ham_available=True) == "supervisor"


def test_ham_requires_an_explicit_request_and_availability() -> None:
    with pytest.raises(ham.HamUnavailable):
        ham.select_backend("ham", ham_available=False)
    assert ham.select_backend("ham", ham_available=True) == "ham"


def test_unknown_backend_is_rejected() -> None:
    with pytest.raises(ham.HamBackendError):
        ham.select_backend("watchdog", ham_available=True)


def test_only_one_backend_can_own_a_run(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "11111111-2222-3333-4444-555555555555"
    first = ham.RunOwnership(run_dir)
    first.acquire("supervisor")
    try:
        assert first.owner() == "supervisor"
        assert (run_dir / ham.OWNER_FILE).is_file()
        with pytest.raises(ham.OwnerConflict):
            ham.RunOwnership(run_dir).acquire("ham")
    finally:
        first.release()
    assert not (run_dir / ham.OWNER_FILE).exists()
    assert first.owner() is None


def test_released_run_can_be_reclaimed_by_ham(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "run"
    with ham.RunOwnership(run_dir) as ownership:
        ownership.acquire("supervisor")
    with ham.RunOwnership(run_dir) as ownership:
        ownership.acquire("ham")
        assert ownership.owner() == "ham"
    assert not (run_dir / ham.OWNER_FILE).exists()


def test_supervisor_run_evidence_blocks_ham(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "run"
    run_dir.mkdir(parents=True)
    (run_dir / ham.SUPERVISOR_EVIDENCE).write_text("", encoding="utf-8")
    with pytest.raises(ham.OwnerConflict):
        ham.RunOwnership(run_dir).acquire("ham")
    assert not (run_dir / ham.OWNER_FILE).exists()


def test_unknown_owner_marker_is_not_trusted(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "run"
    run_dir.mkdir(parents=True)
    (run_dir / ham.OWNER_FILE).write_text("backend=impostor\n", encoding="utf-8")
    ownership = ham.RunOwnership(run_dir)
    assert ownership.owner() is None
    with pytest.raises(ham.OwnerConflict):
        ownership.acquire("ham")


def test_one_owner_instance_cannot_claim_twice(tmp_path: Path) -> None:
    ownership = ham.RunOwnership(tmp_path / "run")
    ownership.acquire("ham")
    try:
        with pytest.raises(ham.OwnerConflict):
            ownership.acquire("ham")
    finally:
        ownership.release()


def test_unknown_backend_cannot_be_claimed(tmp_path: Path) -> None:
    with pytest.raises(ham.HamBackendError):
        ham.RunOwnership(tmp_path / "run").acquire("guardian")
