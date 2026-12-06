"""HOST_ONLY wiring checks for the P1 integration/build allowlists."""

import contextlib
import io
import unittest
from pathlib import Path
from unittest import mock

import rl_build
import rl_target

from resiliencelab import contracts as host_contracts

ROOT = Path(__file__).resolve().parents[2]


class P1OverheadTests(unittest.TestCase):
    """The P1-07 metric path must match the verifier's window definitions."""

    run_id = "00000000-0000-4000-8000-000000000001"

    def _row(
        self,
        index: int,
        *,
        state: str = "DEGRADED",
        finish_extra_us: int = 100,
        speed: int = 0,
    ) -> str:
        release = index * 10_000
        if state == "SKIP":
            start = release
            finish = release
            speed = -1
        else:
            start = release + 50
            finish = release + finish_extra_us
        return (
            f"T02 cycle run_id={self.run_id} service=control index={index} "
            f"release_us={release} start_us={start} finish_us={finish} "
            f"state={state} err=0 sample_seq=-1 sample_time_us=-1 "
            f"speed_mm_s={speed}"
        )

    def _rows(self, count: int = 1200) -> list[str]:
        return [self._row(index) for index in range(count)]

    def test_p1_07_case_is_allowlisted(self) -> None:
        import rl

        self.assertEqual(rl_target.P1_07_CASE, "p1-07-overhead")
        self.assertIn(rl_target.P1_07_CASE, rl.INTEGRATION_CASES)
        self.assertEqual(len(rl_target.P1_07_CONFIGS), 5)

    def test_baseline_hash_matches_frozen_experiment(self) -> None:
        experiment = host_contracts.load_experiment_yaml(
            (ROOT / "experiments/baseline.yaml").read_bytes()
        )
        self.assertEqual(experiment.name, "baseline")
        self.assertEqual(
            host_contracts.config_hash(experiment), rl_target.P1_07_BASELINE_HASH
        )

    def test_stdout_metrics_use_the_verifier_window(self) -> None:
        rows = self._rows()
        rows[500] = self._row(500, finish_extra_us=10_050)
        rows[600] = self._row(600, state="SKIP", finish_extra_us=50)
        metrics = rl_target._p1_stdout_metrics("\n".join(rows), self.run_id)
        self.assertEqual(metrics["control.expected_cycles"], 1000)
        self.assertEqual(metrics["control.completed_cycles"], 999)
        self.assertEqual(metrics["control.skipped_cycles"], 1)
        self.assertEqual(metrics["control.missing_cycles"], 0)
        self.assertEqual(metrics["control.deadline_miss_rate"], "0.002")
        self.assertEqual(metrics["control.valid_output_rate"], "0.999")
        self.assertEqual(metrics["control.latency_p50_us"], 100)
        self.assertEqual(metrics["control.latency_p99_us"], 100)
        self.assertEqual(metrics["control.latency_max_us"], 10_050)
        self.assertEqual(metrics["control.jitter_abs_p50_us"], 50)

    def test_stdout_metrics_reject_incomplete_or_foreign_rows(self) -> None:
        rows = self._rows()
        rows.pop()
        with self.assertRaises(rl_target._Failed):
            rl_target._p1_stdout_metrics("\n".join(rows), self.run_id)
        with self.assertRaises(rl_target._Failed):
            rl_target._p1_stdout_metrics(
                "\n".join(self._rows()), "11111111-1111-4111-8111-111111111111"
            )

    def test_stats_are_nearest_rank_and_median(self) -> None:
        stats = rl_target._p1_stats([1, 2, 3, 4, 5, 6, 7, 8])
        self.assertEqual(stats["n"], 8)
        self.assertEqual(stats["median"], "4.5")
        self.assertEqual(stats["p95"], "8")
        self.assertEqual(stats["min"], "1")
        self.assertEqual(stats["max"], "8")

    def test_identical_samples_are_not_distinguishable(self) -> None:
        result = rl_target._p1_bootstrap_difference(
            [100.0] * 8, [100.0] * 8, seed=1
        )
        self.assertFalse(result["distinguishable"])
        self.assertEqual(result["ci95_low"], 0.0)
        self.assertEqual(result["ci95_high"], 0.0)

    def test_guest_delta_expects_only_real_event_artifacts(self) -> None:
        runs = [
            {"config": rl_target.P1_07_CONFIG_OFF, "run_id": "off-id"},
            {"config": rl_target.P1_07_CONFIG_ON, "run_id": "on-id"},
            {"config": rl_target.P1_07_CONFIG_GATEWAY, "run_id": "gw-id"},
            {"config": rl_target.P1_07_CONFIG_API_0, "run_id": "api0-id"},
            {"config": rl_target.P1_07_CONFIG_API_3, "run_id": "api3-id"},
        ]
        self.assertEqual(
            rl_target._p1_expected_guest_entries(runs),
            {
                "on-id",
                "gw-id",
                "gw-id.supervisor.log",
                "api0-id",
                "api0-id.supervisor.log",
                "api3-id",
                "api3-id.supervisor.log",
            },
        )


