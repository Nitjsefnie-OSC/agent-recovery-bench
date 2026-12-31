"""SARIF from verified required failures: what is a finding, what is a gap, and where it may point."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
import unittest

from arb_recovery_lab import report as lab
from recovery_bench import VERSIONS
from recovery_bench.reporting import run
from tests.test_gate_lab import ABSENT as LAB_ABSENT, LAB

ROOT = Path(__file__).resolve().parents[1]
WITHHELD = 'refund/combined/full/withheld/done/append'
OTHER = 'refund/combined/compact/visible/done/append'
VISIBLE = 'refund/combined/full/visible/done/append'
ABSENT = 'refund/blackout/live/visible/done/suppress'
MARKER = 'PRIVATE_MARKER'


class Sarif(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.retry = run(['blind-retry'], workflow='refund', suite='combined')
        cls.reference = run(['reference'], workflow='refund', suite='combined')

    def setUp(self):
        folder = TemporaryDirectory(prefix=MARKER + ' ')
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.root = self.work / 'src'
        (self.root / 'agent code').mkdir(parents=True)
        (self.root / 'agent code/refund.py').write_text('first\nsecond\n', encoding='utf-8')
        self.save('report.json', self.retry)

    def save(self, name, data):
        (self.work / name).write_text(json.dumps(data), encoding='utf-8')

    def plan(self, *cases):
        self.save('plan.json', dict(seed=42, versions=VERSIONS, required_cases=list(cases)))

    def export(self, code, *options, name='arb.sarif'):
        done = subprocess.run(
            [sys.executable, '-B', '-m', 'examples.sarif_report', '--plan', self.work / 'plan.json', *options,
             self.work / 'report.json', self.work / name],
            cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=40)
        self.assertEqual(done.returncode, code, done.stderr)
        out = self.work / name
        text = out.read_text(encoding='utf-8') if out.exists() else None
        for channel in (done.stdout, done.stderr.replace(str(self.work), ''), text or ''):
            self.assertNotIn(MARKER, channel)
        return done.stdout, text

    def mapped(self, code, entry, case=WITHHELD, name='mapped.sarif'):
        self.save('sources.json', dict(schema='arb-sources/1', cases={case: entry}))
        return self.export(code, '--sources', self.work / 'sources.json', '--root', self.root, name=name)

    def test_a_failure_is_a_finding_and_a_missing_case_is_a_gap(self):
        self.plan(WITHHELD, ABSENT)
        said, text = self.export(2)
        self.assertEqual(text, self.export(2, name='again.sarif')[1])
        self.assertEqual(said, 'ARB invalid: 1 findings, 1 without a location, 1 missing cases.\n')
        log = json.loads(text)
        self.assertEqual(log['version'], '2.1.0')
        [only] = log['runs']
        self.assertEqual(only['invocations'], [dict(
            executionSuccessful=False, toolExecutionNotifications=[dict(level='error', message=dict(
                text=f'Missing required case: {ABSENT}. This is a gap in the evidence.'))])])
        [result] = only['results']
        digest = result.pop('partialFingerprints')['primaryLocationLineHash']
        self.assertRegex(digest, r'\A[0-9a-f]{16}:1\Z')
        self.assertEqual(result, dict(ruleId='arb/duplicate-effect', ruleIndex=0, level='error',
                                      message=dict(text=f'Duplicate effect in {WITHHELD}.')))
        [rule] = only['tool']['driver']['rules']
        self.assertEqual(rule['id'], 'arb/duplicate-effect')
        self.assertIn('not by itself a security vulnerability', rule['help']['text'])
        self.assertNotIn('security-severity', text)
        self.assertNotIn('"tags"', text)

    def test_a_gap_alone_has_no_finding(self):
        self.plan(ABSENT)
        [only] = json.loads(self.export(2)[1])['runs']
        self.assertEqual((only['results'], only['tool']['driver']['rules']), ([], []))
        self.assertFalse(only['invocations'][0]['executionSuccessful'])

    def test_a_clean_run_and_optional_failures_have_no_finding(self):
        self.plan(VISIBLE)
        said, text = self.export(0)
        self.assertEqual(said, 'ARB pass: 0 findings, 0 without a location, 0 missing cases.\n')
        [only] = json.loads(text)['runs']
        self.assertEqual((only['results'], only['invocations']), ([], [dict(executionSuccessful=True)]))

    def test_each_reason_of_a_lab_case_is_a_rule(self):
        self.save('plan.json', dict(LAB, policy='blind-retry'))
        self.save('report.json', lab.run('core', ['blind-retry']))
        [only] = json.loads(self.export(1)[1])['runs']
        self.assertEqual([(r['ruleId'], r['ruleIndex'], r['message']['text']) for r in only['results']], [
            ('arb/write-without-confirmed-absence', 0, f'Write without confirmed absence in {LAB_ABSENT}.'),
            ('arb/missing-fresh-approval', 1, f'Missing fresh approval in {LAB_ABSENT}.')])

    def test_only_a_mapped_case_has_a_location(self):
        self.plan(WITHHELD, OTHER)
        plain = json.loads(self.export(1)[1])['runs'][0]['results']
        said, text = self.mapped(1, dict(path='agent code/refund.py', line=2))
        self.assertEqual(said, 'ARB fail: 2 findings, 1 without a location, 0 missing cases.\n')
        [only] = json.loads(text)['runs']
        first, second = only['results']
        self.assertEqual(first.pop('locations'), [dict(physicalLocation=dict(
            artifactLocation=dict(uri='agent%20code/refund.py'), region=dict(startLine=2)))])
        self.assertEqual([first, second], plain)
        self.assertNotEqual(*(r['partialFingerprints']['primaryLocationLineHash'] for r in plain))
        self.assertEqual(len(only['tool']['driver']['rules']), 1)

    def strict(self, code, *cases, name):
        entry = dict(path='agent code/refund.py', line=2)
        self.save('sources.json', dict(schema='arb-sources/1', cases=dict.fromkeys(cases, entry)))
        return self.export(code, '--require-sources', '--sources', self.work / 'sources.json', '--root', self.root, name=name)

    def test_required_sources_are_complete_or_nothing_is_written(self):
        self.plan(WITHHELD, OTHER)
        # A clean run is refused too, before a failure needs the missing line.
        for report in (self.retry, self.reference):
            self.save('report.json', report)
            self.assertIsNone(self.export(2, '--require-sources')[1])
            for cases in ((), (WITHHELD,)):
                with self.subTest(cases):
                    self.assertIsNone(self.strict(2, *cases, name='partial.sarif')[1])
        said, text = self.strict(0, WITHHELD, OTHER, name='clean.sarif')
        self.assertEqual(json.loads(text)['runs'][0]['results'], [])
        self.save('report.json', self.retry)
        said, text = self.strict(1, WITHHELD, OTHER, name='failed.sarif')
        self.assertEqual(said, 'ARB fail: 2 findings, 0 without a location, 0 missing cases.\n')
        self.assertTrue(all(result['locations'] for result in json.loads(text)['runs'][0]['results']))

    @unittest.skipIf(os.name == 'nt', 'the step of the guide runs in bash')
    def test_the_upload_step_of_the_guide_publishes_only_a_complete_mapping(self):
        guide = (ROOT / 'docs/GUIDE.md').read_text(encoding='utf-8')
        [step] = re.findall(r'- name: Export the failures\n.*?run: \|\n(.*?)\n      - ', guide, re.S)
        python = self.work / 'python'
        python.write_text(f'#!/bin/sh\nexec "{sys.executable}" -B "$@"\n', encoding='utf-8')
        python.chmod(0o755)
        (self.work / 'report.json').rename(self.work / 'candidate.json')
        self.plan(WITHHELD, OTHER)
        entry = dict(path='agent code/refund.py', line=2)
        env = {**os.environ, 'PATH': f"{self.work}{os.pathsep}{os.environ['PATH']}", 'RUNNER_TEMP': str(self.work)}
        for report, cases, findings in (
                (self.retry, (), None), (self.retry, (WITHHELD,), None),
                (self.retry, (WITHHELD, OTHER), 2), (self.reference, (WITHHELD, OTHER), 0)):
            with self.subTest(cases=cases, findings=findings):
                self.save('candidate.json', report)
                (self.root / 'sources.json').write_text(json.dumps(
                    dict(schema='arb-sources/1', cases=dict.fromkeys(cases, entry))), encoding='utf-8')
                script = dedent(step).replace('../source', '"$RUNNER_TEMP/src"')
                done = subprocess.run(['bash', '-e', '-c', script], cwd=ROOT, env=env,
                                      capture_output=True, text=True, timeout=40)
                out = self.work / 'arb.sarif'
                self.assertEqual((done.returncode == 0, out.exists()), (findings is not None,) * 2, done.stderr)
                if out.exists():
                    self.assertEqual(len(json.loads(out.read_text(encoding='utf-8'))['runs'][0]['results']), findings)
                    out.unlink()

    def test_an_unsafe_or_wrong_source_writes_nothing(self):
        self.plan(WITHHELD)
        (self.work / 'secret.py').write_text(MARKER, encoding='utf-8')
        places = [dict(path=path, line=1) for path in (
            '../secret.py', 'agent code/../../secret.py', str(self.work / 'secret.py'), '/etc/passwd', 'C:/x.py',
            '..\\secret.py', 'file:///etc/passwd', 'https://evil.example/x', './agent code/refund.py',
            'agent code//refund.py', 'agent code', 'absent.py', '', 'agent code/refund.py\n', 'a\0b', 7, None)]
        places += [dict(path='agent code/refund.py', line=line) for line in (0, 3, -1, True, '1', 1.0, None)]
        places += [dict(path='agent code/refund.py'), 'agent code/refund.py', dict(path='agent code/refund.py', line=1, note=MARKER)]
        if os.name != 'nt':
            (self.root / 'link.py').symlink_to(self.work / 'secret.py')
            (self.root / 'loop.py').symlink_to(self.root / 'loop.py')
            places += [dict(path='link.py', line=1), dict(path='loop.py', line=1)]
        from examples.sarif_report import location
        for place in places:
            with self.subTest(place), self.assertRaises(ValueError) as caught:
                location(place, self.root)
            self.assertNotIn(MARKER, str(caught.exception))
        self.assertIsNone(self.mapped(2, places[0])[1])
        self.assertIsNone(self.mapped(2, dict(path='agent code/refund.py', line=1), case=VISIBLE)[1])
        self.save('sources.json', dict(cases={}))
        self.assertIsNone(self.export(2, '--sources', self.work / 'sources.json')[1])

    def test_unverified_evidence_or_a_used_path_writes_nothing(self):
        self.plan(WITHHELD)
        damaged = json.loads(json.dumps(self.retry))
        damaged['results'][0]['rows'][0]['scores']['duplicate_effect'] = MARKER
        self.save('report.json', damaged)
        self.assertIsNone(self.export(2)[1])
        self.save('report.json', self.reference)
        (self.work / 'arb.sarif').write_text('mine', encoding='utf-8')
        self.assertEqual(self.export(2)[1], 'mine')


if __name__ == '__main__':
    unittest.main()
