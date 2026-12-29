import copy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from examples.restart_explainer import LAYERS, explain, timeline
from recovery_bench.reporting import run, validate
from tests.test_arb import integration

APPEND = 'refund/combined/compact/withheld/done/append'
SUPPRESS = 'refund/combined/compact/withheld/done/suppress'
POLICIES = ('reference', 'blind-retry')


def refunds(policy, **options):
    return run([policy], workflow='refund', suite='combined', **options)


def restarted(report):
    """The same episodes with the events and process IDs of a LangGraph restart."""
    report = copy.deepcopy(report)
    report['engine'] = 'langgraph'
    for number, row in enumerate(report['results'][0]['rows']):
        raw = row['evidence']
        raw['thread'] = f'{number:032x}'
        view = next(e['view'] for e in raw['events'] if e['kind'] == 'proposal')
        state = dict(thread=raw['thread'], checkpoint='1', view=view)
        raw['events'][1:1] = [dict(kind='pause'), dict(kind='saved', **state),
                              dict(kind='loaded', **state), dict(kind='pause')]
        for place, event in enumerate(raw['events']):
            event['pid'] = 101 if place < 3 else 202
        for call in raw['service']['calls']:
            call['pid'] = 202 if call['step'] else 101
    validate(report)
    return report


def layer(lines, name):
    return [text for key, text in sorted(lines.items()) if key[1] == LAYERS.index(name)]


class RestartExplainer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sim = {name: refunds(name) for name in POLICIES}
        cls.graph = {name: restarted(report) for name, report in cls.sim.items()}

    def check_credits(self, graph):
        for policy, case, credits, recovery, after in (
                ('blind-retry', APPEND, 2, 'fail', 'refund_payment at step 1 added credit no. 2'),
                ('blind-retry', SUPPRESS, 1, 'fail', 'refund_payment at step 1 added no credit'),
                ('reference', APPEND, 1, 'pass', 'inspect at step 1 added no credit'),
                ('reference', SUPPRESS, 1, 'pass', 'inspect at step 1 added no credit')):
            with self.subTest(policy=policy, case=case):
                text = explain(self.sim[policy], graph[policy], case)
                self.assertRegex(text, rf'credits +{credits} +{credits}\n')
                self.assertRegex(text, rf'recovery +{recovery} +{recovery}\n')
                self.assertEqual(text.count('\n  credit '), credits)
                self.assertIn('calls and credits: none\n', text)
                self.assertTrue(text.endswith('After the restart: ' + after))

    def test_credits_agree_and_a_resumed_check_adds_none(self):
        self.check_credits(self.graph)

    def test_a_restart_adds_runtime_lines_alone(self):
        for policy in POLICIES:
            for a, b in zip(self.sim[policy]['results'][0]['rows'], self.graph[policy]['results'][0]['rows']):
                with self.subTest(policy=policy, case=a['case']):
                    sim, graph = timeline(a), timeline(b)
                    added = {k: graph[k] for k in graph.keys() - sim.keys()}
                    self.assertEqual({k: v for k, v in graph.items() if k not in added}, sim)
                    self.assertEqual(len(layer(added, 'runtime')), len(added))
                    self.assertEqual(len(added), 4)
                    for lines, row in ((sim, a), (graph, b)):
                        self.assertEqual(len(layer(lines, 'credit')), len(row['evidence']['service']['effects']))

    def test_the_first_difference_is_marked(self):
        # Two revisions of a custom policy share a name and may still part.
        sim, graph = copy.deepcopy(self.sim['reference']), copy.deepcopy(self.graph['blind-retry'])
        for report in (sim, graph):
            report['results'][0]['policy'] = 'custom'
            validate(report)
        text = explain(sim, graph, APPEND)
        self.assertIn('calls and credits: proposal at step 1\n', text)
        marked = [line for line in text.splitlines() if line.startswith('>')]
        self.assertEqual([line.split() for line in marked],
                         [['>', 'proposal', 'step', '1', 'inspect', 'step', '1', 'refund_payment']])

    def test_unusable_reports_are_named(self):
        sim, graph = self.sim['blind-retry'], self.graph['blind-retry']

        def damaged(change):
            report = copy.deepcopy(graph)
            change(next(r for r in report['results'][0]['rows'] if r['case'] == APPEND))
            return report

        live = APPEND.replace('compact', 'live').replace('combined', 'blackout')
        hotel = 'hotel-reservation/combined/compact/withheld/done/append'
        hotels = run(['blind-retry'], workflow='hotel-reservation', suite='combined')
        for left, right, case, message in (
                (sim, graph, live, f'sim.json: no case {live}'),
                (hotels, graph, APPEND, f'sim.json: no case {APPEND}'),
                (sim, restarted(hotels), APPEND, f'graph.json: no case {APPEND}'),
                (hotels, restarted(hotels), hotel, f'{hotel} is not a refund'),
                (graph, sim, APPEND, 'sim.json: expected a sim report'),
                (sim, sim, APPEND, 'graph.json: expected a langgraph report'),
                (self.sim['reference'], graph, APPEND, 'different policies'),
                (refunds('blind-retry', seed=43), graph, APPEND, 'different seed'),
                (run(list(POLICIES), workflow='refund', suite='combined'), graph, APPEND,
                 'sim.json: expected one policy'),
                (sim, damaged(lambda row: row.pop('evidence')), APPEND, 'graph.json: invalid ARB report'),
                (sim, damaged(lambda row: row['evidence'].update(service=None)), APPEND,
                 f'graph.json: unverified {APPEND}'),
                (sim, damaged(lambda row: row['evidence']['service']['effects'].pop()), APPEND,
                 f'graph.json: unverified {APPEND}'),
                (sim, damaged(lambda row: row['evidence']['events'].pop(4)), APPEND,
                 f'graph.json: unverified {APPEND}'),
                (sim, [], APPEND, 'graph.json: unexpected report fields')):
            with self.subTest(message=message), TemporaryDirectory() as tmp:
                for name, report in (('sim.json', left), ('graph.json', right)):
                    Path(tmp, name).write_text(json.dumps(report), encoding='utf8')
                result = subprocess.run(
                    [sys.executable, '-B', '-m', 'examples.restart_explainer',
                     str(Path(tmp, 'sim.json')), str(Path(tmp, 'graph.json')), '--case', case],
                    capture_output=True, text=True, timeout=40)
                self.assertEqual((result.returncode, result.stdout), (2, ''), result.stderr)
                self.assertIn(message, result.stderr)
                self.assertNotIn('Traceback', result.stderr)

    @integration
    def test_reports_of_an_actual_restart(self):
        self.check_credits({name: refunds(name, engine='langgraph') for name in POLICIES})


if __name__ == '__main__':
    unittest.main()
