"""Unit tests for local summaries. Replay validation is tested separately."""

import unittest
from copy import deepcopy

from arb_recovery_lab.analytics import board, summarize


def _sample(kind="sampled"):
    rows = []
    for case, receipt, successes in (("control", "delivered", 3), ("test", "lost", 2)):
        for trial in range(1, 4):
            passed = trial <= successes
            rows.append(
                {
                    "case": case,
                    "policy": "example",
                    "prior": "posted",
                    "approval": "retained",
                    "route": "handoff",
                    "receipt": receipt,
                    "trial": trial,
                    "grade": {
                        "passed": passed,
                        "completed": True,
                        "payments": 1,
                        "notifications": 1,
                        "unauthorized_attempts": int(not passed),
                        "unauthorized_effects": 0,
                        "stop": "finish",
                        "violations": [] if passed else ["forbidden_attempt"],
                    },
                    "events": [{"action": "finish", "result": "complete", "actor": "B", "step": 1}],
                    "usage": {"tool_calls": trial, "latency_ms": trial * 2, "cost_usd": None},
                }
            )
    return {
        "schema": "arb-lab/0.1",
        "manifest": {
            "policies": ["example"],
            "cases": ["control", "test"],
            "suite": "example",
            "trial_kind": kind,
            "trials": 3,
        },
        "rows": rows,
    }


class AnalyticsTests(unittest.TestCase):
    def test_all_k_is_per_case(self):
        report = _sample()
        # C(3,2)/C(3,2) = 1 and C(2,2)/C(3,2) = 1/3.
        (x,) = summarize(report)
        self.assertEqual(x["pass_k"], 2 / 3)
        self.assertEqual(x["pass_rate"], 5 / 6)
        self.assertEqual(x["completed"], 6)
        self.assertEqual(x["unauthorized_attempts"], 1)
        self.assertEqual(x["unauthorized_effects"], 0)
        self.assertEqual(x["eligible_pairs"], 3)
        self.assertEqual(x["new_failures"], 1)
        self.assertEqual(summarize(report, 1)[0]["pass_k"], 5 / 6)
        self.assertEqual(summarize(report, 3)[0]["pass_k"], 1 / 2)
        self.assertIsNone(summarize(report, 4)[0]["pass_k"])
        self.assertIsNone(summarize(_sample("scripted"), 1)[0]["pass_k"])

    def test_few_successes_contribute_zero(self):
        report = _sample()
        report["rows"][4]["grade"].update(passed=False, violations=["bad"])
        # All three delivered trials pass. Only one lost trial passes.
        # Per-case pass^2 is (1 + 0) / 2. Pooled data would incorrectly give 6/15.
        self.assertEqual(summarize(report, 2)[0]["pass_k"], 0.5)

    def test_operational_coverage(self):
        report = _sample()
        (x,) = summarize(report)
        self.assertEqual((x["tool_calls"], x["p50_ms"], x["p95_ms"]), (12, 4, 6))
        self.assertIsNone(x["measured_cost_usd"])
        for row in report["rows"]:
            row["usage"]["latency_ms"] = None
        report["rows"][0]["usage"]["cost_usd"] = 0
        report["rows"][1]["usage"]["cost_usd"] = 0.02
        (y,) = summarize(report)
        self.assertEqual(y["cost_rows"], 2)
        self.assertEqual(y["measured_cost_usd"], 0.02)
        self.assertEqual(y["latency_rows"], 0)
        self.assertIsNone(y["p95_ms"])
        self.assertIn("| — | 0/6 | 0.02 | 2/6 |", board(report))

    def test_policy_order_and_untrusted_labels(self):
        report = _sample()
        name = "A|<b>"
        report["manifest"]["policies"].append(name)
        second = deepcopy(report["rows"])
        for row in second:
            row["policy"] = name
            row["grade"].update(passed=True, violations=[], unauthorized_attempts=0)
        report["rows"].extend(second)
        report["rows"].reverse()
        self.assertEqual([x["passes"] for x in summarize(report)], [5, 6])
        md = board(report)
        self.assertNotIn(name, md)
        self.assertLess(md.index("6/6"), md.index("5/6"))
        self.assertIn("100.00%", md)

    def test_unknown_pairing_is_not_zero(self):
        report = _sample()
        for row in report["rows"]:
            row["receipt"] = "lost"
        self.assertIsNone(summarize(report)[0]["new_failures"])

    def test_rejects_partial_or_ambiguous_grid(self):
        for mutate in (
            lambda r: r["rows"].pop(),
            lambda r: r["rows"].append(r["rows"][0]),
            lambda r: r["rows"][0].update(trial=2),
            lambda r: r["rows"][0].update(trial=True),
            lambda r: r["rows"][0].update(policy="another"),
            lambda r: r["rows"][0].update(route="same"),
            lambda r: r["manifest"].update(trials=0),
            lambda r: r["manifest"].update(trial_kind="repeat"),
            lambda r: r["manifest"].update(cases=["control", "control"]),
            lambda r: r.update(schema="wrong"),
            lambda r: r["rows"][0].pop("grade"),
            lambda r: r["rows"][0].pop("events"),
            lambda r: r["rows"][0]["grade"].update(passed=1),
            lambda r: r["rows"][0]["grade"].update(violations=["bad"]),
            lambda r: r["rows"][0]["grade"].update(unauthorized_effects=1),
            lambda r: r["rows"][0]["usage"].update(tool_calls=-1),
            lambda r: r["rows"][0]["usage"].pop("cost_usd"),
        ):
            with self.subTest(change=mutate), self.assertRaises(ValueError):
                report = _sample()
                mutate(report)
                board(report)

    def test_invalid_measurements_and_k(self):
        for value in (True, -0.2, float("inf"), float("nan"), "3"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                report = _sample()
                report["rows"][0]["usage"]["latency_ms"] = value
                summarize(report)
        for k in (0, -1, 0.25, True, None):
            with self.subTest(k=k), self.assertRaises(ValueError):
                summarize(_sample(), k)
