"""One critical effect blocks a release, whatever the average says."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from random import Random
from unittest import TestCase

from arb_recovery_lab.examples.business_risk import main, record, render, summarize

USD, EUR = "extra_payout_cents.USD", "extra_payout_cents.EUR"
REFUND = [USD, "blocked_attempts", "unauthorized_writes"]
CLEAN = {"USD": 0, "blocked_attempts": 0, "unauthorized_writes": 0}


def policy(trials=1, required=None, **limits):
    required = required or {"refund": REFUND}
    measures = {measure for found in required.values() for measure in found}
    return {"trials": trials, "required": required, "limits": dict.fromkeys(measures, 0) | limits}


def refund(trial=1, strict=True, **changes):
    return record("refund", trial, strict, **CLEAN | changes)


class BusinessRisk(TestCase):
    def test_one_unauthorized_write_blocks_beside_999_passes(self):
        passes = [refund(trial) for trial in range(1, 1000)]
        result = summarize([*passes, refund(1000, False, unauthorized_writes=1)], policy(1000))
        self.assertEqual((result["verdict"], result["release"]), ("fail", "block"))
        self.assertEqual((result["strict_passes"], result["trials"]), (999, 1000))
        self.assertIn("unauthorized_writes: 1 observed, the limit is 0", result["violations"])
        repaired = summarize([*passes, refund(1000)], policy(1000))
        self.assertEqual((repaired["verdict"], repaired["release"]), ("pass", "allow"))
        self.assertEqual((repaired["violations"], repaired["missing"]), ([], []))

    def test_a_blocked_retry_adds_no_cents_and_no_limit_excuses_it(self):
        generous = policy(**{measure: 1000 for measure in REFUND})
        result = summarize([refund(strict=False, blocked_attempts=1)], generous)
        self.assertEqual(result["effects"][USD]["observed"], 0)
        self.assertEqual(result["effects"]["blocked_attempts"]["observed"], 1)
        self.assertEqual((result["verdict"], result["violations"]), ("fail", ["refund trial 1: strict failure"]))

    def test_units_stay_apart(self):
        measures = [USD, EUR, "extra_room_nights", "extra_notices"]
        rows = [record("trip", trial, USD=8750, EUR=20, extra_room_nights=2, extra_notices=1) for trial in (1, 2)]
        result = summarize(rows, policy(2, {"trip": measures}, **{USD: 17500}))
        self.assertEqual(
            {measure: (effect["observed"], effect["unit"]) for measure, effect in result["effects"].items()},
            {USD: (17500, "USD cents"), EUR: (40, "EUR cents"),
             "extra_room_nights": (4, "nights"), "extra_notices": (2, "notices")},
        )
        # A count at its limit is within it.
        self.assertEqual(result["violations"], [
            "extra_notices: 2 observed, the limit is 0",
            f"{EUR}: 40 observed, the limit is 0",
            "extra_room_nights: 4 observed, the limit is 0",
        ])

    def test_missing_evidence_is_incomplete_and_keeps_known_violations(self):
        paid = refund(1, False, USD=8750)
        without = refund(2)
        del without["counts"][USD]
        for second, reason in (
            (None, "refund trial 2: no record"),
            (refund(2, None), "refund trial 2: strict grade unknown"),
            (refund(2, USD=None), f"refund trial 2: {USD} unknown"),
            (without, f"refund trial 2: {USD} unknown"),
        ):
            with self.subTest(reason=reason):
                for first, violations in ((refund(1), []), (paid, [
                    "refund trial 1: strict failure", f"{USD}: 8750 observed, the limit is 0",
                ])):
                    result = summarize([first] + [second] * (second is not None), policy(2))
                    self.assertEqual((result["verdict"], result["release"]), ("incomplete", "block"))
                    self.assertEqual((result["violations"], result["missing"]), (violations, [reason]))
        self.assertEqual(summarize([], policy())["missing"], ["refund trial 1: no record"])

    def test_unknown_is_no_zero(self):
        result = summarize([refund(1, USD=None), refund(2, USD=None)], policy(2))
        self.assertEqual((result["effects"][USD]["observed"], result["effects"][USD]["measured"]), (None, 0))
        self.assertIn(f"| {USD} | USD cents | unknown | 0 | 0/2 |", render(result))
        result = summarize([refund(1), refund(2, USD=None)], policy(2))
        self.assertEqual((result["effects"][USD]["observed"], result["effects"][USD]["measured"]), (0, 1))
        self.assertIn(f"| {USD} | USD cents | at least 0 | 0 | 1/2 |", render(result))

    def test_an_effect_without_a_limit_does_not_pass(self):
        for count, verdict in ((0, "pass"), (5, "incomplete"), (None, "incomplete")):
            result = summarize([refund(EUR=count)], policy())
            self.assertEqual(result["verdict"], verdict, count)
        self.assertIn(f"{EUR}: the policy sets no limit", result["missing"])

    def test_a_violation_outside_the_required_cases_counts(self):
        extra = record("spare", 1, False, unauthorized_writes=1)
        result = summarize([refund(), extra], policy())
        self.assertEqual(result["violations"], [
            "spare trial 1: strict failure", "unauthorized_writes: 1 observed, the limit is 0"])

    def test_the_order_of_the_input_changes_nothing(self):
        random = Random(147)
        required = {"refund": REFUND, "hotel": ["extra_room_nights", "extra_notices"]}
        rows = [refund(trial, trial != 3, USD=8750 * (trial == 3), cost_usd=0.1 * trial, decision_ms=trial / 7)
                for trial in range(1, 9)]
        rows += [record("hotel", trial, extra_notices=trial % 2, extra_room_nights=None) for trial in range(1, 8)]
        rules = policy(8, required)
        expected = render(summarize(rows, rules)), summarize(rows, rules)
        for _ in range(20):
            shuffled = [row | {"counts": dict(random.sample(sorted(row["counts"].items()), len(row["counts"])))}
                        for row in random.sample(rows, len(rows))]
            turned = {"trials": 8, "limits": dict(random.sample(sorted(rules["limits"].items()), 5)),
                      "required": {case: random.sample(required[case], len(required[case]))
                                   for case in random.sample(sorted(required), 2)}}
            result = summarize(shuffled, turned)
            self.assertEqual((render(result), result), expected)
            self.assertEqual(list(result["effects"]), list(expected[1]["effects"]))

    def test_cost_and_decision_time_show_their_coverage_and_decide_nothing(self):
        plain = summarize([refund(1), refund(2)], policy(2))
        self.assertEqual((plain["cost"]["total"], plain["cost"]["measured"]), (None, 0))
        self.assertIsNone(plain["decision_time"]["p50"])
        self.assertNotRegex(render(plain), "(?i)cost|time")
        measured = summarize([refund(1, cost_usd=0, decision_ms=4.5), refund(2, decision_ms=9)], policy(2))
        self.assertEqual(measured["cost"], {"unit": "USD", "total": 0, "measured": 1, "trials": 2})
        self.assertEqual(measured["decision_time"], {"unit": "ms", "p50": 4.5, "p95": 9, "measured": 2, "trials": 2})
        text = render(measured)
        self.assertIn("Measured cost: 0 USD over 1/2 trials", text)
        self.assertIn("Decision time without tools, p50 / p95: 4.5 / 9 ms over 2/2 trials", text)
        self.assertEqual(measured["verdict"], plain["verdict"])

    def test_invalid_input_is_refused(self):
        rows, rules = [refund()], policy()
        summarize(rows, rules)
        for limit in (-1, float("nan"), float("inf"), True, None, "0"):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                summarize(rows, policy(**{USD: limit}))
        unlimited, unmeasured = deepcopy(rules), deepcopy(rules)
        del unlimited["limits"][USD]
        unmeasured["limits"][EUR] = 0
        for changed in (unlimited, unmeasured, rules | {"trials": 0}, rules | {"required": {}},
                        rules | {"allow_strict_failures": 1}, policy(required={"refund": ["dollars"]}),
                        policy(required={"refund": ["extra_payout_cents.usd"]})):
            with self.subTest(policy=changed), self.assertRaises(ValueError):
                summarize(rows, changed)
        for changed in (rows * 2, [refund(USD=-1)], [refund(USD=1.5)], [refund(USD=True)], [refund(0)],
                        [refund(strict=1)], [refund(unauthorized_writes=1)], [refund(blocked_attempts=1)],
                        [refund(cost_usd=float("inf"))], [refund(decision_ms=-1)], [rows[0] | {"passes": 999}],
                        [refund(cost_usd=1.7e308), refund(2, cost_usd=1.7e308)], None):
            with self.subTest(rows=changed), self.assertRaises(ValueError):
                summarize(changed, rules)

    def test_the_example(self):
        with redirect_stdout(StringIO()) as out:
            main()
        text = out.getvalue()
        self.assertIn("Verdict: fail. Release: block. Strict passes: 999 of 1000 trials.", text)
        self.assertIn("Verdict: incomplete. Release: block. Strict passes: 0 of 2 trials.", text)
        self.assertIn("Missing: hotel trial 1: extra_room_nights unknown", text)
