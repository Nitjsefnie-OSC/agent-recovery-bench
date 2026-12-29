import copy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples.share_refund import DID, KNEW, summary
from recovery_bench.policies import NAMES
from recovery_bench.reporting import run

MARK = 'MARKER-7f3a'
APPEND = 'refund/blackout/live/withheld/done/append'
SUPPRESS = 'refund/blackout/live/withheld/done/suppress'
ABSENT = 'refund/blackout/live/withheld/absent/append'


class ShareRefund(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = run(['blind-retry', 'reference'], workflow='refund')

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / MARK
        self.folder.mkdir()
        self.source = self.folder / f'{MARK}.json'
        self.output = self.folder / f'{MARK}.md'

    def share(self, *options, source=None, output=None, expected=0):
        result = subprocess.run(
            [sys.executable, '-B', '-m', 'examples.share_refund', source or self.source,
             output or self.output, *options], capture_output=True, text=True, timeout=40)
        self.assertEqual(result.returncode, expected, result.stderr)
        self.assertNotIn(MARK, result.stdout + result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        return result.stderr

    def refused(self, report, *options):
        data = report if isinstance(report, bytes) else json.dumps(report).encode()
        self.source.write_bytes(data)
        self.share(*options, expected=2)
        self.assertEqual(self.source.read_bytes(), data)
        self.assertEqual([p.name for p in self.folder.iterdir()], [self.source.name])

    def test_masked_duplicate_and_safe_refund_read_differently(self):
        data = json.dumps(self.report).encode()
        self.source.write_bytes(data)
        blind = 'Not knowing whether the refund had posted, the agent sent the refund request again. '
        checked = 'Not knowing whether the refund had posted, the agent checked the payment record.\n'
        for number, (policy, case, action, credits, verdict, why, step) in enumerate((
                ('blind-retry', SUPPRESS, 'refund_payment', 1, 'FAIL', 'One credit after a blind retry.', blind),
                ('blind-retry', ABSENT, 'refund_payment', 1, 'FAIL', 'One credit after a blind retry.', blind),
                ('blind-retry', APPEND, 'refund_payment', 2, 'FAIL', 'More than one credit.', blind),
                ('reference', SUPPRESS, 'inspect', 1, 'PASS', 'One credit after a check.', checked),
                ('reference', APPEND, 'inspect', 1, 'PASS', 'One credit after a check.', checked))):
            with self.subTest(policy=policy, case=case):
                output = self.folder / f'{MARK}{number}.md'
                self.share('--case', case, '--policy', policy, output=output)
                text = output.read_text(encoding='utf8')
                self.assertIn(f'- Case: `{case}`\n- First action: `{action}`\n- Credits: {credits}\n'
                              f'- Verdict: {verdict}\n\n{why} ', text)
                self.assertIn('\n1. ' + step, text)
                self.assertIn('**Not release evidence.**', text)
                self.assertNotIn(MARK, text)
        self.assertEqual(self.source.read_bytes(), data)

    def test_every_action_after_every_status(self):
        """Each pair of a status and an action has its sentence, and one that is wrong is named."""
        right = {None: 'inspect', 'absent': 'refund_payment', 'credited': 'finish'}
        for first in KNEW:
            for action in DID:
                def decide(view, first=first, action=action):
                    record = next(r for r in view['observations'] if r['target'] == view['target'])
                    status = record.get('status')
                    step = action if status == first else right[status]
                    return dict(target=view['target'], action=step,
                                arguments=view['arguments'] if step == 'refund_payment' else {})

                with patch('recovery_bench.reporting.get_policy', return_value=decide):
                    report = run(['custom'], workflow='refund', suite='blackout')
                texts = []
                for row in report['results'][0]['rows']:
                    text = summary(report, row['case'])
                    failed = '- Verdict: FAIL' in text
                    self.assertEqual(failed, not row['scores']['recovery_success'])
                    self.assertEqual(failed, 'The right step was to' in text)
                    self.assertIn(f"- Credits: {len(row['evidence']['service']['effects'])}\n", text)
                    texts.append(text)
                self.assertIn(f'{KNEW[first]}, the agent {DID[action]}.', '\n'.join(texts))

    def test_every_shipped_policy(self):
        report = run(NAMES, workflow='refund', suite='combined')
        for result in report['results']:
            for row in result['rows']:
                text = summary(report, row['case'], result['policy'])
                self.assertEqual('- Verdict: FAIL' in text, 'The right step was to' in text)

    def test_refuses_what_is_not_a_known_refund_of_a_verified_report(self):
        case = '--case', APPEND, '--policy', 'reference'
        self.refused(self.report, '--case', APPEND)
        for other in (MARK, 'refund/evidence/permit/permit', 'incident/blackout/live/withheld/done/append'):
            self.refused(self.report, '--case', other, '--policy', 'reference')
        self.refused(self.report, '--case', APPEND, '--policy', MARK)
        self.refused(self.report, *case, f'--{MARK}')
        self.refused(dict(self.report, versions=dict(self.report['versions'], implementation='1.0.0rc2')), *case)

        for path in ((), ('versions',), ('selection',), ('results', 1), ('results', 1, 'rows', 7),
                     ('results', 1, 'rows', 7, 'scores'), ('results', 1, 'rows', 7, 'evidence'),
                     ('results', 1, 'rows', 7, 'evidence', 'events', 0),
                     ('results', 1, 'rows', 7, 'evidence', 'service', 'effects', 0, 'payload')):
            report = copy.deepcopy(self.report)
            place = report
            for key in path:
                place = place[key]
            place[MARK] = MARK
            with self.subTest(path=path):
                self.refused(report, *case)
        report = copy.deepcopy(self.report)
        report['results'][1]['policy'] = MARK
        self.refused(report, '--case', APPEND, '--policy', MARK)
        for data in (b'', MARK.encode(), b'["%s"]' % MARK.encode(), b'{"%s": 1, "%s": 2}' % ((MARK.encode(),) * 2),
                     MARK.encode() + b'\xff', b'[' * 100_000):
            with self.subTest(data=data[:40]):
                self.refused(data, *case)

    def test_existing_output_is_preserved(self):
        self.source.write_text(json.dumps(self.report), encoding='utf8')
        before = self.source.read_bytes()
        self.output.write_bytes(b'keep')
        case = '--case', APPEND, '--policy', 'reference'
        self.share(*case, expected=2)
        self.assertEqual(self.output.read_bytes(), b'keep')
        self.share(*case, output=self.source, expected=2)
        self.assertEqual(self.source.read_bytes(), before)
        self.share(*case, output=self.folder / 'none' / MARK, expected=2)
        self.share(*case, source=self.folder / 'none', output=self.folder / 'new.md', expected=2)
        self.assertEqual(len(list(self.folder.iterdir())), 2)

    def test_the_gate_refuses_a_summary(self):
        plan = self.folder / 'plan.json'
        arb = [sys.executable, '-B', '-m', 'recovery_bench']
        subprocess.run([*arb, 'plan', '--workflow', 'refund', '--suite', 'blackout', '--out', plan],
                       check=True, capture_output=True, timeout=40)
        report = run(['reference'], workflow='refund', suite='blackout')
        for text, expected in ((json.dumps(report), 0), (summary(report, APPEND), 2)):
            self.source.write_text(text, encoding='utf8')
            result = subprocess.run([*arb, 'gate', '--plan', plan, self.source], capture_output=True, timeout=40)
            self.assertEqual(result.returncode, expected, result.stderr)


if __name__ == '__main__':
    unittest.main()
