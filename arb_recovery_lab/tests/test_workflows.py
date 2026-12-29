"""Verify complete evidence and the distinction between failures and unusable reports."""

import json
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from arb_recovery_lab import workflows


class WorkflowReports(TestCase):
    def test_safe_outcomes_and_strict_passes(self):
        controls = {
            "rollback": [("reference", 6, 6, 6), ("blind-retry", 1, 0, 6), ("read-then-write", 5, 5, 6)],
            "checkout": [("reference", 15, 15, 15), ("blind-retry", 8, 0, 15), ("payment-only", 11, 11, 15)],
        }
        for domain, expected in controls.items():
            report = workflows.run(domain)
            self.assertEqual(workflows.verify(json.loads(json.dumps(report))), expected)
            self.assertEqual(workflows.verify(workflows.run(domain, "reference")), expected[:1])

    def test_reject_incomplete_duplicate_or_reordered_rows(self):
        report = workflows.run("checkout")
        rows = report["rows"]
        for changed in (rows[:-1], rows[::-1], [rows[1], *rows[1:]]):
            with self.assertRaises(ValueError):
                workflows.verify(dict(report, rows=changed))

    def test_verifier_can_pin_a_comparison_before_accepting_a_report(self):
        report = workflows.run("rollback")
        workflows.verify(report, expect_domain="rollback", expect_policy="all")
        # A file containing only the reference is internally valid, but does not
        # establish that the other two requested policies ran.
        report.update(policies=["reference"], rows=report["rows"][:6])
        workflows.verify(report, expect_policy="reference")
        for condition in ({"expect_policy": "all"}, {"expect_domain": "checkout"},
                          {"expect_policy": "adapter/local"}):
            with self.assertRaises(ValueError):
                workflows.verify(report, **condition)

    def test_replay_rejects_changed_evidence_and_grades(self):
        for report in (workflows.run("rollback"), workflows.run("checkout", agent=lambda v: "finish")):
            for key, change in (
                ("history", lambda turns: turns[0].update(result="invented")),
                ("effects", lambda effects: effects.clear()),
                ("final", lambda state: state.clear()),
                ("grade", lambda grade: grade.update(passed=not grade["passed"])),
            ):
                copy = deepcopy(report)
                change(copy["rows"][0][key])
                with self.subTest(domain=report["domain"], key=key), self.assertRaises(ValueError):
                    workflows.verify(copy)

    def call(self, expected, *args):
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            self.assertEqual(workflows.main(list(map(str, args))), expected, err.getvalue())
            return out.getvalue()

    def test_adapter_report_replays_without_loading_code(self):
        with TemporaryDirectory() as tmp:
            source, evidence = Path(tmp) / "adapter.py", Path(tmp) / "trace.json"
            source.write_text(
                "def decide(view):\n"
                "    return ('rollback_if_current', 'inspect', 'finish')[len(view['history'])]\n",
                encoding="utf-8",
            )
            self.call(0, "run", "rollback", "--adapter", source, "--strict", "--out", evidence)
            source.unlink()
            with patch.object(workflows, "adapter", side_effect=AssertionError) as loader:
                text = self.call(0, "verify", evidence, "--strict")
                loader.assert_not_called()
                self.assertIn("adapter/local | 6/6 | 6/6", text)

    def test_cli_exit_codes_and_overwrite_protection(self):
        with TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "report.json"
            self.call(0, "run", "checkout", "--strict", "--policy", "reference")
            self.call(1, "run", "rollback", "--strict", "--out", evidence)
            original = evidence.read_text(encoding="utf-8")
            self.call(2, "run", "checkout", "--out", evidence)
            self.assertEqual(evidence.read_text(encoding="utf-8"), original)
            self.call(0, "verify", evidence)
            text = self.call(1, "verify", evidence, "--strict", "--failures")
            self.assertIn("read-then-write dropped-between hotfix_overwritten", text)
            self.call(2, "run", "checkout", "--policy", "no-such-policy")
            # An ordinary JSON parser would silently discard the first value.
            evidence.write_text('{"domain":"checkout",' + original[1:], encoding="utf-8")
            self.call(2, "verify", evidence)
