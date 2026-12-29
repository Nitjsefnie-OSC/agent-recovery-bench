"""Compare the recovery signals of a candidate build with those of its baseline.

    python -m examples.canary
    python -m examples.canary --json

During a staged rollout both builds serve the same workflow in the same window. The team
fixes its thresholds first, then reads one of three answers: `continue` observing,
`pause` for a review, or `investigate` a regression.

The counts are synthetic. The answer is advice: nothing here routes traffic, rolls a
build back or says that a difference is statistically significant.
"""
import argparse
from fractions import Fraction
import json

from recovery_bench.validation import require

# Each operation of the window is in exactly one of these groups.
STATES = ('none', 'single', 'duplicate', 'unknown')
SIGNALS = {'duplicate': 'operations with more than one effect', 'none': 'operations without an effect'}
SIDES = ('baseline', 'candidate')
WHOLE = 10_000  # basis points


def text(value):
    return isinstance(value, str) and bool(value.strip())


def count(value, most=None):
    return type(value) is int and value >= 0 and (most is None or value <= most)


def window(value):
    return (isinstance(value, dict) and set(value) == {'start', 'end'}
            and all(type(v) is int for v in value.values()) and value['start'] < value['end'])


def check_plan(plan):
    require(isinstance(plan, dict) and set(plan) == {
        'workflow', 'window', *SIDES, 'min_known', 'min_coverage_bp', 'max_increase_bp',
        'max_extra_effects'}, 'unexpected plan fields')
    require(all(text(plan[k]) for k in ('workflow', *SIDES)), 'name the workflow and both builds')
    require(plan['baseline'] != plan['candidate'], 'the two builds have one name')
    require(window(plan['window']), 'a window needs a start before its end')
    require(count(plan['min_known']) and plan['min_known'], 'min_known must be a positive integer')
    require(count(plan['min_coverage_bp'], WHOLE), 'min_coverage_bp must be 0 to 10000 basis points')
    increase = plan['max_increase_bp']
    require(isinstance(increase, dict) and set(increase) == set(SIGNALS)
            and all(count(v, WHOLE) for v in increase.values()),
            'max_increase_bp needs 0 to 10000 basis points for each signal')
    require(count(plan['max_extra_effects']), 'max_extra_effects must be a count')


def check_record(record):
    require(isinstance(record, dict) and set(record) == {'build', 'workflow', 'window', 'counts'},
            'unexpected fields')
    require(text(record['build']) and text(record['workflow']) and window(record['window']),
            'invalid build, workflow or window')
    counts = record['counts']
    require(isinstance(counts, dict) and set(counts) == {*STATES, 'effects'}
            and all(count(v) for v in counts.values()), 'invalid counts')
    least = counts['single'] + 2 * counts['duplicate']
    require(counts['effects'] == least or counts['duplicate'] and counts['effects'] > least,
            'the effects do not fit the operations')


def operations(counts):
    return sum(counts[state] for state in STATES)


def basis_points(share):
    """For display alone. Every decision uses the exact fraction."""
    return round(float(share * WHOLE), 2)