class P1WiringTests(unittest.TestCase):
    """The live allowlists must name the new worker and frozen presets."""

    def test_cpuload_is_in_the_verified_build_manifest(self) -> None:
        self.assertIn("rl-cpuload", rl_build.SERVICE_ELFS)
        self.assertIn("rl-cpuload", rl_build.ELFS)
        for relative in (
            "target/common/extended.hpp",
            "target/workloads/cpuload.cpp",
        ):
            self.assertIn(relative, rl_build.NATIVE_SOURCES)
            self.assertTrue((ROOT / relative).is_file(), relative)

    def test_p1_integration_cases_are_allowlisted(self) -> None:
        import rl

        expected = {
            "t12-cpu-load-protected",
            "t12-cpu-load-unprotected",
            "t12-sensor-fault-protected",
            "t12-sensor-fault-unprotected",
        }
        self.assertEqual(set(rl_target.T12_CASES), expected)
        self.assertLessEqual(expected, set(rl.INTEGRATION_CASES))

    def test_p1_case_hashes_match_the_frozen_experiments(self) -> None:
        for experiment_path, expected_hash, preset in (
            (
                rl_target.T12_CPU_EXPERIMENT,
                rl_target.T12_CPU_HASH,
                "cpu-load",
            ),
            (
                rl_target.T12_SENSOR_EXPERIMENT,
                rl_target.T12_SENSOR_HASH,
                "sensor-fault",
            ),
        ):
            experiment = host_contracts.load_experiment_yaml(
                (ROOT / experiment_path).read_bytes()
            )
            self.assertEqual(experiment.name, preset)
            self.assertEqual(host_contracts.config_hash(experiment), expected_hash)
            unprotected = host_contracts.unprotected_comparison(experiment)
            self.assertIsNot(
                host_contracts.config_hash(unprotected), expected_hash
            )

    def test_t12_pass_uses_the_event_summary_branch(self) -> None:
        """A verified t12 summary has build_id and events, not 'baseline'.

        The first live t12 sensor-fault-unprotected attempt wrote its PASS
        summary and then fell through to the t02 branch, raising
        ``KeyError: 'baseline'``.  Every t12 case must print the events line.
        """

        class _Evidence:
            session = "20261206T120001Z-b0c0a151"

        def fake_run_t04(
            evidence, config, manifest, summary, preset,
            experiment_source, expected_hash, mode,
        ):
            summary.update(
                build_id="20261206T120001Z-b0c0a151",
                events={"count": 2649, "bytes": 1242515},
            )

        output = io.StringIO()
        with mock.patch.object(rl_target, "_run_t04", fake_run_t04), \
                contextlib.redirect_stdout(output):
            for case in rl_target.T12_CASES:
                self.assertEqual(
                    rl_target.integration(_Evidence(), {}, {}, case), 0, case
                )
        text = output.getvalue()
        self.assertEqual(text.count("verdict=PASS"), len(rl_target.T12_CASES))


if __name__ == "__main__":
    unittest.main()
