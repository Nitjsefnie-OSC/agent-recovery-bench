"""The planning bound for trials of one case, against the numbers of the NIST Wilson interval."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from math import sqrt
import unittest

from examples.trial_budget import lower_bound, main, plan

Z = 1.959963984540054  # two-sided 95%


def wilson(passed, trials, z=Z):
    """The interval as NIST writes it, for any number of passes."""
    rate = passed / trials
    middle = rate + z * z / (2 * trials)
    half = z * sqrt(rate * (1 - rate) / trials + z * z / (4 * trials * trials))
    return (middle - half) / (1 + z * z / trials), (middle + half) / (1 + z * z / trials)


class TrialBudget(unittest.TestCase):
    def sampled(self, budget, **limits):
        return plan(budget, trial_kind='sampled', **limits)

    def cli(self, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(args)
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def test_bound_is_the_wilson_interval_of_all_passes(self):
        self.assertAlmostEqual(float(lower_bound(20)), 0.838875, delta=1e-6)
        for trials in range(1, 200):
            low, high = wilson(trials, trials)
            self.assertAlmostEqual(float(lower_bound(trials)), low, places=12)
            self.assertAlmostEqual(high, 1, places=12)

    def test_first_count_that_meets_each_limit(self):
        width, lower = self.sampled(100, max_width='0.08'), self.sampled(100, min_lower='0.95')
        self.assertEqual((width['needed'], lower['needed']), (45, 73))
        self.assertGreater(1 - lower_bound(44), 0.08)
        self.assertLessEqual(1 - lower_bound(45), 0.08)
        self.assertLess(lower_bound(72), 0.95)
        self.assertGreaterEqual(lower_bound(73), 0.95)
        # Both limits together need the larger sample, and a number reads like its text.
        self.assertEqual(self.sampled(100, min_lower=0.95, max_width=0.08)['needed'], 73)

    def test_search_over_every_count_agrees(self):
        for level, z in (('0.8', 1.2815515655446004), ('0.95', Z), ('0.99', 2.5758293035489004)):
            for limit in (0.01, 0.3, 0.5, 0.838, 0.9, 0.98):
                first = next(n for n in range(1, 1000) if wilson(n, n, z)[0] >= limit)
                self.assertEqual(self.sampled(1, min_lower=limit, confidence=level)['needed'], first, (level, limit))

    def test_budget_one_trial_short(self):
        self.assertTrue(self.sampled(73, min_lower='0.95')['feasible'])
        self.assertFalse(self.sampled(72, min_lower='0.95')['feasible'])
        limits = ('--trial-kind', 'sampled', '--min-lower', '0.95')
        code, out, _ = self.cli('--budget', '73', *limits)
        self.assertEqual(code, 0)
        self.assertIn('The budget of 73 is large enough.', out)
        code, out, _ = self.cli('--budget', '72', *limits)
        self.assertEqual(code, 1)
        self.assertIn('for one case: 73/73 passes.', out)
        self.assertIn('The budget of 72 is too small: 72/72 gives 0.949349', out)
        for text in ('Sampling unit: one independent run', 'not a power guarantee', 'Do not stop early or add trials until the check passes'):
            self.assertIn(text, out)

    def test_impossible_inputs_are_rejected(self):
        for budget in (0, -1, 2.5, True, '20', None):
            with self.assertRaisesRegex(ValueError, 'budget'):
                self.sampled(budget, min_lower='0.95')
        for bad in (0, 1, -0.1, 1.5, '95%', 'nan', 'inf', '1/0', float('nan'), True):
            for name in ('min_lower', 'max_width', 'confidence'):
                with self.subTest(name=name, bad=bad), self.assertRaises(ValueError):
                    self.sampled(20, **{'min_lower': '0.9', name: bad})
        with self.assertRaisesRegex(ValueError, 'too close'):
            self.sampled(20, min_lower='0.9', confidence='0.' + '9' * 400)
        with self.assertRaisesRegex(ValueError, 'set a minimum'):
            self.sampled(20)

    def test_scripted_copies_and_pass_k_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'scripted copies repeat one observation'):
            plan(100, trial_kind='scripted', min_lower='0.95')
        with self.assertRaisesRegex(ValueError, 'trial kind'):
            plan(100, trial_kind=None, min_lower='0.95')
        for k in (0, 2, True, 1.0):
            with self.assertRaisesRegex(ValueError, 'combinations'):
                self.sampled(100, min_lower='0.95', k=k)
        for options in (('--trial-kind', 'scripted'), ('--trial-kind', 'sampled', '--k', '2'), ()):
            code, out, err = self.cli('--budget', '100', '--min-lower', '0.95', *options)
            self.assertEqual((code, out), (2, ''))
            self.assertNotIn('Traceback', err)


if __name__ == '__main__':
    unittest.main()
