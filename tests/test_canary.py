import contextlib
import copy
import io
import json
import unittest

from examples.canary import EXAMPLES, PLAN, REFERENCE, RETRY, compare, main, operations, render
from recovery_bench.reporting import run

POLICIES = {'reference': REFERENCE, 'blind-retry': RETRY}


def build(name, **changes):
    """The healthy counts under the name of one build, with changes."""
    return {**copy.deepcopy(REFERENCE), 'build': name, **changes}


def counts(none=0, single=0, duplicate=0, unknown=0, effects=None):
    return {'none': none, 'single': single, 'duplicate': duplicate, 'unknown': unknown,
            'effects': single + 2 * duplicate if effects is None else effects}


def decide(before, after, **plan):
    """The result for two sets of counts of the planned workflow and window."""
    return compare({**PLAN, **plan}, build('build-a', counts=before), build('build-b', counts=after))


class CanaryTests(unittest.TestCase):
    def test_the_fixtures_are_the_counts_of_the_simulator(self):
        for policy, fixture in POLICIES.items():
            with self.subTest(policy=policy):
                scores = [row['scores'] for row in
                          run([policy], workflow='refund', suite='combined')['results'][0]['rows']]
                extra = [score['excess_operations'] for score in scores]
                single = sum(score['task_completion'] for score in scores)
                duplicate = sum(map(bool, extra))
                self.assertEqual(fixture['counts'], counts(
                    len(scores) - single - duplicate, single, duplicate,
                    effects=single + duplicate + sum(extra)))

    def test_unchanged_healthy_signals_continue(self):
        result = compare(PLAN, build('build-a'), build('build-b'))
        self.assertEqual((result['recommendation'], result['reasons']), ('continue', []))

    def test_each_regression_is_investigated(self):
        for after, name in ((counts(single=97, duplicate=3), 'duplicate'), (counts(none=3, single=97), 'none')):
            with self.subTest(signal=name):
                result = decide(counts(single=100), after, max_extra_effects=100)
                self.assertEqual(result['recommendation'], 'investigate')
                self.assertEqual([r['code'] for r in result['reasons']], [f'{name}_increase'])
                self.assertEqual(result['signals'][name]['observed_increase_bp'], 300)

    def test_the_tolerated_increase_itself_is_allowed(self):
        plan = dict(max_increase_bp={'duplicate': 200, 'none': 200}, max_extra_effects=100)
        for bad in ('duplicate', 'none'):
            for more, expected in ((2, 'continue'), (3, 'investigate')):
                with self.subTest(signal=bad, more=more):
                    before = counts(**{'single': 99, bad: 1})
                    after = counts(**{'single': 99 - more, bad: 1 + more})
                    self.assertEqual(decide(before, after, **plan)['recommendation'], expected)
        # 1/3 is no whole number of basis points: it is above 3333 and below 3334.
        for limit, expected in ((3333, 'investigate'), (3334, 'continue')):
            result = decide(counts(single=30), counts(single=20, duplicate=10), min_known=30, max_extra_effects=100,
                            max_increase_bp={'duplicate': limit, 'none': 0})
            self.assertEqual(result['recommendation'], expected)

    def test_the_hard_limit_holds_for_both_builds(self):
        bad = counts(single=98, duplicate=2)
        self.assertEqual(decide(bad, bad, max_extra_effects=2)['recommendation'], 'continue')
        both = decide(bad, bad, max_extra_effects=1)
        self.assertEqual(both['recommendation'], 'investigate')
        self.assertEqual([r['code'] for r in both['reasons']], ['baseline_extra_effects', 'candidate_extra_effects'])
        # A baseline over the limit is no control, though the candidate is better.
        self.assertEqual(decide(bad, counts(single=100), max_extra_effects=1)['recommendation'], 'pause')
        # One operation with many effects is one duplicate, but not one extra effect.
        many = counts(single=99, duplicate=1, effects=149)
        result = decide(many, many, max_extra_effects=48)
        self.assertEqual((result['recommendation'], result['builds']['candidate']['extra_effects']), ('investigate', 49))

    def test_an_unknown_operation_leaves_the_hard_limit_open(self):
        plan = dict(max_increase_bp={'duplicate': 10000, 'none': 10000})
        doubt = counts(single=99, unknown=1)
        for before, after, side in ((doubt, counts(single=100), 'baseline'), (counts(single=100), doubt, 'candidate')):
            result = decide(before, after, **plan)
            self.assertEqual(result['recommendation'], 'pause')
            self.assertEqual([r['code'] for r in result['reasons']], [f'{side}_extra_effects_unknown'])
            # One operation can stand for any number of effects, so a higher limit does not settle it.
            self.assertEqual(decide(before, after, max_extra_effects=1000, **plan)['recommendation'], 'pause')

    def test_an_operation_with_three_effects_passes_the_limit_once_it_is_known(self):
        plan = dict(max_extra_effects=1, max_increase_bp={'duplicate': 700, 'none': 700})
        unknown = counts(single=15, unknown=1)
        known = counts(single=15, duplicate=1, effects=18)
        healthy = REFERENCE['counts']
        for before, after, expected in (
                (healthy, unknown, ('pause', ['candidate_extra_effects_unknown'])),
                (healthy, known, ('investigate', ['candidate_extra_effects'])),
                (unknown, healthy, ('pause', ['baseline_extra_effects_unknown'])),
                (known, healthy, ('pause', ['baseline_extra_effects'])),
                # A confirmed violation of the candidate stays one beside an unknown operation.
                (healthy, {**known, 'unknown': 1}, ('investigate', ['candidate_extra_effects']))):
            with self.subTest(before=before, after=after):
                result = decide(before, after, **plan)
                codes = [r['code'] for r in result['reasons'] if 'extra_effects' in r['code']]
                self.assertEqual((result['recommendation'], codes), expected)

    def test_minimum_sample_and_coverage_can_be_met_exactly(self):
        plan = dict(min_known=90, min_coverage_bp=9000, max_extra_effects=11, max_increase_bp={'duplicate': 1000, 'none': 1000})
        enough, few = counts(single=90, unknown=10), counts(single=89, unknown=11)
        self.assertEqual([r['code'] for r in decide(enough, enough, **plan)['reasons']],
                         ['baseline_extra_effects_unknown', 'candidate_extra_effects_unknown'])
        self.assertEqual(decide(counts(single=90), counts(single=90), **plan)['recommendation'], 'continue')
        for before, after, name in ((few, counts(single=100), 'baseline'), (counts(single=100), few, 'candidate')):
            result = decide(before, after, **{**plan, 'max_increase_bp': {'duplicate': 10000, 'none': 10000}})
            self.assertEqual(result['recommendation'], 'pause')
            self.assertEqual([r['code'] for r in result['reasons']],
                             [f'{name}_sample', f'{name}_coverage', f'{name}_extra_effects_unknown'])

    def test_no_operation_at_all_is_no_healthy_window(self):
        result = decide(counts(), counts())
        self.assertEqual(result['recommendation'], 'pause')
        self.assertEqual([r['code'] for r in result['reasons']], [
            'baseline_sample', 'baseline_coverage', 'candidate_sample', 'candidate_coverage'])
        self.assertIsNone(result['builds']['candidate']['coverage_bp'])
        self.assertIsNone(result['signals']['duplicate']['observed_increase_bp'])
        self.assertIn('unknown', render(result))

    def test_an_unknown_never_leads_to_continue(self):
        rank = {'investigate': 0, 'pause': 1, 'continue': 2}
        plan = dict(min_known=1, min_coverage_bp=0, max_extra_effects=2,
                    max_increase_bp={'duplicate': 2500, 'none': 2500})
        cells = [counts(none, single, duplicate, unknown) for none in range(3) for single in range(4)
                 for duplicate in range(3) for unknown in range(3)]
        continued = 0
        for before in cells:
            for after in cells:
                found = decide(before, after, **plan)['recommendation']
                continued += found == 'continue'
                if before['unknown'] or after['unknown']:
                    self.assertNotEqual(found, 'continue', (before, after))
                for side in (0, 1):
                    pair = [before, after]
                    # One more unknown operation cannot make the answer better.
                    pair[side] = {**pair[side], 'unknown': pair[side]['unknown'] + 1}
                    self.assertLessEqual(rank[decide(*pair, **plan)['recommendation']], rank[found], (before, after, side))
                    # Losing a known outcome cannot lead to `continue`.
                    for state, effects in (('none', 0), ('single', 1), ('duplicate', 2)):
                        pair = [before, after]
                        if found != 'continue' and pair[side][state]:
                            pair[side] = {**pair[side], state: pair[side][state] - 1,
                                          'unknown': pair[side]['unknown'] + 1,
                                          'effects': pair[side]['effects'] - effects}
                            self.assertNotEqual(decide(*pair, **plan)['recommendation'], 'continue', (before, after, side))
        self.assertGreater(continued, 0)

    def test_another_workflow_or_window_or_build_cannot_be_compared(self):
        old = {'start': 0, 'end': 100}
        for changes, code in ((dict(workflow='booking'), 'workflow'), (dict(window=old), 'window'),
                              (dict(build='build-c'), 'build')):
            for side in ('baseline', 'candidate'):
                with self.subTest(changes=changes, side=side):
                    pair = {'baseline': build('build-a'), 'candidate': build('build-b')}
                    pair[side].update(changes)
                    result = compare(PLAN, **pair)
                    self.assertEqual(result['recommendation'], 'pause')
                    self.assertEqual([r['code'] for r in result['reasons']], [f'{side}_{code}'])
                    self.assertIsNone(result['signals'])
        # Two reports of one old window agree with each other and are still stale.
        stale = compare(PLAN, build('build-a', window=old), build('build-b', window=old))
        self.assertEqual(stale['recommendation'], 'pause')

    def test_a_missing_or_invalid_record_pauses_with_the_reason(self):
        good = REFERENCE['counts']
        broken = [None, [], {}, build('build-b', extra=1), build('build-b', counts=None)]
        broken += [build('build-b', counts={**good, key: value}) for key in good for value in (-1, 1.0, True, None, '1')]
        broken += [build('build-b', counts={k: v for k, v in good.items() if k != 'unknown'}),
                   build('build-b', counts={**good, 'effects': good['effects'] + 1}),
                   build('build-b', counts=counts(single=16, duplicate=1, effects=17)),
                   build('build-b', window={'start': 5, 'end': 5}), build('build-b', window=None)]
        for record in broken:
            for side in ('baseline', 'candidate'):
                with self.subTest(record=record, side=side):
                    pair = {'baseline': build('build-a'), 'candidate': build('build-b'), side: record}
                    result = compare(PLAN, **pair)
                    code = 'missing' if record is None else 'invalid'
                    self.assertEqual((result['recommendation'], result['signals']), ('pause', None))
                    self.assertEqual([r['code'] for r in result['reasons']], [f'{side}_{code}'])
                    self.assertIsNone(result['builds'][side])
                    json.dumps(result, allow_nan=False)
                    render(result)

    def test_a_plan_without_a_usable_threshold_is_refused(self):
        for changes in (dict(min_known=0), dict(min_known=True), dict(min_coverage_bp=10001), dict(min_coverage_bp=None),
                        dict(max_extra_effects=-1), dict(max_increase_bp={'duplicate': 0}), dict(candidate='build-a'),
                        dict(max_increase_bp={'duplicate': 0.5, 'none': 0}), dict(window={'start': 9, 'end': 1}),
                        dict(workflow=''), dict(more=1)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                compare({**PLAN, **changes}, build('build-a'), build('build-b'))
        with self.assertRaises(ValueError):
            compare({k: v for k, v in PLAN.items() if k != 'min_known'}, build('build-a'), build('build-b'))

    def test_the_inputs_stay_as_they_are(self):
        given = PLAN, build('build-a'), build('build-b')
        kept = copy.deepcopy(given)
        compare(*given)
        self.assertEqual(given, kept)

    def test_the_summary_and_the_json_say_the_same(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(['--json'])
        results = json.loads(out.getvalue())
        self.assertEqual([r['recommendation'] for r in results.values()], ['continue', 'investigate', 'pause'])
        self.assertEqual(list(results), list(EXAMPLES))
        summary = io.StringIO()
        with contextlib.redirect_stdout(summary):
            main([])
        for title, result in results.items():
            self.assertIn(f'{title}\n\n{render(result)}\n', summary.getvalue())
            self.assertIn(f"Recommendation: {result['recommendation']}", render(result))
            for reason in result['reasons']:
                self.assertIn(reason['text'], render(result))
        self.assertEqual(operations(REFERENCE['counts']), 16)


if __name__ == '__main__':
    unittest.main()
