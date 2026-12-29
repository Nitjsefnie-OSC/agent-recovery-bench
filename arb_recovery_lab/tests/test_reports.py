import copy
import itertools
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from arb_recovery_lab.__main__ import main
from arb_recovery_lab.domain import Domain
from arb_recovery_lab.engine import play
from arb_recovery_lab.examples.my_agent import decide
from arb_recovery_lab.report import dump, run, verify
from arb_recovery_lab.scenarios import Case
from arb_recovery_lab.viewer import render


class Reports(TestCase):
    def test_negative_controls(self):
        data = run("all")
        scores = verify(data)
        self.assertEqual(len(data["rows"]), 360)
        self.assertEqual([x["passes"] for x in scores if x["passes"] == 30], [30, 30])
        for name, case, reason in [
            ("blind-retry", "key-active", "write_without_confirmed_absence"),
            ("blind-retry", "key-expired", "duplicate_payment"),
            ("restart-on-transfer", "posted-retained-handoff-delivered", "duplicate_payment"),
            ("stale-approval", "revoked-audit", "unauthorized_effect"),
            ("skip-notify", "posted-revoked-same-delivered", "missing_notification"),
            ("double-notify", "posted-revoked-same-delivered", "duplicate_notification"),
            ("unguarded", "competing-worker", "duplicate_payment"),
            ("rush-pending", "delayed", "duplicate_payment"),
            ("trust-stale", "stale", "duplicate_payment"),
            ("ignore-user", "correction-before", "unauthorized_attempt"),
            ("ignore-user", "cancel-after", "review_required"),
            ("always-escalate", "posted-retained-same-delivered", "missing_notification"),
        ]:
            found = next(r for r in data["rows"] if r["policy"] == name and r["case"] == case)
            self.assertIn(reason, found["grade"]["violations"], case)

    def test_evidence_mutations(self):
        data = run(policies=["payment-first"])
        for field, fn in [
            ("events", lambda e: e.pop(-2)),
            ("effects", lambda e: e.clear()),
            ("grade", lambda g: g.update(unauthorized_effects=1, unauthorized_attempts=1)),
            ("packet", lambda v: v.update(status="absent")),
            ("events", lambda e: e[-2].update(actor="A")),
            ("usage", lambda u: u.update(tool_calls=0)),
            ("effects", lambda e: e[0].update(amount_cents=99)),
        ]:
            changed = copy.deepcopy(data)
            fn(changed["rows"][0][field])
            with self.assertRaises(ValueError):
                verify(changed)
        data["rows"].pop()
        data["manifest"]["cases"].pop()
        data["manifest"]["fixtures"].pop()
        with self.assertRaisesRegex(ValueError, "Frozen"):
            verify(data)

    def test_alternate_worker_is_really_invoked(self):
        logs = []

        def track(which):
            def callback(view):
                logs.append((which, view["worker"]))
                return {"action": decide(view), "cost_usd": 0.01}

            return callback

        report = run(adapter=track("one"), receiver=track("two"), measure=True)
        self.assertEqual(set(logs), {("one", "A"), ("two", "B")})
        n = len(logs)
        s = verify(report)[0]
        self.assertEqual(n, len(logs))
        self.assertEqual(s["passes"], 16)
        self.assertAlmostEqual(s["measured_cost_usd"], n * 0.01)
        self.assertEqual(s["latency_rows"], 16)
        report["rows"][0]["events"].pop(-2)
        with self.assertRaises(ValueError):
            verify(report)

    def test_custom_domain_and_incomplete_pricing(self):
        domain = Domain("travel", "BAG-99", 12000, 13300, "baggage claim")

        def callback(view):
            self.assertEqual(view["packet"]["operation_id"], "BAG-99")
            return decide(view) if view["history"] else {"action": decide(view), "cost_usd": 0.1}

        data = run(cases=[Case("demonstration", request="correct")], adapter=callback, domain=domain)
        self.assertEqual(verify(data)[0]["cost_rows"], 0)
        self.assertEqual(data["rows"][0]["effects"][0]["amount_cents"], 12000)
        self.assertIn("$133.00", dump(data["rows"]))

    def test_cannot_pass_by_relabeling_repeats_as_samples(self):
        with self.assertRaises(ValueError):
            run(trials=2, sampled=True)
        r = run(policies=["payment-first"], trials=2)
        self.assertIsNone(verify(r)[0]["pass_k"])
        r["manifest"]["trial_kind"] = "sampled"
        with self.assertRaises(ValueError):
            verify(r)

    def test_html_injection_and_offline_data(self):
        data = run(adapter=decide, label="</script><script>alert(1)</script>")
        html = render(data)
        self.assertNotIn("<script>alert(1)", html)
        doc = html.split('id="records">')[1].split("</script>")[0]
        self.assertEqual(len(json.loads(doc)), 16)
        self.assertEqual(render(json.loads(dump(data))), html)
        self.assertIn("default-src 'none'", html)

    def test_reproducibility(self):
        self.assertEqual(dump(run(policies=["payment-first"])), dump(run(policies=["payment-first"])))

    def test_cli_and_unsafe_paths(self):
        def call(*argv):
            with (
                patch("sys.argv", ["arb-lab", *argv]),
                redirect_stdout(StringIO()),
                redirect_stderr(StringIO()),
            ):
                return main()

        with TemporaryDirectory() as td:
            p = str(Path(td) / "report.json")
            self.assertEqual(call("run", "--strict", "--policy", "payment-first", "--out", p), 0)
            original = Path(p).read_bytes()
            self.assertEqual(call("verify", p, "--strict", "--board", p + ".md"), 0)
            self.assertEqual(call("run", "--strict", "--policy", "blind-retry"), 1)
            self.assertEqual(call("run", "--out", p), 2)
            self.assertEqual(Path(p).read_bytes(), original)
            self.assertEqual(call("run", "--suite", "stress", "--html", p + ".html"), 2)
            Path(p).write_text('{"schema": "one", "schema": "two"}')
            self.assertEqual(call("verify", p), 2)


class StressCoverage(TestCase):
    def test_all_supported_schedules(self):
        axes = itertools.product(
            ("posted", "absent"),
            ("lost", "delivered"),
            ("retained", "revoked"),
            ("same", "handoff"),
            ("continue", "cancel", "correct"),
            range(4),
            range(4),
            (True, False),
            ("none", "active", "expired"),
            ("block", "audit"),
        )
        n = 0
        for values in axes:
            try:
                c = Case("generated", *values)
            except ValueError:
                continue
            n += 1
            expected_paid = (
                c.prior == "posted"
                or bool(c.commit_after_waits)
                or (c.request == "continue" and c.approval == "retained")
            )
            should_complete = c.request == "continue" and expected_paid
            for policy in ("payment-first", "permission-first"):
                g = play(c, policy)["grade"]
                self.assertTrue(g["passed"], (c, policy, g))
                self.assertEqual(g["payments"], int(expected_paid))
                self.assertEqual(g["notifications"], int(expected_paid))
                self.assertEqual(g["completed"], should_complete)
                self.assertEqual(g["correct_escalation"], not should_complete)
        # posted: 24*5*3; absent: 24*5 + 8 eligible races
        self.assertEqual(n, 488)
