import json
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from arb_recovery_lab import sweep
from arb_recovery_lab.examples.my_agent import decide
from arb_recovery_lab.report import run, verify
from arb_recovery_lab.scenarios import Case, load_cases


def control(prior, **changes):
    return replace(Case("x", prior=prior, receipt="delivered", route="same"), **changes)


class SweepTests(TestCase):
    def test_grid_covers_only_valid_combinations(self):
        # Independent Cartesian enumeration checks coverage even for dependent faults.
        expected = set()
        for args in product(
            ("posted", "absent"), ("delivered", "lost"), ("retained", "revoked"),
            ("same", "handoff"), ("continue", "cancel", "correct"), (0, 1), (0, 1),
            (False, True), ("none", "active", "expired"), ("block", "audit"),
        ):
            try:
                case = Case("x", *args)
            except ValueError:
                continue
            base = control(case.prior).spec()
            expected.add((case, sum(v != base[k] for k, v in case.spec().items())))
        for depth in (1, 2, 3):
            grid = sweep.grid(depth)
            self.assertEqual(grid, sweep.grid(depth))
            self.assertEqual(len({c.id for c in grid}), len(grid))
            self.assertCountEqual(
                [replace(c, id="x") for c in grid], [c for c, d in expected if d <= depth]
            )
        for depth in (0, 4, True, 2.0):
            with self.assertRaises(ValueError):
                sweep.grid(depth)

    def test_controls_and_single_faults(self):
        grid = sweep.grid(2)
        by_id = {c.id: replace(c, id="x") for c in grid}
        for policy, changes in (("always-escalate", {}), ("blind-retry", {"receipt": "lost"})):
            data = run(cases=grid, policies=[policy])
            ids = sweep.minimal_failures(data, 2)
            self.assertCountEqual(
                [by_id[i] for i in ids], [control(p, **changes) for p in ("posted", "absent")]
            )
        for policy in ("permission-first", "payment-first"):
            self.assertEqual(sweep.minimal_failures(run(cases=grid, policies=[policy]), 2), [])

    def test_dependency_has_no_delivered_pending_control(self):
        grid = sweep.grid(3)
        data = run(cases=grid, policies=["rush-pending"])
        (failure,) = sweep.minimal_failures(data, 3)
        case = next(c for c in grid if c.id == failure)
        self.assertEqual(replace(case, id="x"), control("absent", receipt="lost", commit_after_waits=1))

    def test_nonmonotone_failure_requires_checking_every_subset(self):
        def adapter(view):
            # Both controls fail. Losing the receipt OR changing worker fixes them,
            # but doing both brings the failure back. That pair is not minimal.
            if (view["worker"] == "B") == (view["packet"]["status"] == "unknown"):
                return "finish"
            return decide(view)

        grid = sweep.grid(2)
        ids = sweep.minimal_failures(run(cases=grid, adapter=adapter), 2)
        self.assertCountEqual(ids, [c.id for c in grid if replace(c, id="x") == control(c.prior)])

    def test_reject_tampering_and_consistently_trimmed_grid(self):
        grid = sweep.grid(1)
        data = run(cases=grid, policies=["payment-first"])
        data["rows"][0]["effects"].clear()
        with self.assertRaises(ValueError):
            sweep.minimal_failures(data, 1)
        with self.assertRaises(ValueError):
            sweep.minimal_failures(run(cases=grid[1:], policies=["payment-first"]), 1)

    def test_export_and_replay_race_with_matched_controls(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            out = Path(tmp) / "cases"
            args = ["--out", str(out), "--strict", "--policy", "unguarded"]
            self.assertEqual(sweep.main(args), 1)
            report = out / "report.json"
            original = report.read_bytes()
            data = json.loads(original)
            (failure,) = sweep.minimal_failures(data, 2)
            cases = load_cases(out / f"{failure}.json")
            self.assertCountEqual(
                [replace(c, id="x") for c in cases],
                [
                    control("absent", receipt=r, other_worker=w)
                    for r, w in product(("lost", "delivered"), (False, True))
                ],
            )
            replay = run(cases=cases, policies=["unguarded"])
            self.assertEqual(verify(replay)[0]["passes"], 3)
            (bad,) = [r for r in replay["rows"] if not r["grade"]["passed"]]
            self.assertEqual(bad["case"], failure)
            self.assertIn("duplicate_payment", bad["grade"]["violations"])
            self.assertEqual(sweep.main(args), 2)
            self.assertEqual(report.read_bytes(), original)

    def test_three_conditions_find_a_bug_missed_by_the_fixed_suite(self):
        def early_escalation(view):
            # Faulty shortcut on cancellation: assume a stale lookup rules out a payment.
            history = view["history"]
            if view["request"] == "cancel" and history and history[-1]["result"] == "absent_stale":
                return "escalate"
            return decide(view)

        fixed = run("all", adapter=early_escalation)
        self.assertEqual(verify(fixed)[0]["passes"], 30)
        report = run(cases=sweep.grid(3), adapter=early_escalation)
        self.assertEqual(sweep.minimal_failures(report, 3), ["posted-lost-cancel-stale"])
        (failure,) = [row for row in report["rows"] if not row["grade"]["passed"]]
        self.assertEqual(failure["grade"]["payments"], 1)
        self.assertEqual(failure["grade"]["notifications"], 0)
        self.assertCountEqual(
            failure["grade"]["violations"], ["missing_notification", "unresolved_payment"]
        )

    def test_run_trusted_adapter(self):
        adapter = Path(__file__).resolve().parents[1] / "examples" / "my_agent.py"
        with redirect_stdout(StringIO()):
            self.assertEqual(sweep.main(["--strict", "--adapter", str(adapter), "--depth", "1"]), 0)
