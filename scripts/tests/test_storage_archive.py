"""Synthetic checks for storage inventory, archival, and cleanup boundaries."""

import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import rl_storage as storage
from rl_evidence import Run
from rl_storage import (
    MAX_FILE_BYTES,
    MAX_RUN_BYTES,
    Pin,
    RunView,
)
from rl_target import _Blocked, _Failed, _Target, _target_record

BUILD_ID = "20261205T163017Z-994fa6c8"
OTHER_BUILD_ID = "20261206T050612Z-7600887a"
RUN_ID = "3e4cd02b-6624-40b3-9160-0aa4eb5b2710"


class FakeEvidence:
    """Minimal local evidence sink without subprocess or network access."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.session = "20261206T100001Z-a3b00110"


def _pin(build_id: str = BUILD_ID) -> Pin:
    return Pin(
        build_id=build_id,
        release=f"/data/home/fixture-user/resiliencelab/bin/rl-{build_id}",
        scp_mode="sftp",
    )


def _target(root: Path) -> _Target:
    return _Target(
        vmx=root / "project.vmx",
        ip="127.0.0.1",
        alias="qnx-target",
        user="fixture-user",
        port=22,
        workdir="/data/home/fixture-user/resiliencelab",
        fingerprint="SHA256:" + "A" * 43 + "=",
        scp_mode="sftp",
        pin=root / "known-hosts",
        ssh="ssh",
        scp="scp",
        ssh_keygen="ssh-keygen",
    )


def _view(
    *,
    run_id: str = RUN_ID,
    files: dict[str, int] | None = None,
    log: int | None = None,
    problems: set[str] | None = None,
    dir_kib: int | None = 12,
    log_kib: int | None = 4,
) -> RunView:
    view = RunView(
        run_id=run_id,
        has_dir=files is not None,
        dir_kib=dir_kib,
        files=dict(files or {}),
        log_bytes=log,
        log_kib=log_kib,
    )
    if problems:
        view.problems.update(problems)
    return view


def _inventory(*lines: str) -> str:
    return "\n".join((*lines, "RL_DONE"))


def _fake_reader(contents: dict[str, bytes]):
    def read(
        evidence: FakeEvidence,
        target: _Target,
        pin: Pin,
        relative: str,
        expected: int,
        temporary: Path,
        slot: int,
        legacy: bool,
    ) -> tuple[str, Path, bool]:
        data = contents[relative]
        path = temporary / f"read-{slot}.bin"
        path.write_bytes(data)
        return hashlib.sha256(data).hexdigest(), path, legacy

    return read


class InventoryTests(unittest.TestCase):
    """The listing is bounded and every ambiguous shape fails closed."""

    def test_valid_listing_records_run_files_and_log(self) -> None:
        inventory = storage._parse_inventory(_inventory(
            f"RL_RUN {RUN_ID} 14",
            "RL_FILE events.ndjson 5",
            "RL_FILE gateway-run 2",
            f"RL_LOG {RUN_ID}.supervisor.log 3 4",
        ))
        view = inventory.runs[RUN_ID]
        self.assertTrue(view.has_dir)
        self.assertEqual(view.dir_kib, 14)
        self.assertEqual(view.files, {"events.ndjson": 5, "gateway-run": 2})
        self.assertEqual(view.log_bytes, 3)
        self.assertEqual(view.log_kib, 4)
        self.assertEqual(inventory.unexpected, 0)

    def test_unknown_link_hidden_and_limit_are_problems(self) -> None:
        inventory = storage._parse_inventory(_inventory(
            f"RL_RUN {RUN_ID} 14",
            "RL_FILE_UNKNOWN",
            "RL_FILE_LINK events.ndjson",
            "RL_FILE_OTHER gateway-run",
            "RL_FILE_LIMIT",
            "RL_DIR_HIDDEN",
            "RL_ENTRY_LINK",
            "RL_ENTRY_UNKNOWN",
            "RL_HIDDEN",
        ))
        self.assertEqual(inventory.unexpected, 2)
        self.assertTrue(inventory.hidden)
        self.assertEqual(
            inventory.runs[RUN_ID].problems,
            {"unknown", "link-file", "other-file", "limit", "hidden"},
        )

    def test_log_only_run_and_log_before_directory_are_supported(self) -> None:
        inventory = storage._parse_inventory(_inventory(
            f"RL_LOG {RUN_ID}.supervisor.log 3 4",
            f"RL_RUN {RUN_ID} 14",
            "RL_FILE events.ndjson 5",
        ))
        view = inventory.runs[RUN_ID]
        self.assertTrue(view.has_dir)
        self.assertEqual(view.log_bytes, 3)
        self.assertEqual(view.files, {"events.ndjson": 5})

    def test_malformed_or_incomplete_output_is_blocked(self) -> None:
        cases = (
            f"RL_RUN {RUN_ID} 1",
            f"RL_RUN {RUN_ID} 1\nRL_FILE ../escape 1",
            f"RL_RUN {RUN_ID} 1\nRL_FILE events.ndjson 1\nRL_FILE events.ndjson 1",
            "RL_FILE events.ndjson 1",
            "not a protocol line",
        )
        for stdout in cases:
            with self.subTest(stdout=stdout), self.assertRaises(_Blocked):
                storage._parse_inventory(stdout)

    def test_invalid_run_name_is_unexpected_not_a_run(self) -> None:
        inventory = storage._parse_inventory(_inventory(
            "RL_RUN ../escape 1",
            "RL_FILE events.ndjson 1",
        ))
        self.assertEqual(inventory.unexpected, 2)
        self.assertEqual(inventory.runs, {})

    def test_oversize_file_and_run_are_problems(self) -> None:
        inventory = storage._parse_inventory(_inventory(
            f"RL_RUN {RUN_ID} 1",
            f"RL_FILE events.ndjson {MAX_FILE_BYTES + 1}",
            f"RL_LOG {RUN_ID}.supervisor.log {MAX_RUN_BYTES} 1",
        ))
        self.assertEqual(
            inventory.runs[RUN_ID].problems, {"oversize", "run-oversize"}
        )

    def test_truncated_listing_is_flagged(self) -> None:
        inventory = storage._parse_inventory(_inventory(
            f"RL_RUN {RUN_ID} 1", "RL_LIMIT"
        ))
        self.assertTrue(inventory.truncated)

    def test_absent_runs_directory_is_an_empty_inventory(self) -> None:
        inventory = storage._parse_inventory("RL_NORUNS")
        self.assertEqual(inventory.runs, {})
        self.assertFalse(inventory.truncated)


class PinTests(unittest.TestCase):
    """Only receipts for this exact target and release namespace are pinned."""

    def test_matching_receipt_is_pinned(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            target = _target(Path(temporary))
            receipt = {
                "build_id": BUILD_ID,
                "target": _target_record(target),
                "release_dir": target.release_dir(BUILD_ID),
                "scp_mode": "sftp",
            }
            self.assertEqual(storage._pin_from_receipt(receipt, target), _pin())

    def test_other_target_release_or_mode_is_not_pinned(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            target = _target(Path(temporary))
            receipt = {
                "build_id": BUILD_ID,
                "target": _target_record(target),
                "release_dir": target.release_dir(BUILD_ID),
                "scp_mode": "sftp",
            }
            wrong_target = dict(receipt, target={**receipt["target"], "alias": "another-fixture"})
            wrong_release = dict(receipt, release_dir="/data/other")
            wrong_mode = dict(receipt, scp_mode="other")
            for payload in (wrong_target, wrong_release, wrong_mode):
                with self.subTest(payload=payload):
                    self.assertIsNone(storage._pin_from_receipt(payload, target))

    def test_explicit_pin_must_match_requested_build(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = _target(root)
            receipts = root / "artifacts/build/receipts"
            receipts.mkdir(parents=True)
            receipt = {
                "build_id": BUILD_ID,
                "target": _target_record(target),
                "release_dir": target.release_dir(BUILD_ID),
                "scp_mode": "sftp",
            }
            (receipts / f"{BUILD_ID}.json").write_text(
                json.dumps(receipt), encoding="utf-8"
            )
            self.assertEqual(
                storage._pin(FakeEvidence(root), target, BUILD_ID), _pin()
            )
            with self.assertRaises(_Blocked):
                storage._pin(FakeEvidence(root), target, OTHER_BUILD_ID)


class ReadTwiceTests(unittest.TestCase):
    """Two independent reads plus a size guard decide byte verification."""

    def _run(
        self,
        reads: list[bytes],
        *,
        expected: int,
        guard_error: Exception | None = None,
    ) -> tuple[str, bytes, bool]:
        with tempfile.TemporaryDirectory() as temporary:
            queue = list(reads)

            def download(
                evidence: FakeEvidence,
                target: _Target,
                pin: Pin,
                relative: str,
                destination: Path,
                legacy: bool,
            ) -> bool:
                destination.write_bytes(queue.pop(0))
                return legacy

            def guard(*args: object) -> None:
                if guard_error is not None:
                    raise guard_error

            with (
                mock.patch.object(storage, "_download", side_effect=download),
                mock.patch.object(storage, "_guard_size", side_effect=guard),
            ):
                digest, path, legacy = storage._read_twice(
                    FakeEvidence(Path(temporary)),
                    _target(Path(temporary)),
                    _pin(),
                    f"runs/{RUN_ID}/events.ndjson",
                    expected,
                    Path(temporary),
                    0,
                    False,
                )
                return digest, path.read_bytes(), legacy

    def test_identical_reads_return_the_first_copy(self) -> None:
        digest, data, legacy = self._run([b"same", b"same"], expected=4)
        self.assertEqual(digest, hashlib.sha256(b"same").hexdigest())
        self.assertEqual(data, b"same")
        self.assertFalse(legacy)

    def test_changed_bytes_expected_size_or_guard_fail(self) -> None:
        cases = (
            ([b"one", b"two"], 3, None),
            ([b"one", b"one"], 4, None),
            ([b"one", b"one"], 3, _Failed("guard changed")),
        )
        for reads, expected, guard_error in cases:
            with self.subTest(reads=reads, expected=expected):
                with self.assertRaises(_Failed):
                    self._run(reads, expected=expected, guard_error=guard_error)


class ArchiveTests(unittest.TestCase):
    """Destination files are exclusive, preserved, and receipted."""

    def _archive(
        self, root: Path, view: RunView, contents: dict[str, bytes]
    ) -> tuple[str, dict[str, tuple[int, str]]]:
        temporary = root / "tmp"
        temporary.mkdir(exist_ok=True)
        with mock.patch.object(storage, "_read_twice", side_effect=_fake_reader(contents)):
            return storage._archive_run(
                FakeEvidence(root), _target(root), _pin(), view, temporary
            )

    def test_archive_writes_files_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            view = _view(files={"events.ndjson": 5})
            relative = f"runs/{RUN_ID}/events.ndjson"
            status, verified = self._archive(root, view, {relative: b"five!"})
            self.assertEqual(status, "archived")
            archive = root / "artifacts/archive" / BUILD_ID / "runs"
            self.assertEqual((archive / RUN_ID / "events.ndjson").read_bytes(), b"five!")
            manifest = json.loads((archive / f"{RUN_ID}.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["files"]["events.ndjson"]["bytes"], 5)
            self.assertEqual(verified["events.ndjson"][1], hashlib.sha256(b"five!").hexdigest())

    def test_archiving_two_runs_preserves_the_first_manifest_and_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scratch = root / "scratch"
            scratch.mkdir()
            evidence = FakeEvidence(root)
            target = _target(root)
            pin = _pin()
            other_id = "6f11832a-f470-49bf-91e2-93f4b7ff7775"
            contents = {
                f"runs/{RUN_ID}/events.ndjson": b"first\n",
                f"runs/{other_id}/events.ndjson": b"second\n",
            }

            def download(_evidence, _target, _pin, relative, destination, legacy):
                destination.write_bytes(contents[relative])
                return legacy

            with (
                mock.patch.object(storage, "_download", side_effect=download),
                mock.patch.object(storage, "_guard_size"),
            ):
                for run_id in (RUN_ID, other_id):
                    size = len(contents[f"runs/{run_id}/events.ndjson"])
                    storage._archive_run(
                        evidence, target, pin,
                        _view(run_id=run_id, files={"events.ndjson": size}), scratch,
                    )
            for run_id in (RUN_ID, other_id):
                original = contents[f"runs/{run_id}/events.ndjson"]
                archived = storage._archive_file(evidence, pin, run_id, "events.ndjson")
                manifest = json.loads(storage._manifest_path(evidence, pin, run_id).read_bytes())
                self.assertEqual(archived.read_bytes(), original)
                self.assertEqual(
                    manifest["files"]["events.ndjson"]["sha256"],
                    hashlib.sha256(original).hexdigest(),
                )

    def test_incomplete_event_log_is_archived_without_parsing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            view = _view(files={"events.ndjson": 9})
            relative = f"runs/{RUN_ID}/events.ndjson"
            status, _verified = self._archive(root, view, {relative: b'{"kind":"'})
            self.assertEqual(status, "archived")
            destination = root / "artifacts/archive" / BUILD_ID / "runs" / RUN_ID / "events.ndjson"
            self.assertEqual(destination.read_bytes(), b'{"kind":"')

    def test_unknown_or_symlink_problem_refuses_archive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            view = _view(files={"events.ndjson": 4}, problems={"link-file"})
            relative = f"runs/{RUN_ID}/events.ndjson"
            with self.assertRaises(_Failed):
                self._archive(root, view, {relative: b"same"})
            self.assertFalse((root / "artifacts/archive").exists())

    def test_existing_identical_file_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            view = _view(files={"events.ndjson": 4})
            relative = f"runs/{RUN_ID}/events.ndjson"
            destination = root / "artifacts/archive" / BUILD_ID / "runs" / RUN_ID / "events.ndjson"
            destination.parent.mkdir(parents=True)
            destination.write_bytes(b"same")
            before = destination.stat().st_mtime_ns
            self._archive(root, view, {relative: b"same"})
            self.assertEqual(destination.read_bytes(), b"same")
            self.assertEqual(destination.stat().st_mtime_ns, before)

    def test_existing_different_file_is_preserved_and_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            view = _view(files={"events.ndjson": 4})
            relative = f"runs/{RUN_ID}/events.ndjson"
            destination = root / "artifacts/archive" / BUILD_ID / "runs" / RUN_ID / "events.ndjson"
            destination.parent.mkdir(parents=True)
            destination.write_bytes(b"old!")
            with self.assertRaises(_Failed):
                self._archive(root, view, {relative: b"new!"})
            self.assertEqual(destination.read_bytes(), b"old!")
            self.assertFalse(
                (root / "artifacts/archive" / BUILD_ID / "runs" / f"{RUN_ID}.json").exists()
            )

    def test_existing_identical_manifest_is_reused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            view = _view(files={"events.ndjson": 4})
            relative = f"runs/{RUN_ID}/events.ndjson"
            self._archive(root, view, {relative: b"same"})
            manifest = root / "artifacts/archive" / BUILD_ID / "runs" / f"{RUN_ID}.json"
            before = manifest.stat().st_mtime_ns
            status, _verified = self._archive(root, view, {relative: b"same"})
            self.assertEqual(status, "already")
            self.assertEqual(manifest.stat().st_mtime_ns, before)

    def test_changed_manifest_bytes_block_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            view = _view(files={"events.ndjson": 4})
            relative = f"runs/{RUN_ID}/events.ndjson"
            self._archive(root, view, {relative: b"same"})
            manifest = root / "artifacts/archive" / BUILD_ID / "runs" / f"{RUN_ID}.json"
            original = manifest.read_text(encoding="utf-8")
            payload = json.loads(original)
            payload["files"]["events.ndjson"]["sha256"] = "0" * 64
            manifest.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(_Failed):
                self._archive(root, view, {relative: b"same"})
            self.assertEqual(manifest.read_text(encoding="utf-8"), json.dumps(payload))

    def test_manifest_with_missing_local_file_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            view = _view(files={"events.ndjson": 4})
            relative = f"runs/{RUN_ID}/events.ndjson"
            self._archive(root, view, {relative: b"same"})
            destination = root / "artifacts/archive" / BUILD_ID / "runs" / RUN_ID / "events.ndjson"
            destination.unlink()
            with self.assertRaises(_Failed):
                self._archive(root, view, {relative: b"same"})

    def test_invalid_archive_key_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaises(_Blocked):
                storage._archive_file(FakeEvidence(root), _pin(), RUN_ID, "../escape")
            with self.assertRaises(_Blocked):
                storage._archive_file(FakeEvidence(root), _pin(), "../escape", "events.ndjson")


class CleanupTests(unittest.TestCase):
    """The dry-run list only contains archived, currently verified, old runs."""

    def _archived(
        self, root: Path
    ) -> tuple[RunView, dict[str, tuple[int, str]]]:
        view = _view(files={"events.ndjson": 6, "gateway-run": 2}, log=3)
        contents = {
            f"runs/{RUN_ID}/events.ndjson": b"events",
            f"runs/{RUN_ID}/gateway-run": b"go",
            f"runs/{RUN_ID}.supervisor.log": b"log",
        }
        with mock.patch.object(storage, "_read_twice", side_effect=_fake_reader(contents)):
            _status, verified = storage._archive_run(
                FakeEvidence(root), _target(root), _pin(), view, root / "tmp"
            )
        return view, verified

    def _cleanup(
        self,
        root: Path,
        view: RunView,
        *,
        active: str | None = OTHER_BUILD_ID,
        busy: bool | None = False,
        verified: dict[str, tuple[int, str]] | None = None,
    ) -> str:
        output = io.StringIO()
        with (
            mock.patch.object(storage, "_read_data_space", return_value=SimpleNamespace(available_kb=100)),
            redirect_stdout(output),
        ):
            storage._cleanup(
                FakeEvidence(root),
                _target(root),
                _pin(),
                view,
                active,
                root / "tmp",
                verified,
                busy,
            )
        return output.getvalue()

    def test_archived_run_lists_two_run_paths_and_projection(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            root.joinpath("tmp").mkdir()
            view, verified = self._archived(root)
            text = self._cleanup(root, view, verified=verified)
            self.assertIn("cleanup_status=ready", text)
            self.assertIn(f"cleanup_candidate runs/{RUN_ID}/ kib=12 bytes=8", text)
            self.assertIn(f"cleanup_candidate runs/{RUN_ID}.supervisor.log kib=4 bytes=3", text)
            self.assertIn("before_available_kib=100", text)
            self.assertIn("projected_available_kib=116", text)
            self.assertIn("cleanup_action=none", text)
            self.assertNotIn(" rm ", text)

    def test_active_release_busy_and_missing_manifest_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            root.joinpath("tmp").mkdir()
            view, verified = self._archived(root)
            self.assertIn(
                "reason=active-release", self._cleanup(root, view, active=BUILD_ID, verified=verified)
            )
            self.assertIn(
                "reason=project-process-running",
                self._cleanup(root, view, busy=True, verified=verified),
            )
            other = _view(run_id="400c8a80-a9c5-45b1-86d3-325630e7a620", files={"events.ndjson": 5})
            self.assertIn("reason=not-archived", self._cleanup(root, other))

    def test_problems_and_changed_bytes_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            root.joinpath("tmp").mkdir()
            view, verified = self._archived(root)
            view.problems.add("unknown")
            self.assertIn("reason=unknown", self._cleanup(root, view, verified=verified))

            view.problems.clear()
            changed = _fake_reader({f"runs/{RUN_ID}/events.ndjson": b"different"})
            with mock.patch.object(storage, "_read_twice", side_effect=changed):
                text = self._cleanup(root, view)
            self.assertIn("reason=source-changed", text)

    def test_unverified_manifest_files_are_read_again(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            root.joinpath("tmp").mkdir()
            view, _verified = self._archived(root)
            reader = _fake_reader({
                f"runs/{RUN_ID}/events.ndjson": b"events",
                f"runs/{RUN_ID}/gateway-run": b"go",
                f"runs/{RUN_ID}.supervisor.log": b"log",
            })
            with mock.patch.object(storage, "_read_twice", side_effect=reader):
                text = self._cleanup(root, view)
            self.assertIn("cleanup_status=ready", text)


class StorageFlowTests(unittest.TestCase):
    """The action wires one pinned inventory to explicit archive/cleanup work."""

    def _inventory_stdout(self, *, files: bool = True) -> str:
        lines = [f"RL_RUN {RUN_ID} 12"]
        if files:
            lines.append("RL_FILE events.ndjson 6")
        lines.append("RL_DONE")
        return "\n".join(lines)

    def _storage(self, root: Path, **kwargs: object) -> tuple[int, str]:
        evidence = FakeEvidence(root)
        target = _target(root)
        output = io.StringIO()
        with (
            mock.patch.object(storage, "_audit", return_value=target),
            mock.patch.object(storage, "_pin", return_value=_pin()),
            mock.patch.object(storage, "_active_build", return_value=OTHER_BUILD_ID),
            mock.patch.object(
                storage,
                "_run_fixed",
                return_value=Run(
                    code=0,
                    stdout=self._inventory_stdout(),  # type: ignore[arg-type]
                    stderr="",
                    timed_out=False,
                    path="run.log",
                ),
            ),
            mock.patch.object(storage, "_busy", return_value=False),
            mock.patch.object(storage, "_read_data_space", return_value=SimpleNamespace(available_kb=100)),
            mock.patch.object(
                storage,
                "_read_twice",
                side_effect=_fake_reader({f"runs/{RUN_ID}/events.ndjson": b"events"}),
            ),
            redirect_stdout(output),
        ):
            code = storage.storage(evidence, {}, runs=(RUN_ID,), archive=True, **kwargs)
        return code, output.getvalue()

    def test_explicit_run_archives_and_lists_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            code, text = self._storage(root)
            self.assertEqual(code, 0)
            self.assertIn(f"archive run={RUN_ID}", text)
            self.assertIn("status=archived", text)
            self.assertIn("cleanup_status=ready", text)
            manifest = root / "artifacts/archive" / BUILD_ID / "runs" / f"{RUN_ID}.json"
            self.assertTrue(manifest.is_file())

    def test_unknown_run_is_blocked_before_archive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            evidence = FakeEvidence(root)
            target = _target(root)
            with (
                mock.patch.object(storage, "_audit", return_value=target),
                mock.patch.object(storage, "_pin", return_value=_pin()),
                mock.patch.object(storage, "_active_build", return_value=OTHER_BUILD_ID),
                mock.patch.object(
                    storage,
                    "_run_fixed",
                    return_value=Run(code=0, stdout="RL_DONE", stderr="", timed_out=False, path="run.log"),
                ),
            ):
                code = storage.storage(evidence, {}, runs=(RUN_ID,), archive=False)
            self.assertEqual(code, 3)


class InventoryPrintTests(unittest.TestCase):
    """The read-only listing states its bounds and per-run problems."""

    def test_listing_prints_bounds_and_problems(self) -> None:
        inventory = storage._parse_inventory(_inventory(
            f"RL_RUN {RUN_ID} 14",
            "RL_FILE_UNKNOWN",
        ))
        output = io.StringIO()
        with redirect_stdout(output):
            storage._print_inventory(_pin(), inventory)
        text = output.getvalue()
        self.assertIn("INVENTORY (READ-ONLY)", text)
        self.assertIn("bounds runs<=", text)
        self.assertIn(f"run={RUN_ID}", text)
        self.assertIn("problems=unknown", text)


class ParserTests(unittest.TestCase):
    """Storage flags require explicit canonical run IDs for archival."""

    def test_run_and_release_are_accepted(self) -> None:
        from rl import _args

        args = _args(["target-storage", "--release", BUILD_ID, "--run", RUN_ID, "--archive"])
        self.assertEqual(args.release, [BUILD_ID])
        self.assertEqual(args.run, [RUN_ID])
        self.assertTrue(args.archive)

    def test_archive_requires_a_run_and_release_is_singular(self) -> None:
        from rl import _args

        for argv in (
            ["target-storage", "--archive"],
            ["target-storage", "--archive", "--release", BUILD_ID],
            ["target-storage", "--release", BUILD_ID, "--release", BUILD_ID],
            ["target-storage", "--release", "../escape"],
            ["target-storage", "--run", "../escape"],
            ["target-storage", "--run", RUN_ID, RUN_ID],
            ["target-deploy", "--archive"],
        ):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as raised:
                _args(argv)
            self.assertEqual(raised.exception.code, 64)


if __name__ == "__main__":
    unittest.main()
