import contextlib
import copy
import hashlib
import io
from itertools import permutations, product
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from examples.recovery_monitor import examples, main, monitor
from recovery_bench.reporting import run

GOOD = run(['reference'], workflow='refund', suite='blackout')
BAD = run(['blind-retry'], workflow='refund', suite='blackout')
OTHER_SUITE = run(['reference'], workflow='refund', suite='combined')
# A blind retry fails when the first reply was withheld (see test_policy_diff).
FAILED = sorted(row['case'] for row in BAD['results'][0]['rows'] if '/withheld/' in row['case'])


def one(number, report, **changes):
    """The run that window `number` expects, with changes."""
    return {'run_id': f'run-{number}', 'attempt': 1, 'revision': f'v{number}', 'started': number * 10,
            'report': report, **changes}


def observe(*windows, baseline=GOOD, accepted=(), extra=()):
    """Each window is the list of its runs. Window n is n*10 to n*10+10 and expects revision vn."""
    schedule = [{'start': n * 10, 'end': n * 10 + 10, 'revision': f'v{n}'} for n in range(1, len(windows) + 1)]
    plan = {'revision': 'v0', 'accepted_failures': list(accepted), 'schedule': schedule}
    return monitor(plan, baseline, [item for window in windows for item in window] + list(extra))


def gaps(number, report):
    """Every kind of window that is no evidence, by the reason that it gives."""
    return {
        'no run': [],
        'more than one run': [one(number, report), one(number, report, run_id='again')],
        'a later attempt': [one(number, report, attempt=2)],
        'another revision': [one(number, report, revision='v1')],
        'a run ID seen before': [one(number, report, run_id='run-1')],
        'a report that is missing, reused, damaged or of another suite': [one(number, None)],
    }


