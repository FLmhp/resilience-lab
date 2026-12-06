"""Synthetic checks for the T03 proof reader, separate from the QNX verifier."""

import unittest

from rl_target import _check_contract_output, _Failed

ACCEPTED = (
    "T03 contract case id=valid-ping kind=frame expected=ACCEPT observed=ACCEPT result=PASS"
)
REJECTED = (
    "T03 contract case id=invalid-target kind=experiment expected=REJECT observed=REJECT result=PASS"
)
TERMINAL = "T03 contract result=PASS cases=2"


class ContractEvidenceTests(unittest.TestCase):
    """A verifier exit of zero cannot certify missing or contradictory case proof."""

    def setUp(self) -> None:
        self.expected = {"valid-ping": ("frame", True), "invalid-target": ("experiment", False)}

    def test_records_both_positive_and_negative_cases(self) -> None:
        """Only observed fixture outcomes contribute acceptance counts."""
        result = _check_contract_output("\n".join((ACCEPTED, REJECTED, TERMINAL)), self.expected)
        self.assertEqual(result, {"cases": 2, "accepted": 1, "rejected": 1})

    def test_refuses_incomplete_duplicate_and_contradictory_proof(self) -> None:
        """A passing terminal line cannot cover a missing, repeated, or failed case."""
        for label, lines in (
            ("skipped case", (ACCEPTED, TERMINAL)),
            ("repeated case", (ACCEPTED, REJECTED, REJECTED, TERMINAL)),
            ("negative case accepted", (ACCEPTED, REJECTED.replace("observed=REJECT", "observed=ACCEPT"), TERMINAL)),
            ("wrong total", (ACCEPTED, REJECTED, TERMINAL.replace("cases=2", "cases=1"))),
            ("trailing output", (ACCEPTED, REJECTED, TERMINAL, "unfinished")),
        ):
            with self.subTest(label=label), self.assertRaises(_Failed):
                _check_contract_output("\n".join(lines), self.expected)
