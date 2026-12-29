"""What repeated trials support, and what they do not."""

from contextlib import redirect_stdout
from fractions import Fraction
from io import StringIO
from math import comb
from unittest import TestCase

from arb_recovery_lab.examples.repeat_reliability import (
    compare, main, reliability, render, render_comparison, sample, wilson,
)


class RepeatReliability(TestCase):
    def test_three_of_four(self):
        result = reliability(sample({"refund": 3}, 4))
        (case,) = result["cases"]
        self.assertEqual((case["n"], case["successes"], case["rate"]), (4, 3, Fraction(3, 4)))
        self.assertEqual((case["pass_k"], result["pass_k"]), (Fraction(1, 2), Fraction(1, 2)))
        self.assertEqual((result["k"], result["case_count"], result["reasons"]), (2, 1, []))
        self.assertEqual(result["aggregation"], "mean over cases, equal weight")

    def test_cases_weigh_the_same(self):
        result = reliability(sample({"a": 3, "b": 1}, 3))
        self.assertEqual(result["pass_k"], Fraction(1, 2))

    def test_the_interval_of_one_case(self):
        for passed, trials, low, high in ((5, 5, 0.5655, 1), (0, 5, 0, 0.4345), (3, 4, 0.3006, 0.9544)):
            interval = reliability(sample({"refund": passed}, trials))["cases"][0]["interval"]
            self.assertAlmostEqual(interval[0], low, 4)
            self.assertAlmostEqual(interval[1], high, 4)
        # Five of five passes cannot show 95%, although pass^5 is 1.
        perfect = reliability(sample({"refund": 5}, 5), k=5)
        self.assertEqual(perfect["pass_k"], 1)
        self.assertLess(perfect["cases"][0]["interval"][0], 0.95)
        self.assertLess(wilson(5, 5, 0.99)[0], wilson(5, 5, 0.9)[0])

    def test_no_estimate_without_independent_complete_trials(self):
        gap = sample({"a": 3, "b": 3}, 3)
        del gap["rows"][-1]
        for build, reason in (
            (sample({"a": 3, "b": 3}, 3, "scripted"), "scripted trials repeat one observation"),
            (gap, "1 of 6 trials are missing"),
            (dict(gap, rows=[]), "6 of 6 trials are missing"),
        ):
            with self.subTest(reason=reason):
                result = reliability(build)
                self.assertEqual((result["pass_k"], result["reasons"]), (None, [reason]))
                for case in result["cases"]:
                    self.assertEqual((case["rate"], case["interval"], case["pass_k"]), (None, None, None))
                self.assertIn(f"No estimate: {reason}", render(result))
        self.assertEqual([case["n"] for case in reliability(gap)["cases"]], [3, 2])

    def test_too_few_trials_for_k_leave_the_single_run_interval(self):
        result = reliability(sample({"refund": 2}, 2), k=3)
        self.assertEqual((result["pass_k"], result["cases"][0]["pass_k"]), (None, None))
        self.assertEqual(result["reasons"], ["pass^3 needs 3 trials of each case, 2 were planned"])
        self.assertIsNotNone(result["cases"][0]["interval"])

    def test_two_builds_on_the_same_cases(self):
        names = [f"case-{number}" for number in range(16)]
        weak, strong = sample(dict.fromkeys(names, 1), 5), sample(dict.fromkeys(names, 4), 5)
        result = compare(weak, strong)
        self.assertEqual((result["difference"], result["pass_k_difference"]), (Fraction(3, 5), Fraction(3, 5)))
        self.assertAlmostEqual(result["interval"][0], 0.6 - 0.2147, 4)
        self.assertAlmostEqual(result["interval"][1], 0.6 + 0.2147, 4)
        self.assertEqual((result["evidence"], result["reasons"]), ("higher", []))
        self.assertEqual(compare(strong, weak)["evidence"], "lower")
        shuffled = dict(strong, cases=names[::-1], rows=strong["rows"][::-1])
        self.assertEqual(compare(weak, shuffled), result)

    def test_equal_or_few_results_are_insufficient(self):
        perfect = sample({"a": 5, "b": 5}, 5)
        for other, difference in ((perfect, 0), (sample({"a": 3, "b": 4}, 5), Fraction(3, 10))):
            result = compare(other, perfect)
            self.assertEqual((result["difference"], result["evidence"]), (difference, "insufficient"))
            self.assertLess(result["interval"][0], 0)
            self.assertEqual(result["reasons"], ["the interval contains zero"])

    def test_no_comparison_of_different_cases_or_unusable_trials(self):
        build = sample({"a": 5, "b": 0}, 5)
        gap = dict(build, rows=build["rows"][1:])
        for other, reasons in (
            (sample({"a": 5, "c": 5}, 5), ["cases of the baseline alone: b", "cases of the candidate alone: c"]),
            (sample({"c": 5}, 5), ["cases of the baseline alone: a, b", "cases of the candidate alone: c"]),
            (sample({"a": 5, "b": 5}, 5, "scripted"), ["candidate: scripted trials repeat one observation"]),
            (gap, ["candidate: 1 of 10 trials are missing"]),
        ):
            with self.subTest(reasons=reasons):
                result = compare(build, other)
                self.assertEqual((result["evidence"], result["reasons"]), ("insufficient", reasons))
                self.assertEqual((result["difference"], result["interval"], result["pass_k_difference"]), (None,) * 3)
                self.assertIn("interval unavailable", render_comparison(result))
        # The case that both have is still shown.
        self.assertEqual(compare(build, sample({"a": 4}, 5))["pairs"],
                         [{"case": "a", "rate": Fraction(-1, 5), "pass_k": Fraction(-2, 5)}])

    def test_the_interval_of_a_comparison_covers_the_true_difference(self):
        """Exact, over all outcomes of 4 trials of one case for one build and 6 for the other."""
        spans = {(left, right): compare(sample({"a": left}, 4), sample({"a": right}, 6))["interval"]
                 for left in range(5) for right in range(7)}

        def chance(passed, trials, rate):
            return comb(trials, passed) * rate ** passed * (1 - rate) ** (trials - passed)

        for left_rate in (0, 0.1, 0.5, 0.9, 1):
            for right_rate in (0, 0.2, 0.5, 0.95, 1):
                covered = sum(chance(left, 4, left_rate) * chance(right, 6, right_rate)
                              for (left, right), (low, high) in spans.items()
                              if low - 1e-12 <= right_rate - left_rate <= high + 1e-12)
                self.assertGreaterEqual(covered, 0.95, (left_rate, right_rate))

    def test_invalid_input_is_refused(self):
        build = sample({"a": 1}, 2)
        row = build["rows"][0]
        for changed in (
            dict(build, rows=[*build["rows"], row]),
            dict(build, rows=[row | {"trial": 3}]), dict(build, rows=[row | {"trial": True}]),
            dict(build, rows=[row | {"case": "b"}]), dict(build, rows=[row | {"passed": 1}]),
            dict(build, rows=[row | {"pass_k": 1}]), dict(build, rows=None),
            dict(build, cases=[]), dict(build, cases=["a", "a"]), dict(build, trials=0),
            dict(build, trial_kind="replayed"), dict(build, threshold=0.9), None,
        ):
            with self.subTest(build=changed), self.assertRaises(ValueError):
                reliability(changed)
            with self.subTest(candidate=changed), self.assertRaises(ValueError):
                compare(build, changed)
        for options in ({"k": 0}, {"k": True}, {"confidence": 1.0}, {"confidence": 0.0},
                        {"confidence": float("nan")}, {"confidence": 1e-20}, {"confidence": "0.95"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                reliability(build, **options)

    def test_the_example(self):
        with redirect_stdout(StringIO()) as out:
            main()
        text = out.getvalue()
        self.assertIn("| lost-receipt | 5 | 5 | 0.566 to 1.000 | 1 |", text)
        self.assertIn("Evidence of a difference: insufficient", text)
        self.assertIn("No estimate: scripted trials repeat one observation", text)
