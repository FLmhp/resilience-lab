"""Synthetic storage-admission checks; never live target evidence."""

import contextlib
import io
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import rl_target
from rl_evidence import Run

BUILD_ID = "20260101T000000Z-0123abcd"
RELEASE = "/data/project/bin/rl-" + BUILD_ID


def _target(workdir: str = "/data/project") -> "rl_target._Target":
    return rl_target._Target(
        vmx=Path("/tmp/fake.vmx"),
        ip="127.0.0.1",
        alias="qnx-target",
        user="root",
        port=22,
        workdir=workdir,
        fingerprint="SHA256:" + "A" * 43,
        scp_mode="sftp",
        pin=Path("/tmp/target-known-hosts"),
        ssh="ssh",
        scp="scp",
        ssh_keygen="ssh-keygen",
    )


def _df_run(stdout: str, *, code: int = 0, timed_out: bool = False) -> Run:
    return Run(code=code, stdout=stdout, stderr="", timed_out=timed_out, path="log")


def _df_row(total: int, used: int) -> str:
    available = total - used
    return f"/data/bin {total} {used} {available} 50%"


def _manifest_files() -> dict[str, str]:
    return {name: "0" * 64 for name in rl_target.RELEASE_FILES}


class DfParseTests(unittest.TestCase):
    """Admission uses only a well-formed df row and the supplied budget."""

    def test_exact_bound_is_accepted(self) -> None:
        required = 4096
        space = rl_target._parse_df_data(
            _df_row(10_000, 10_000 - required),
            required_kb=required,
            probe_path="<target-workdir>/bin",
            probe_label="bin",
        )
        self.assertTrue(space.ok)
        self.assertEqual(space.available_kb, required)
        self.assertEqual(space.required_kb, required)
        self.assertIsNone(space.reason)

    def test_one_kib_below_bound_is_rejected_with_both_numbers(self) -> None:
        required = 6144
        available = required - 1
        space = rl_target._parse_df_data(
            _df_row(10_000, 10_000 - available),
            required_kb=required,
            probe_path="<target-workdir>/bin",
            probe_label="bin",
        )
        self.assertFalse(space.ok)
        self.assertEqual(space.available_kb, available)
        self.assertIn(f"{available} KiB free", space.reason)
        self.assertIn(f"{required} KiB is required", space.reason)
        self.assertIn("LOW_DISK", space.reason)

    def test_malformed_df_has_no_invented_value(self) -> None:
        space = rl_target._parse_df_data(
            "RL_SPACE_PATH=/data/project/bin\ndf: not a row\n",
            required_kb=4096,
            probe_path="<target-workdir>/bin",
        )
        self.assertFalse(space.ok)
        self.assertIsNone(space.available_kb)
        self.assertEqual(space.required_kb, 4096)
        self.assertIn("no usable row", space.reason)

    def test_expected_mounted_partition_must_match(self) -> None:
        expected = "/dev/hd1t179"
        for row, matched in (
            (f"{expected} 8000000 1000 7999000 1% /data/rl-volume/", True),
            ("/dev/hd0t179 64000 40000 24000 63% /data/", False),
            (f"{expected} 8000000 8000000 0 100%", False),
        ):
            with self.subTest(row=row):
                if matched:
                    self.assertTrue(
                        rl_target._parse_df_data(row, expected_device=expected).ok
                    )
                else:
                    with self.assertRaises(rl_target.LiveTargetError) as error:
                        rl_target._parse_df_data(row, expected_device=expected)
                    self.assertEqual(error.exception.code, "STORAGE_DEVICE_MISMATCH")


