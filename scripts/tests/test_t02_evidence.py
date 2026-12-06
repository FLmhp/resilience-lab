"""Synthetic checks for the Windows T02 evidence reader; never live evidence."""

import unittest
from pathlib import Path

import rl_qemu
from rl_matrix import MATRIX_CASES
from rl_target import (
    _check_baseline_marker,
    _check_watchdog_evidence,
    _Failed,
    _parse_t02_cycles,
    _validate_t02_summary,
)

ROOT = Path(__file__).resolve().parents[2]

RUN_ID = "3e4cd02b-6624-40b3-9160-0aa4eb5b2710"
T0_US = 1_000_000


def _sample_line(service: str, index: int, *, release_offset_us: int = 0) -> str:
    period = 20_000 if service == "fusion" else 10_000
    release = T0_US + index * period + release_offset_us
    start = release + {"sensor": 50, "fusion": 200, "control": 400}[service]
    finish = start + 50
    state = "NORMAL" if service == "control" else "VALID"
    sample_index = index if service == "sensor" else index * 2 if service == "fusion" else index & ~1
    seq = sample_index
    sample_time = T0_US + sample_index * 10_000 + 100
    speed = 8000 + (42 + 17 * seq) % 2001
    error = 0
    if service == "control":
        if index == 5:
            finish = release + 10_000
        elif index == 7:
            finish = release + 10_001
        elif index == 8:
            state = "SKIP"
            start = finish = release + 10_000
            seq = sample_time = speed = -1
        elif index == 9:
            state, error, speed = "DEGRADED", 1, 0
            seq = sample_time = -1
    return (
        f"T02 cycle run_id={RUN_ID} service={service} index={index} release_us={release} "
        f"start_us={start} finish_us={finish} state={state} err={error} sample_seq={seq} "
        f"sample_time_us={sample_time} speed_mm_s={speed}"
    )