class RecoveryMonitorTests(unittest.TestCase):
    def test_the_examples_are_unchanged_regressed_and_repaired(self):
        found = [monitor(*example) for example in examples().values()]
        self.assertEqual([result['result'] for result in found], ['unchanged', 'regressed', 'repaired'])
        self.assertEqual(found[1]['open_regressions'], FAILED)
        self.assertEqual({change['window'] for change in found[1]['changes']}, {3})

    def test_every_gap_keeps_a_regression_open_and_is_never_healthy(self):
        for report in (GOOD, BAD):
            for reason, window in gaps(2, report).items():
                with self.subTest(reason=reason, policy=report['results'][0]['policy']):
                    after_failure = observe([one(1, BAD)], window)
                    self.assertEqual(after_failure['windows'][1]['gaps'], [reason])
                    self.assertEqual(after_failure['result'], 'regressed')
                    self.assertEqual(after_failure['open_regressions'], FAILED)
                    after_pass = observe([one(1, GOOD)], window)
                    self.assertEqual((after_pass['result'], after_pass['changes']), ('unknown', []))
                    shown = report is BAD and any(item['report'] for item in window)
                    self.assertEqual(after_pass['windows'][1]['failed_in_gap'], FAILED if shown else [])
                    repaired = observe([one(1, BAD)], window, [one(3, GOOD)])
                    self.assertEqual((repaired['result'], repaired['open_regressions']), ('unknown', []))
                    self.assertEqual({(c['change'], c['window'], c['gaps_between']) for c in repaired['changes']},
                                     {('regressed', 1, 0), ('repaired', 3, 1)})

    def test_every_short_history(self):
        kinds = {'good': lambda n: [one(n, GOOD)], 'bad': lambda n: [one(n, BAD)], 'gap': lambda n: []}
        for length in range(1, 4):
            for history in product(kinds, repeat=length):
                verified = [kind for kind in history if kind != 'gap']
                if verified and verified[-1] == 'bad':
                    wanted = 'regressed'
                elif 'gap' in history:
                    wanted = 'unknown'
                else:
                    wanted = 'repaired' if 'bad' in history else 'unchanged'
                found = observe(*(kinds[kind](n) for n, kind in enumerate(history, 1)))
                self.assertEqual(found['result'], wanted, history)
                turns = [(b, n) for n, (a, b) in enumerate(zip(['good', *verified], verified)) if a != b]
                self.assertEqual(len(found['changes']), len(turns) * len(FAILED), history)

    def test_a_change_names_where_it_shows_and_the_last_verified_window(self):
        found = observe([one(1, GOOD)], [], [], [one(4, BAD)])
        self.assertEqual(found['changes'], [
            {'case': case, 'change': 'regressed', 'window': 4, 'revision': 'v4',
             'last_verified': {'window': 1, 'revision': 'v1'}, 'gaps_between': 2} for case in FAILED])

    def test_other_reports_are_a_gap(self):
        damaged = copy.deepcopy(GOOD)
        damaged['results'][0]['rows'].pop()
        other_seed = run(['reference'], seed=43, workflow='refund', suite='blackout')
        for report in (OTHER_SUITE, other_seed, damaged, {}, [], 'text'):
            self.assertEqual(observe([one(1, report)])['result'], 'unknown')

    def test_a_run_outside_the_schedule_is_shown(self):
        found = observe([one(1, GOOD)], extra=[one(7, BAD)])
        self.assertEqual((found['result'], found['unscheduled_runs']), ('unknown', ['run-7']))

    def test_a_failing_baseline_has_to_be_accepted_by_case(self):
        for accepted in ([], FAILED[1:], [*FAILED, 'other'], [*FAILED, FAILED[0]]):
            with self.assertRaisesRegex(ValueError, 'accepted_failures'):
                observe([one(1, BAD)], baseline=BAD, accepted=accepted)
        kept = observe([one(1, BAD)], baseline=BAD, accepted=FAILED)
        self.assertEqual((kept['result'], kept['accepted_failures']), ('unchanged', FAILED))
        # Once repaired, the same failure is new again.
        again = observe([one(1, GOOD)], [one(2, BAD)], baseline=BAD, accepted=FAILED)
        self.assertEqual((again['result'], again['open_regressions'], again['accepted_failures']),
                         ('regressed', FAILED, []))

    def test_the_order_of_the_runs_changes_nothing(self):
        windows = [one(1, BAD)], [one(2, GOOD), one(2, BAD, run_id='run-1')], [one(3, GOOD)]
        runs = [item for window in windows for item in window]
        results = [observe([], [], [], extra=order) for order in permutations(runs)]
        self.assertTrue(all(result == results[0] for result in results))
        self.assertEqual(results[0], observe(*windows))

    def test_an_unusable_plan_is_refused(self):
        window = {'start': 1, 'end': 2, 'revision': 'v1'}
        good = {'revision': 'v0', 'accepted_failures': [], 'schedule': [window]}
        for changes in ({'schedule': []}, {'schedule': [window, window]}, {'schedule': [{**window, 'end': 1}]},
                        {'schedule': [{**window, 'note': 'x'}]}, {'revision': 'a b'}, {'more': 1}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                monitor({**good, **changes}, GOOD, [])
        for changes in ({'attempt': 0}, {'attempt': True}, {'started': '1'}, {'run_id': ''}, {'note': 1}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                monitor(good, GOOD, [one(1, GOOD, **changes)])


class MonitorFileTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        baseline = json.dumps(GOOD).encode()
        (self.folder / 'baseline.json').write_bytes(baseline)
        (self.folder / 'one.json').write_text(json.dumps(BAD))
        self.data = {
            'format': 'arb-monitor/1',
            'baseline': {'revision': 'v0', 'sha256': hashlib.sha256(baseline).hexdigest(),
                         'accepted_failures': [], 'report': 'baseline.json'},
            'schedule': [{'start': 10, 'end': 20, 'revision': 'v1'}, {'start': 20, 'end': 30, 'revision': 'v2'}],
            'runs': [one(1, 'one.json'), one(2, 'private-marker.json')],
        }

    def call(self, data, *options):
        path = self.folder / 'monitor.json'
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([str(path), *options])
        return code, out.getvalue(), err.getvalue()

    def test_reports_are_read_beside_the_file(self):
        code, out, err = self.call(self.data, '--json')
        found = json.loads(out)
        self.assertEqual((code, err, found['result'], found['open_regressions']), (0, '', 'regressed', FAILED))
        self.assertTrue(found['windows'][1]['gaps'])
        self.assertNotIn('private-marker', out)
        self.assertIn('Result: regressed.', self.call(self.data)[1])
        self.assertEqual({path.name for path in self.folder.iterdir()}, {'baseline.json', 'one.json', 'monitor.json'})

    def result(self, *reports):
        """What the file says of one run for each of these report files, listed in the opposite order."""
        self.data['schedule'] = [{'start': n * 10, 'end': n * 10 + 10, 'revision': f'v{n}'}
                                 for n in range(1, len(reports) + 1)]
        self.data['runs'] = [one(n, name) for n, name in enumerate(reports, 1)][::-1]
        return json.loads(self.call(self.data, '--json')[1])

    def test_a_reused_report_file_repairs_nothing(self):
        (self.folder / 'pass.json').write_text(json.dumps(GOOD))
        os.link(self.folder / 'baseline.json', self.folder / 'hard-link.json')
        names = ['baseline.json', './baseline.json', 'hard-link.json']
        with contextlib.suppress(OSError):  # Windows can refuse a symbolic link.
            (self.folder / 'link.json').symlink_to('baseline.json')
            names.append('link.json')
        for reports in [('one.json', name) for name in names] + [('pass.json', 'one.json', './pass.json')]:
            with self.subTest(reports=reports):
                found = self.result(*reports)
                self.assertEqual((found['result'], found['open_regressions']), ('regressed', FAILED))
                self.assertEqual(found['windows'][-1]['gaps'],
                                 ['a report that is missing, reused, damaged or of another suite'])
                self.assertEqual([row['gaps'] for row in found['windows'][:-1]], [[]] * (len(reports) - 1))

    def test_a_new_file_with_the_content_of_the_baseline_is_a_repair(self):
        (self.folder / 'two.json').write_bytes((self.folder / 'baseline.json').read_bytes())
        found = self.result('one.json', 'two.json')
        self.assertEqual((found['result'], found['open_regressions']), ('repaired', []))

    def test_another_baseline_than_the_approved_one_is_refused(self):
        (self.folder / 'baseline.json').write_text(json.dumps(BAD))
        code, out, err = self.call(self.data)
        self.assertEqual((code, out), (2, ''))
        self.assertIn('not the approved one', err)

    def test_a_refused_file_is_not_repeated(self):
        secret = 'private-marker'
        for data in (b'private-marker', b'\xffprivate-marker', b'[' * 5000, b'{"private-marker":1,"private-marker":2}',
                     [secret], {**self.data, secret: 1}, {**self.data, 'format': secret},
                     {**self.data, 'baseline': secret}, {**self.data, 'schedule': [secret]},
                     {**self.data, 'runs': [secret]},
                     {**self.data, 'runs': [one(1, 'one.json', revision=secret + '/')]},
                     {**self.data, 'baseline': {**self.data['baseline'], 'report': secret}},
                     {**self.data, 'baseline': {**self.data['baseline'], 'accepted_failures': [secret]}}):
            with self.subTest(data=str(data)[:60]):
                code, out, err = self.call(data)
                self.assertEqual((code, out), (2, ''))
                self.assertNotIn(secret, err)
                self.assertNotIn('Traceback', err)


if __name__ == '__main__':
    unittest.main()