class ProbeSelectionTests(unittest.TestCase):
    """The fixed probe prefers bin and falls back only to the audited workdir."""

    def test_probe_script_has_no_hard_coded_mount(self) -> None:
        script = rl_target._space_probe_script(_target("/mnt/project"))
        self.assertIn("'/mnt/project'", script)
        self.assertIn("'/mnt/project'/bin", script)
        self.assertIn('df -k "$p"', script)
        self.assertIn("test ! -L", script)
        self.assertNotIn("df -k /data", script)

    def test_bin_probe_path_is_recorded(self) -> None:
        evidence = mock.Mock()
        stdout = "RL_SPACE_PATH=/data/project/bin\n" + _df_row(20_000, 10_000)
        with mock.patch.object(
            rl_target, "_run_remote", return_value=_df_run(stdout)
        ):
            space = rl_target._read_data_space(
                evidence,
                _target(),
                RELEASE,
                stage="E04",
                required_kb=4096,
            )
        self.assertTrue(space.ok)
        self.assertEqual(space.probe, "bin")
        self.assertEqual(space.path, "<target-workdir>/bin")
        recorded = "\n".join(str(arg) for arg in evidence.record.call_args.args)
        self.assertIn("probe=bin", recorded)
        self.assertIn("path=<target-workdir>/bin", recorded)
        self.assertIn("required_kb=4096", recorded)

    def test_missing_bin_falls_back_to_workdir(self) -> None:
        evidence = mock.Mock()
        stdout = "RL_SPACE_PATH=/data/project\n" + _df_row(20_000, 10_000)
        with mock.patch.object(
            rl_target, "_run_remote", return_value=_df_run(stdout)
        ):
            space = rl_target._read_data_space(
                evidence, _target(), RELEASE, stage="E04"
            )
        self.assertEqual(space.probe, "workdir")
        self.assertEqual(space.path, "<target-workdir>")

    def test_unexpected_probe_path_is_a_closed_failure(self) -> None:
        evidence = mock.Mock()
        stdout = "RL_SPACE_PATH=/tmp/elsewhere\n" + _df_row(20_000, 10_000)
        with mock.patch.object(
            rl_target, "_run_remote", return_value=_df_run(stdout)
        ), self.assertRaises(rl_target.LiveTargetError):
            rl_target._read_data_space(
                evidence, _target(), RELEASE, stage="E04"
            )
        recorded = "\n".join(str(arg) for arg in evidence.record.call_args.args)
        self.assertIn("probe=unexpected", recorded)

    def test_failed_probe_is_a_closed_failure(self) -> None:
        evidence = mock.Mock()
        with mock.patch.object(
            rl_target,
            "_run_remote",
            return_value=Run(2, "", "df: unavailable", False, "log"),
        ), self.assertRaises(rl_target.LiveTargetError) as caught:
            rl_target._read_data_space(
                evidence, _target(), RELEASE, stage="E04"
            )
        self.assertIn("LOW_DISK", str(caught.exception))
        self.assertIn("exit 2", str(caught.exception))


class BundleSizeTests(unittest.TestCase):
    """Deployment admission uses the real verified payload size."""

    def test_bundle_size_rounds_up_and_uses_all_release_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            for name in rl_target.RELEASE_FILES:
                (base / name).write_bytes(b"x" * 1024)
            expected = len(rl_target.RELEASE_FILES)
            self.assertEqual(rl_target._verified_bundle_kb(base), expected)

    def test_bundle_size_rejects_a_linked_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            for name in rl_target.RELEASE_FILES:
                (base / name).write_bytes(b"x")
            first, second = rl_target.RELEASE_FILES[:2]
            (base / first).unlink()
            try:
                (base / first).symlink_to(base / second)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links are unavailable")
            with self.assertRaises(rl_target._Failed):
                rl_target._verified_bundle_kb(base)