class BaselineEvidenceTests(unittest.TestCase):
    """A successful remote exit cannot replace required cycle and cleanup evidence."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.lines = tuple(
            _sample_line(service, index)
            for service, count in (("sensor", 1200), ("fusion", 600), ("control", 1200))
            for index in range(count)
        )
        cls.terminal = (
            f"T02 baseline result=PASS run_id={RUN_ID} completed=1199 skipped=1 "
            "rpc_ok=1198 normal=1198 degraded=1 misses=2 reaped=3"
        )

    def test_deadline_equality_and_explicit_skip(self) -> None:
        """Only strictly late finishes and explicit skips count as misses."""
        stdout = "\n".join((*self.lines, self.terminal))
        marker = _check_baseline_marker(stdout, RUN_ID)
        cycles = _parse_t02_cycles(stdout, RUN_ID)
        self.assertEqual(cycles["late"], 1)
        self.assertEqual(cycles["skipped"], 1)
        _validate_t02_summary(marker, cycles)

    def test_missing_duplicate_and_wrong_run_rows(self) -> None:
        """Malformed capture cannot certify that every release was accounted for."""
        wrong_run = self.lines[0].replace(RUN_ID, "400c8a80-a9c5-45b1-86d3-325630e7a620")
        for name, lines in (
            ("missing", self.lines[1:]),
            ("duplicate", (*self.lines, self.lines[0])),
            ("different run", (wrong_run, *self.lines[1:])),
        ):
            with self.subTest(name=name), self.assertRaises(_Failed):
                _parse_t02_cycles("\n".join(lines), RUN_ID)

    def test_independent_release_clock_is_rejected(self) -> None:
        """Even a complete, locally periodic source must share the run origin."""
        shifted_fusion = (_sample_line("fusion", index, release_offset_us=1) for index in range(600))
        lines = (*self.lines[:1200], *shifted_fusion, *self.lines[1800:])
        with self.assertRaises(_Failed):
            _parse_t02_cycles("\n".join(lines), RUN_ID)

    def test_degraded_output_must_be_zero(self) -> None:
        """A nonzero fallback output contradicts the simulation safety contract."""
        lines = list(self.lines)
        index = 1800 + 9
        lines[index] = lines[index].replace("speed_mm_s=0", "speed_mm_s=1")
        with self.assertRaises(_Failed):
            _parse_t02_cycles("\n".join(lines), RUN_ID)

    def test_terminal_requires_full_cleanup(self) -> None:
        """Incomplete child cleanup cannot pass despite an intact cycle capture."""
        stdout = "\n".join((*self.lines, self.terminal.replace("reaped=3", "reaped=2")))
        marker = _check_baseline_marker(stdout, RUN_ID)
        cycles = _parse_t02_cycles(stdout, RUN_ID)
        with self.assertRaises(_Failed):
            _validate_t02_summary(marker, cycles)


def _watchdog_children(*, exit_status: str = "signal:9") -> str:
    return "\n".join(
        f"T02 supervisor service={service} pid={101 + index} ready_error=0 "
        f"report=ready summary=0 completed=0 skipped=0 valid=0 degraded=0 "
        f"rpc_ok=0 misses=0 requested_priority=10 policy=1 priority=10 "
        f"sched_error=0 exit={exit_status}"
        for index, service in enumerate(("sensor", "fusion", "control"))
    )


def _watchdog_stdout(*, elapsed_ns: int = 60_015_000_000) -> str:
    return (
        f"RL_WATCHDOG_TIMEOUT elapsed_ns={elapsed_ns} reason=watchdog "
        "detail=before-t0\n"
        f"T02 baseline result=FAIL run_id={RUN_ID} reason=watchdog"
    )


class WatchdogEvidenceTests(unittest.TestCase):
    """The diagnostic must prove the default deadline fired and cleanup ran."""

    def test_valid_watchdog_capture(self) -> None:
        """A 60 s watchdog with three distinct SIGKILL-reaped children passes."""
        evidence = _check_watchdog_evidence(
            _watchdog_stdout(), _watchdog_children(), RUN_ID
        )
        self.assertEqual(evidence["elapsed_ns"], 60_015_000_000)
        self.assertEqual(
            evidence["pids"], {"sensor": 101, "fusion": 102, "control": 103}
        )

    def test_missing_or_malformed_marker_is_rejected(self) -> None:
        """An unrun or malformed diagnostic cannot be reported as observed."""
        for name, stdout in (
            (
                "missing",
                f"T02 baseline result=FAIL run_id={RUN_ID} reason=watchdog",
            ),
            (
                "non-numeric elapsed",
                _watchdog_stdout().replace("elapsed_ns=60015000000", "elapsed_ns=soon"),
            ),
            (
                "missing detail",
                _watchdog_stdout().replace(" detail=before-t0", ""),
            ),
            (
                "duplicated",
                _watchdog_stdout() + "\n" + _watchdog_stdout().splitlines()[0],
            ),
        ):
            with self.subTest(name=name), self.assertRaises(_Failed):
                _check_watchdog_evidence(stdout, _watchdog_children(), RUN_ID)

    def test_early_or_wrong_trigger_is_rejected(self) -> None:
        """A deadline below 60 s or another failure phase is not the diagnostic."""
        for name, stdout in (
            ("early", _watchdog_stdout(elapsed_ns=59_999_999_999)),
            (
                "before-ready",
                _watchdog_stdout().replace("detail=before-t0", "detail=before-ready"),
            ),
            (
                "summary timeout terminal",
                _watchdog_stdout().replace(
                    f"FAIL run_id={RUN_ID} reason=watchdog",
                    f"FAIL run_id={RUN_ID} reason=summary-timeout",
                ),
            ),
            (
                "wrong run",
                _watchdog_stdout().replace(
                    f"FAIL run_id={RUN_ID}",
                    "FAIL run_id=400c8a80-a9c5-45b1-86d3-325630e7a620",
                ),
            ),
        ):
            with self.subTest(name=name), self.assertRaises(_Failed):
                _check_watchdog_evidence(stdout, _watchdog_children(), RUN_ID)

    def test_unclean_or_incomplete_child_cleanup_is_rejected(self) -> None:
        """Missing, duplicate, unreaped, or alarm-killed children never pass."""
        lines = _watchdog_children().splitlines()
        cases = {
            "missing child": "\n".join(lines[:2]),
            "duplicate service": "\n".join((*lines[:2], lines[0])),
            "alarm exit": _watchdog_children(exit_status="signal:14"),
            "unknown status": _watchdog_children(exit_status="unknown"),
            "not ready": _watchdog_children().replace("ready_error=0", "ready_error=-13"),
            "shared pid": _watchdog_children().replace("pid=102", "pid=101"),
        }
        for name, stderr in cases.items():
            with self.subTest(name=name), self.assertRaises(_Failed):
                _check_watchdog_evidence(_watchdog_stdout(), stderr, RUN_ID)


class QemuEventCaseTests(unittest.TestCase):
    """QEMU core rows must reuse the same frozen presets as the matrix."""

    def test_core_rows_match_the_frozen_matrix(self) -> None:
        """A swapped preset, mode, hash or experiment changes the verdict."""
        self.assertEqual(
            set(rl_qemu.QEMU_EVENT_CASES),
            {"B01", "B02", "C01", "C02", "D01", "D02"},
        )
        for case_id, spec in rl_qemu.QEMU_EVENT_CASES.items():
            with self.subTest(case=case_id):
                matrix = MATRIX_CASES[case_id]
                self.assertEqual(spec.experiment.as_posix(), matrix.experiment)
                self.assertEqual(spec.config_hash, matrix.protected_hash)
                self.assertEqual(spec.preset, matrix.preset)
                self.assertEqual(spec.mode, matrix.mode)
                self.assertTrue((ROOT / spec.experiment).is_file())

    def test_each_case_has_its_own_receipt(self) -> None:
        """Reusing qemu-c02.json would overwrite the protected-crash receipt."""
        receipts = {
            spec.receipt.as_posix() for spec in rl_qemu.QEMU_EVENT_CASES.values()
        }
        self.assertEqual(len(receipts), len(rl_qemu.QEMU_EVENT_CASES))
        self.assertEqual(
            rl_qemu.QEMU_EVENT_CASES["C02"].receipt.as_posix(),
            "artifacts/qemu/qemu-c02.json",
        )
        for case_id, spec in rl_qemu.QEMU_EVENT_CASES.items():
            if case_id != "C02":
                self.assertEqual(
                    spec.receipt.as_posix(),
                    f"artifacts/qemu/qemu-{case_id.lower()}.json",
                )
