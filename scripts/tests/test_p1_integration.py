"""HOST_ONLY wiring checks for the P1 integration/build allowlists."""

import unittest
from pathlib import Path

import rl_build
import rl_target

from resiliencelab import contracts as host_contracts

ROOT = Path(__file__).resolve().parents[2]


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


if __name__ == "__main__":
    unittest.main()