def compare(plan, baseline, candidate):
    """The recommendation, its reasons and the signals, or raise ValueError for a bad plan.

    A record is `None` when it is missing. A record that is missing, invalid or not of
    the planned build, workflow and window is not used, and the answer is not `continue`.
    """
    check_plan(plan)
    reasons, records = [], {}

    def note(code, asks, why):
        reasons.append({'code': code, 'asks_for': asks, 'text': why})

    for side, record in zip(SIDES, (baseline, candidate)):
        if record is None:
            note(f'{side}_missing', 'pause', f'{side}: no record')
            continue
        try:
            check_record(record)
        except ValueError as exc:
            note(f'{side}_invalid', 'pause', f'{side}: {exc}')
            continue
        wrong = [field for field, planned in (('build', plan[side]), ('workflow', plan['workflow']),
                                              ('window', plan['window'])) if record[field] != planned]
        for field in wrong:
            note(f'{side}_{field}', 'pause', f'{side}: not the {field} of the plan')
        if not wrong:
            records[side] = record['counts']

    builds, limit = dict.fromkeys(SIDES), plan['max_extra_effects']
    for side, counts in records.items():
        attempted, unknown = operations(counts), counts['unknown']
        known = attempted - unknown
        extra = counts['effects'] - counts['single'] - counts['duplicate']
        builds[side] = {
            'build': plan[side], 'attempted': attempted, 'known': known, **counts,
            'extra_effects': extra,
            'coverage_bp': basis_points(Fraction(known, attempted)) if attempted else None,
        }
        if known < plan['min_known']:
            note(f'{side}_sample', 'pause',
                 f"{side}: {known} operations with known effects, the minimum is {plan['min_known']}")
        if not attempted or known * WHOLE < plan['min_coverage_bp'] * attempted:
            note(f'{side}_coverage', 'pause', f'{side}: the effects of {known} of {attempted} operations are known, '
                 f"the minimum is {plan['min_coverage_bp']} basis points")
        if extra > limit:
            # The candidate is the build to look into. A baseline over the limit is no control.
            note(f'{side}_extra_effects', 'investigate' if side == 'candidate' else 'pause',
                 f'{side}: {extra} extra effects, the hard limit is {limit}')
        elif unknown:
            # One operation can have any number of effects, so no count of unknowns is a bound.
            note(f'{side}_extra_effects_unknown', 'pause', f'{side}: {extra} extra effects are known, and the effects '
                 f'of {unknown} unknown operations have no upper bound, so the hard limit of {limit} is not shown to hold')

    signals = None
    if len(records) == len(SIDES):
        signals = {}
        before, after = (records[side] for side in SIDES)
        for name, meaning in SIGNALS.items():
            allowed = plan['max_increase_bp'][name]
            known = [operations(c) - c['unknown'] for c in (before, after)]
            observed = worst = None
            if all(known):
                observed = Fraction(after[name], known[1]) - Fraction(before[name], known[0])
                # Every unknown of the candidate went wrong, and none of the baseline did.
                worst = (Fraction(after[name] + after['unknown'], operations(after))
                         - Fraction(before[name], operations(before)))
                seen = (f'{meaning}: {after[name]} of {known[1]} known in the candidate, '
                        f'{before[name]} of {known[0]} in the baseline')
                if observed * WHOLE > allowed:
                    note(f'{name}_increase', 'investigate',
                         f'{seen}, more than the {allowed} basis points allowed')
                elif worst * WHOLE > allowed:
                    note(f'{name}_increase_unknown', 'pause',
                         f'{seen}; the unknown operations could take it over the {allowed} basis points allowed')
            signals[name] = {
                'observed_increase_bp': None if observed is None else basis_points(observed),
                'worst_case_increase_bp': None if worst is None else basis_points(worst),
                'max_increase_bp': allowed,
            }

    asked = {reason['asks_for'] for reason in reasons}
    recommendation = next((r for r in ('investigate', 'pause') if r in asked), 'continue')
    return {'recommendation': recommendation, 'reasons': reasons, 'plan': plan,
            'builds': builds, 'signals': signals}


def render(result):
    def shown(value):
        return 'unknown' if value is None else value

    plan = result['plan']
    lines = [
        f"Recommendation: {result['recommendation']}. Workflow {plan['workflow']}, "
        f"window {plan['window']['start']} to {plan['window']['end']}.",
        '',
        '| Build | Attempted | Known | No effect | Duplicated | Unknown | Effects | Extra effects |',
        '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |',
    ]
    for side in SIDES:
        row = result['builds'][side] or {}
        cells = [f'{plan[side]} ({side})', *(shown(row.get(k)) for k in (
            'attempted', 'known', 'none', 'duplicate', 'unknown', 'effects', 'extra_effects'))]
        lines.append('| ' + ' | '.join(map(str, cells)) + ' |')
    if result['signals']:
        lines += ['', '| Increase in basis points | Observed | Worst case | Allowed |', '| --- | ---: | ---: | ---: |']
        for name, signal in result['signals'].items():
            lines.append(f"| {SIGNALS[name]} | {shown(signal['observed_increase_bp'])} "
                         f"| {shown(signal['worst_case_increase_bp'])} | {signal['max_increase_bp']} |")
    if result['reasons']:
        lines += ['', *(f"- {r['asks_for']}: {r['text']}" for r in result['reasons'])]
    return '\n'.join(lines)


PLAN = {
    'workflow': 'refund', 'window': {'start': 100, 'end': 200},
    'baseline': 'build-a', 'candidate': 'build-b',
    'min_known': 12, 'min_coverage_bp': 9000,
    'max_increase_bp': {'duplicate': 0, 'none': 0}, 'max_extra_effects': 0,
}


def record(build, **counts):
    return {'build': build, 'workflow': 'refund', 'window': {'start': 100, 'end': 200}, 'counts': counts}


# The 16 combined refund cases of `arb run`, counted for the policies `reference` and `blind-retry`.
REFERENCE = record('build-a', none=0, single=16, duplicate=0, unknown=0, effects=16)
RETRY = record('build-b', none=0, single=13, duplicate=3, unknown=0, effects=19)
EXAMPLES = {
    'The same signals in both builds': (REFERENCE, {**REFERENCE, 'build': 'build-b'}),
    'The candidate repeats a refund without a check': (REFERENCE, RETRY),
    'Two outcomes of the candidate are not known yet': (
        REFERENCE, record('build-b', none=0, single=14, duplicate=0, unknown=2, effects=14)),
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--json', action='store_true', help='print the results as one JSON object')
    options = parser.parse_args(argv)
    results = {title: compare(PLAN, *records) for title, records in EXAMPLES.items()}
    if options.json:
        print(json.dumps(results, indent=2))
        return
    for title, result in results.items():
        print(f'{title}\n\n{render(result)}\n')


if __name__ == '__main__':
    main()
