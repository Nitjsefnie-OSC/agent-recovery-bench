"""Plan how many trials one case needs before you pay for them.

Usage:
    python -m examples.trial_budget --budget 40 --trial-kind sampled --min-lower 0.95

It finds the smallest fixed number of trials whose two-sided Wilson interval can
meet your limits if every trial passes. That is an optimistic planning bound and
no power guarantee: with a single failure the same number is too small.
Nothing is run and no model is called.

Exit codes: 0 the budget is large enough, 1 it is too small, 2 invalid input.
"""
import argparse
from fractions import Fraction
from math import ceil
from statistics import NormalDist

from recovery_bench.validation import require


def share(value, name):
    """An exact number between 0 and 1, both excluded. A decimal is read as it is written."""
    try:
        number = Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        raise ValueError(f'{name} must be a number') from None
    require(0 < number < 1, f'{name} must lie between 0 and 1, both excluded')
    return number


def lower_bound(trials, confidence='0.95'):
    """The lower end of the Wilson interval when all trials pass. The upper end is then 1."""
    return trials / (trials + squared_z(confidence))


def squared_z(confidence):
    tail = float((1 - share(confidence, 'confidence')) / 2)
    require(0 < tail < 0.5, 'confidence is too close to 0 or 1')
    return Fraction(NormalDist().inv_cdf(tail)) ** 2


def plan(budget, *, trial_kind, min_lower=None, max_width=None, confidence='0.95', k=1):
    """The trials that all have to pass, and whether the budget holds them."""
    require(type(budget) is int and budget > 0, 'budget must be a positive integer')
    require(trial_kind in ('sampled', 'scripted'), 'trial kind must be sampled or scripted')
    require(trial_kind == 'sampled', 'scripted copies repeat one observation, so more of them prove nothing')
    require(type(k) is int and k == 1,
            'pass^k reuses each trial in many combinations, which are not independent. Plan for single trials')
    require(min_lower is not None or max_width is not None, 'set a minimum lower bound, a maximum width or both')
    limits = []
    if min_lower is not None:
        limits.append(share(min_lower, 'minimum lower bound'))
    if max_width is not None:
        # The upper end is 1, so a width of at most w is a lower bound of at least 1 - w.
        limits.append(1 - share(max_width, 'maximum width'))
    limit = max(limits)
    # n / (n + z^2) >= limit, solved for n without rounding.
    needed = ceil(squared_z(confidence) * limit / (1 - limit))
    return dict(needed=needed, budget=budget, feasible=needed <= budget,
                lower=lower_bound(needed, confidence), lower_at_budget=lower_bound(budget, confidence))


def render(result, confidence):
    needed, budget = result['needed'], result['budget']
    lines = [f'Smallest fixed sample for one case: {needed}/{needed} passes.',
             f"Its two-sided Wilson interval at {float(share(confidence, 'confidence')):.6g} confidence: "
             f"{float(result['lower']):.6f} to 1, width {float(1 - result['lower']):.6f}."]
    if result['feasible']:
        lines.append(f'The budget of {budget} is large enough.')
    else:
        lines.append(f"The budget of {budget} is too small: {budget}/{budget} gives {float(result['lower_at_budget']):.6f} "
                     f"to 1, width {float(1 - result['lower_at_budget']):.6f}.")
    lines.append('Sampling unit: one independent run of the agent on that case, with fresh state and fixed conditions.')
    lines.append('Optimistic planning bound, not a power guarantee. One failure widens the interval.')
    lines.append('Fix the number before the first trial. Do not stop early or add trials until the check passes.')
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--budget', type=int, required=True, help='trials of one case that you can pay for')
    parser.add_argument('--trial-kind', choices=('sampled', 'scripted'), required=True,
                        help='sampled: each trial is a new, independent run of the agent. scripted copies are refused')
    parser.add_argument('--min-lower', help='the lower bound of the interval must reach this pass rate, e.g. 0.95')
    parser.add_argument('--max-width', help='the interval may be this wide at most, e.g. 0.08')
    parser.add_argument('--confidence', default='0.95', help='two-sided confidence level (default: 0.95)')
    parser.add_argument('--k', type=int, default=1, help='only 1. pass^k estimates are refused')
    args = parser.parse_args(argv)
    try:
        result = plan(args.budget, trial_kind=args.trial_kind, min_lower=args.min_lower,
                      max_width=args.max_width, confidence=args.confidence, k=args.k)
    except ValueError as exc:
        parser.error(str(exc))
    print(render(result, args.confidence))
    return 0 if result['feasible'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
