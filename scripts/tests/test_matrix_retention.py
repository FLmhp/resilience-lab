"""Synthetic retention and disk-admission checks for the T10 matrix runner."""

import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import rl_matrix as matrix
import rl_target as target

DESTRUCTIVE = re.compile(r"(?<![\w./-])(rm|rmdir|unlink|mv|cp|truncate|dd|shred)(?![\w-])")


def _run(
    code: int | None = 0,
    stdout: str = "",
    *,
    timed_out: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        code=code,
        stdout=stdout,
        stderr="",
        timed_out=timed_out,
        path="artifacts/env/session/0001-matrix-retention.log",
    )


def _spec() -> SimpleNamespace:
    return SimpleNamespace(release="/data/rl/release", target=object())


def _space(*, ok: bool = True, available_kb: int | None = matrix.MIN_FREE_KB) -> target.LiveSpace:
    return target.LiveSpace(
        ok=ok,
        total_kb=64_000,
        used_kb=64_000 - (available_kb or 0),
        available_kb=available_kb,
        percent=0,
        reason=None if ok else "df -k /data rejected the snapshot",
    )


class RetentionPathTests(unittest.TestCase):
    """The pre-experiment path inspects runtime state without mutating the guest."""

    def test_representative_path_never_invokes_a_destructive_command(self) -> None:
        """A normal retention pass is read-only and still reports retained runs."""
        with mock.patch.object(
            matrix.target,
            "_run_remote",
            return_value=_run(stdout="RL_RETENTION_OK\nrun-a\nrun-b\n"),
        ) as remote:
            detail = matrix._verify_retained(object(), _spec())

        command = remote.call_args.args[2]
        self.assertIsNone(DESTRUCTIVE.search(command), command)
        self.assertNotIn("rm -rf", command)
        self.assertIn("pidin", command)
        self.assertIn("ls runs", command)
        self.assertEqual(detail["retained_runs"], 2)
        self.assertFalse(detail["deletes_guest_runs"])
        self.assertEqual(detail["mode"], "read_only")

    def test_busy_project_process_fails_closed(self) -> None:
        """A live rl-* process blocks the matrix before any experiment starts."""
        with mock.patch.object(
            matrix.target,
            "_run_remote",
            return_value=_run(
                code=matrix.RETENTION_BUSY, stdout="RL_RETENTION_BUSY\n"
            ),
        ):
            with self.assertRaisesRegex(matrix.MatrixBlocked, "still running"):
                matrix._verify_retained(object(), _spec())

    def test_missing_runs_directory_fails_closed(self) -> None:
        """A missing inventory cannot be mistaken for a successful retention pass."""
        with mock.patch.object(
            matrix.target,
            "_run_remote",
            return_value=_run(
                code=matrix.RETENTION_MISSING, stdout="RL_RUNS_MISSING\n"
            ),
        ):
            with self.assertRaisesRegex(matrix.MatrixBlocked, "runs directory"):
                matrix._verify_retained(object(), _spec())

    def test_unknown_retention_exit_fails_closed(self) -> None:
        """Any other shell failure stops the matrix instead of continuing."""
        with mock.patch.object(
            matrix.target, "_run_remote", return_value=_run(code=1, stdout="")
        ):
            with self.assertRaisesRegex(matrix.MatrixBlocked, "exited 1"):
                matrix._verify_retained(object(), _spec())


class SpaceAdmissionTests(unittest.TestCase):
    """Retained guest runs make the free-space floor the only admission gate."""

    def _admit(self, space: target.LiveSpace) -> dict[str, object]:
        with mock.patch.object(
            matrix.target, "_read_data_space", return_value=space
        ):
            return matrix._space(object(), _spec())

    def test_exact_floor_is_admitted(self) -> None:
        """The documented minimum itself is sufficient; the check is not off by one."""
        detail = self._admit(_space(available_kb=matrix.MIN_FREE_KB))
        self.assertTrue(detail["ok"])
        self.assertEqual(detail["available_kb"], matrix.MIN_FREE_KB)

    def test_below_floor_is_refused(self) -> None:
        """One KiB below the floor blocks the experiment with the real value."""
        with self.assertRaisesRegex(
            matrix.MatrixBlocked, f"{matrix.MIN_FREE_KB - 1} KiB free"
        ):
            self._admit(_space(available_kb=matrix.MIN_FREE_KB - 1))

    def test_invalid_space_snapshot_is_refused_even_with_free_space(self) -> None:
        """An unusable df snapshot fails closed rather than trusting a number."""
        with self.assertRaisesRegex(matrix.MatrixBlocked, "space check failed"):
            self._admit(_space(ok=False, available_kb=matrix.MIN_FREE_KB))
        with self.assertRaisesRegex(matrix.MatrixBlocked, "unknown KiB free"):
            self._admit(_space(available_kb=None))

    def test_low_space_blocks_before_the_gateway_starts(self) -> None:
        """Capacity refusal happens before any live experiment is opened."""
        with (
            mock.patch.object(matrix, "_load_experiment", return_value=object()),
            mock.patch.object(matrix, "_payload_model", return_value=object()),
            mock.patch.object(
                matrix.host_contracts, "config_hash", return_value="0" * 64
            ),
            mock.patch.object(
                matrix.target,
                "_run_remote",
                return_value=_run(stdout="RL_RETENTION_OK\nrun-a\n"),
            ) as remote,
            mock.patch.object(
                matrix,
                "_space",
                side_effect=matrix.MatrixBlocked("guest /data is below the floor"),
            ) as space_check,
            mock.patch.object(matrix.target, "open_live_gateway") as gateway,
        ):
            with self.assertRaisesRegex(matrix.MatrixBlocked, "below the floor"):
                matrix._run_one(
                    object(),
                    _spec(),
                    Path("bundle"),
                    matrix.MATRIX_CASES["B01"],
                    1,
                )

        command = remote.call_args.args[2]
        self.assertIsNone(DESTRUCTIVE.search(command), command)
        space_check.assert_called_once()
        gateway.assert_not_called()


class RetentionMetadataTests(unittest.TestCase):
    """Environment and report prose state that originals are retained."""

    def test_environment_and_table_describe_retention_not_deletion(self) -> None:
        spec = SimpleNamespace(
            build_id="20260101T000000Z-0123abcd",
            source_revision="0" * 40,
            files={},
            release="/data/rl/release",
            target=SimpleNamespace(vmx=Path("missing.vmx")),
        )
        environment = matrix._environment(
            object(),
            spec,
            {"manifest_sha256": "a" * 64},
            rounds=1,
            cases=("B01",),
            pilot=True,
            parameters_sha="b" * 64,
        )
        retention = environment["retention"]
        self.assertEqual(retention["mode"], "read_only")
        self.assertFalse(retention["deletes_guest_runs"])
        self.assertEqual(retention["original_runs"], "retained unchanged")
        self.assertEqual(environment["min_free_kb"], matrix.MIN_FREE_KB)
        self.assertIn("space_refusal", environment)

        table = "\n".join(matrix._environment_table(environment))
        self.assertIn("no guest run deleted", table)
        self.assertIn("BLOCKED before any experiment", table)
        self.assertNotIn("rm -rf", table)