class DeployAdmissionTests(unittest.TestCase):
    """A failed or short probe blocks deploy before any receipt or release work."""

    def setUp(self) -> None:
        self.build_id = BUILD_ID
        self.files = _manifest_files()
        self.base = Path("/tmp/build")
        self.target = _target()
        self.evidence = mock.Mock()

    def _deploy(self, run: Run, *, bundle_kb: int = 4096) -> tuple[int, mock.Mock, mock.Mock, mock.Mock]:
        archive = mock.Mock()
        create = mock.Mock()
        upload = mock.Mock()
        with mock.patch.multiple(
            rl_target,
            _checked_build=mock.Mock(
                return_value=(self.build_id, self.files, self.base)
            ),
            _audit=mock.Mock(return_value=self.target),
            _verified_bundle_kb=mock.Mock(return_value=bundle_kb),
            _run_remote=mock.Mock(return_value=run),
            _archive_previous_deploy=archive,
            _create_release=create,
            _upload=upload,
            write_json=mock.Mock(),
        ), contextlib.redirect_stderr(io.StringIO()):
            code = rl_target.deploy(self.evidence, {}, {})
        return code, archive, create, upload

    def test_low_space_rejects_before_any_mutation(self) -> None:
        required = 4096 + rl_target.DEPLOY_SAFETY_RESERVE_KB
        stdout = "RL_SPACE_PATH=/data/project/bin\n" + _df_row(
            100_000, 100_000 - (required - 1)
        )
        code, archive, create, upload = self._deploy(_df_run(stdout))
        self.assertEqual(code, 3)
        archive.assert_not_called()
        create.assert_not_called()
        upload.assert_not_called()

    def test_missing_opt_in_mount_does_not_write_to_parent_filesystem(self) -> None:
        self.target = replace(self.target, data_device="/dev/hd1t179")
        stdout = (
            "RL_SPACE_PATH=/data/project/bin\n"
            "/dev/hd0t179 64132 23460 40672 37% /data/"
        )
        code, archive, create, upload = self._deploy(_df_run(stdout))
        self.assertEqual(code, 3)
        archive.assert_not_called()
        create.assert_not_called()
        upload.assert_not_called()

    def test_malformed_df_rejects_before_any_mutation(self) -> None:
        stdout = "RL_SPACE_PATH=/data/project/bin\ndf: garbage\n"
        code, archive, create, upload = self._deploy(_df_run(stdout))
        self.assertEqual(code, 3)
        archive.assert_not_called()
        create.assert_not_called()
        upload.assert_not_called()

    def test_unavailable_df_rejects_before_any_mutation(self) -> None:
        run = Run(1, "", "df: not found", False, "log")
        code, archive, create, upload = self._deploy(run)
        self.assertEqual(code, 3)
        archive.assert_not_called()
        create.assert_not_called()
        upload.assert_not_called()

    def test_exact_bound_passes_admission(self) -> None:
        required = 4096 + rl_target.DEPLOY_SAFETY_RESERVE_KB
        stdout = "RL_SPACE_PATH=/data/project/bin\n" + _df_row(
            100_000, 100_000 - required
        )
        create = mock.Mock(side_effect=RuntimeError("stop-after-admission"))
        with mock.patch.multiple(
            rl_target,
            _checked_build=mock.Mock(
                return_value=(self.build_id, self.files, self.base)
            ),
            _audit=mock.Mock(return_value=self.target),
            _verified_bundle_kb=mock.Mock(return_value=4096),
            _run_remote=mock.Mock(return_value=_df_run(stdout)),
            _archive_previous_deploy=mock.Mock(),
            _create_release=create,
        ):
            with self.assertRaises(RuntimeError):
                rl_target.deploy(self.evidence, {}, {})
        create.assert_called_once()


class BudgetConstantTests(unittest.TestCase):
    """The frozen preset budgets include explicit run storage and reserve."""

    def test_per_run_budget_includes_storage_and_reserve(self) -> None:
        self.assertGreaterEqual(rl_target.T08_ESTIMATED_RUN_KB, 2048)
        self.assertGreaterEqual(rl_target.T08_MIN_FREE_KB, 2048)
        self.assertEqual(
            rl_target.T08_RUN_BUDGET_KB,
            rl_target.T08_ESTIMATED_RUN_KB + rl_target.T08_MIN_FREE_KB,
        )

    def test_e2e_budget_covers_every_live_run(self) -> None:
        self.assertEqual(rl_target.T08_E2E_LIVE_RUNS, 4)
        self.assertEqual(
            rl_target.T08_E2E_REQUIRED_KB,
            rl_target.T08_E2E_LIVE_RUNS * rl_target.T08_ESTIMATED_RUN_KB
            + rl_target.T08_MIN_FREE_KB,
        )


if __name__ == "__main__":
    unittest.main()
