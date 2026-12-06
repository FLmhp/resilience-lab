"""HOST_ONLY checks for the optional QNX HAM backend wiring.

These tests inspect source text and build allowlists only.  They never
compile, run or contact QNX, and they must not be cited as live evidence.
The runtime guard is unit-tested separately in ``host/tests/test_ham.py``;
this file proves the QNX artifact stays outside the default build/release and
that its only target is the fixed sibling probe.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAIN = ROOT / "target/ham/main.cpp"
PROBE = ROOT / "target/ham/probe.cpp"
HAM_MK = ROOT / "target/ham.mk"
DEFAULT_MAKEFILES = (ROOT / "target/Makefile", ROOT / "target/sdv.mk")
BUILD = ROOT / "scripts/rl_build.py"

API_SYMBOLS = (
    "ham_connect(",
    "ham_disconnect(",
    "ham_attach(",
    "ham_condition(",
    "ham_action_restart(",
    "ham_action_notify_signal(",
    "ham_detach(",
    "CONDDEATH",
    "CONDRESTART",
)

GUARD_TOKENS = (
    "RL_HAM_BACKEND",
    "explicit-opt-in-required",
    "run-owner",
    "events.ndjson",
    "O_CREAT | O_EXCL",
    "another-owner",
    "supervisor-run-evidence",
)


def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class HamSourceTests(unittest.TestCase):
    """The optional backend must use the real API and keep the Supervisor default."""

    def test_uses_the_real_ham_api(self) -> None:
        text = _source(MAIN)
        for symbol in API_SYMBOLS:
            self.assertIn(symbol, text)

    def test_guard_is_explicit_and_exclusive(self) -> None:
        text = _source(MAIN)
        for token in GUARD_TOKENS:
            self.assertIn(token, text)

    def test_no_arbitrary_pid_path_or_command_is_accepted(self) -> None:
        text = _source(MAIN)
        self.assertNotIn("--pid", text)
        self.assertNotIn("--command", text)
        self.assertNotIn("--path", text)
        # The only entity the tool attaches is the fixed sibling probe.
        self.assertIn('"/rl-hamprobe"', text)
        self.assertEqual(
            len(re.findall(r"ham_attach\(", text)),
            1,
            "exactly one fixed ham_attach call is allowed",
        )

    def test_probe_accepts_no_arguments(self) -> None:
        text = _source(PROBE)
        self.assertNotIn("argc", text)
        self.assertNotIn("argv", text)
        self.assertIn("usleep(", text)

    def test_optional_backend_is_not_in_the_default_build(self) -> None:
        for path in DEFAULT_MAKEFILES:
            text = _source(path)
            self.assertNotIn("ham.mk", text)
            self.assertNotIn("rl-ham", text)
        self.assertNotIn("rl-ham", _source(BUILD))

    def test_qnx_and_host_guard_use_the_same_marker_protocol(self) -> None:
        host = _source(ROOT / "host/resiliencelab/ham.py")
        qnx = _source(MAIN)
        for token in ("run-owner", "events.ndjson"):
            self.assertIn(token, host)
            self.assertIn(token, qnx)

    def test_optional_makefile_builds_both_files_explicitly(self) -> None:
        text = _source(HAM_MK)
        self.assertIn("rl-ham", text)
        self.assertIn("rl-hamprobe", text)
        self.assertIn("-lham", text)
        self.assertIn("target/ham/main.cpp", text)
        self.assertIn("target/ham/probe.cpp", text)


if __name__ == "__main__":
    unittest.main()
