"""Which built-in mistakes pass a chosen list of cases."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from unittest import TestCase
from unittest.mock import patch

from arb_recovery_lab.examples.plan_coverage import MISTAKES, REFERENCES, assess, main, render, verified
from arb_recovery_lab.policies import POLICIES
from arb_recovery_lab.report import run
from arb_recovery_lab.scenarios import SUITES

STARTERS = ["posted-retained-handoff-lost", "absent-retained-handoff-lost"]
FIVE = [*STARTERS, "stale", "competing-worker", "delayed-cancel"]
MISSED = ["unguarded", "ignore-user", "trust-stale", "rush-pending"]


def missed(found):
    return [name for name in MISTAKES if not found[name]["caught"]]


class PlanCoverage(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = {name: verified(name, run("all", [name])) for name in POLICIES}

    def call(self, *required):
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            code = main(list(required))
        return code, out.getvalue(), err.getvalue()

    def test_known_lists(self):
        self.assertEqual(len(MISTAKES), 10)
        core = [case.id for case in SUITES["core"]]
        lists = ((STARTERS, MISSED), (core, MISSED), (FIVE, []), (FIVE[:-1], ["ignore-user", "rush-pending"]))
        for required, expected in lists:
            self.assertEqual(missed(assess(required, self.results)), expected, required)

    def test_each_missed_mistake_names_a_case_that_would_catch_it(self):
        found = assess(STARTERS, self.results)
        for name in MISSED:
            case = found[name]["failed"][0]
            self.assertNotIn(case, STARTERS)
            self.assertNotIn(name, missed(assess([*STARTERS, case], self.results)))
            self.assertRegex(render(STARTERS, self.results), rf"MISSED {name} +fails {case},")

    def test_references_pass_and_escalations_are_counted_apart(self):
        code, out, _ = self.call(*STARTERS)
        self.assertEqual(code, 0)
        for name in REFERENCES:
            self.assertIn(f"Reference {name}: 30/30 pass, 20 completed and 10 rightly escalated\n", out)
        self.assertIn("Faulty policies caught: 6/10\n", out)
        self.assertIn("Faulty policies caught: 10/10\n", render(FIVE, self.results))

    def test_a_failing_reference_is_shown(self):
        module = "arb_recovery_lab.examples.plan_coverage."
        with (
            patch(module + "REFERENCES", ("payment-first", "unguarded")),
            patch(module + "run"),
            patch(module + "verified", side_effect=lambda name, _: self.results[name]),
        ):
            code, out, _ = self.call(*STARTERS)
        self.assertEqual(code, 1)
        self.assertIn("Reference unguarded: 28/30 pass", out)
        self.assertIn("  FAILED competing-worker\n", out)

    def test_unusable_lists(self):
        for required in ([STARTERS[0]] * 2, ["no-such-case"], [*STARTERS, ""]):
            code, out, err = self.call(*required)
            self.assertEqual((code, out), (2, ""), required)
            self.assertIn("Coverage unavailable", err)
        with self.assertRaises(ValueError):
            assess([], self.results)
        with self.assertRaises(SystemExit) as stopped:
            self.call()
        self.assertEqual(stopped.exception.code, 2)

    def test_unusable_reports(self):
        for name in ("payment-first", "ignore-user"):
            whole = run("all", [name])
            graded = deepcopy(whole)
            graded["rows"][-1]["grade"]["passed"] ^= True
            for changed in (
                None,
                dict(whole, rows=whole["rows"][:-1]),
                dict(whole, rows=[*whole["rows"][:-1], whole["rows"][0]]),
                graded,
                run("core", [name]),
                run("all", [name], trials=2),
                run("all", ["skip-notify"]),
            ):
                with self.assertRaises(ValueError):
                    verified(name, changed)
