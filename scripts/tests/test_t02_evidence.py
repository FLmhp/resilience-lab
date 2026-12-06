"""Synthetic checks for the Windows T02 evidence reader; never live evidence."""

import unittest

from rl_target import _check_baseline_marker, _Failed, _parse_t02_cycles, _validate_t02_summary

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
