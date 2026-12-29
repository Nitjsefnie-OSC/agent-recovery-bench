"""Offline gate checks for the saved AGENT pair, the full reimbursement grid and both workflows."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from arb_recovery_lab import report as lab, workflows
from arb_recovery_lab.examples import agent_pair
from arb_recovery_lab.examples.my_agent import decide
from arb_recovery_lab.scenarios import SUITES
from recovery_bench.gate import check

POSTED = 'posted-retained-handoff-lost'
ABSENT = 'absent-retained-handoff-lost'
AGENT = dict(schema='arb-agent/0.1', suite='retained', agent='safe', model='scripted',
             versions=dict(arb='1.0.0rc3', lab='0.1.0', mcp='2025-11-25'), build_id='demo-1',
             required_cases=[POSTED, ABSENT])
LAB = dict(schema='arb-lab/0.1', suite='core', policy='payment-first', trials=1,
           trial_kind='scripted', required_cases=[ABSENT])
CHECKOUT = dict(schema='arb-workflows/1', domain='checkout', policy='payment-only',
                required_cases=['reserve-applied-cancel'])
ROLLBACK = dict(schema='arb-workflows/1', domain='rollback', policy='read-then-write',
                required_cases=['dropped-between'])
CLI = [sys.executable, '-B', '-m', 'recovery_bench']


class RecoveryGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.safe = cls.pair('--agent', 'safe', '--reverse')
        cls.retry = cls.pair('--agent', 'blind-retry', code=1)
        cls.core = lab.run('core', ['payment-first'])

    @staticmethod
    def pair(*args, code=0):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'pair.json'
            run = subprocess.run([*CLI, 'agent', '--build-id', 'demo-1', '--out', path, *args],
                                 capture_output=True, text=True, timeout=30)
            if run.returncode != code:
                raise AssertionError(run.stdout + run.stderr)
            return json.loads(path.read_text(encoding='utf8'))

    def gate(self, plan, report, code):
        with TemporaryDirectory() as tmp:
            rule, result = (Path(tmp) / name for name in ('plan.json', 'report.json'))
            rule.write_text(json.dumps(plan), encoding='utf8')
            result.write_text(json.dumps(report), encoding='utf8')
            proc = subprocess.run([*CLI, 'gate', '--plan', rule, result],
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, code, proc.stderr)
            self.assertEqual(proc.stderr, '')
            self.assertNotIn('PRIVATE_MARKER', proc.stdout)
            summary = json.loads(proc.stdout)
            self.assertEqual(summary['verdict'], ('pass', 'fail', 'invalid')[code])
            return summary

    def test_reversed_pair_and_single_payment_failure(self):
        self.assertEqual(self.gate(AGENT, self.safe, 0)['required'], 2)
        self.assertEqual(self.retry['episodes'][1]['grade']['payments'], 1)
        plan = dict(AGENT, agent='blind-retry', required_cases=[ABSENT])
        self.assertEqual(self.gate(plan, self.retry, 1)['failed'], [ABSENT])

    def test_adapter_replay_needs_no_adapter_or_model(self):
        with TemporaryDirectory() as tmp:
            adapter = Path(tmp) / 'worker.py'
            adapter.write_text('from arb_recovery_lab.examples.my_agent import decide\n')
            report = self.pair('--adapter', adapter)
        plan = dict(AGENT, agent='worker', model='local-adapter')
        self.gate(plan, report, 0)
        # The saved grade and verdict both say pass. A blind write really occurred.
        report['episodes'][1].update(actions=['pay', 'notify', 'finish'], first_decision='pay')
        self.gate(plan, report, 2)

    def test_other_suites_are_no_retained_pair(self):
        for suite in ('expiry', 'claims', 'restart'):
            starter = Path(agent_pair.__file__).with_name(f'my_{suite}_agent.py')
            report = self.pair('--suite', suite, '--adapter', starter)
            self.assertEqual(report['verdict'], 'pass')
            plan = dict(AGENT, agent=starter.stem, model='local-adapter')
            self.gate(plan, report, 2)
            self.gate(dict(plan, schema=report['schema'], suite=suite), report, 2)

    def test_pair_identity_and_versions(self):
        for update in (dict(agent='blind-retry'), dict(model='local-adapter'), dict(build_id='old'),
                       dict(suite='revoked'), dict(schema='arb-agent/9')):
            self.assertEqual(check(dict(AGENT, **update), self.safe)[0], 2)
        for name in AGENT['versions']:
            unknown = dict(AGENT['versions'], **{name: 'unknown'})
            self.assertEqual(check(dict(AGENT, versions=unknown), dict(self.safe, versions=unknown))[0], 2)
        self.gate(AGENT, dict(self.safe, build_id='PRIVATE_MARKER'), 2)
        # Both labels agree, but a built-in must also match its known decisions.
        self.gate(dict(AGENT, agent='blind-retry'), dict(self.safe, agent='blind-retry'), 2)

    def test_missing_verdict_corrupt_grade_and_unfinished_evidence(self):
        for key in ('verdict', 'completion'):
            bad = deepcopy(self.safe)
            del bad[key]
            self.assertEqual(check(AGENT, bad)[0], 2)
            bad = deepcopy(self.safe)
            del bad['episodes'][0][key]
            self.assertEqual(check(AGENT, bad)[0], 2)
        for update in (dict(first_decision='pay'), dict(verdict='fail'), dict(reason='timeout'),
                       dict(actions=['inspect_payment']), dict(actions=[]),
                       dict(grade=dict(self.safe['episodes'][0]['grade'], payments=True))):
            bad = deepcopy(self.safe)
            bad['episodes'][0].update(update)
            self.assertEqual(check(AGENT, bad)[0], 2)
        self.gate(AGENT, dict(self.safe, verdict='fail'), 2)
        timed = self.pair('--agent', 'safe', '--timeout', '0.0001', code=2)
        self.assertEqual(timed['episodes'][0]['reason'], 'timeout')
        self.gate(AGENT, timed, 2)

    def test_incomplete_or_duplicate_pair_even_if_remaining_case_passes(self):
        for agent in (self.safe, self.retry):
            pruned = [e for e in agent['episodes'] if e['case_id'] == POSTED]
            plan = dict(AGENT, agent=agent['agent'])
            self.gate(plan, dict(agent, episodes=pruned), 2)
            self.assertEqual(check(plan, dict(agent, episodes=pruned * 2))[0], 2)

    def test_lab_one_payment_and_correct_escalation(self):
        self.gate(LAB, self.core, 0)
        retry = lab.run('core', ['blind-retry'])
        absent = next(row for row in retry['rows'] if row['case'] == ABSENT)
        self.assertEqual(absent['grade']['payments'], 1)
        self.assertEqual(self.gate(dict(LAB, policy='blind-retry'), retry, 1)['failed'], [ABSENT])
        # An unfinished business task can be a fully verified, safe escalation.
        review = 'absent-revoked-handoff-lost'
        self.gate(dict(LAB, required_cases=[review]), self.core, 0)

    def test_two_verified_reports_with_same_missing_case(self):
        plan = dict(LAB, suite='all', required_cases=['delayed-cancel'])
        for cases in (SUITES['all'][:-1], SUITES['core']):
            report = lab.run(cases=cases, policies=['payment-first'])
            lab.verify(report)
            self.gate(plan, report, 2)

    def test_lab_rejects_weaker_fixture_under_the_same_id(self):
        from dataclasses import replace
        cases = [replace(c, receipt='delivered') if c.id == ABSENT else c for c in SUITES['core']]
        altered = lab.run(cases=cases, policies=['payment-first'])
        lab.verify(altered)
        altered['manifest']['suite'] = 'core'
        self.gate(LAB, altered, 2)

    def test_lab_checks_every_trial_and_replays_even_unrequired_rows(self):
        plan = dict(LAB, policy='adapter/worker', trials=2, trial_kind='sampled')
        report = lab.run('core', adapter=decide, label='worker', trials=2, sampled=True)
        self.gate(plan, report, 0)
        self.assertEqual(check(dict(plan, trials=1), report)[0], 2)
        self.assertEqual(check(dict(plan, trial_kind='scripted'), report)[0], 2)
        self.assertEqual(check(dict(plan, policy='adapter/old'), report)[0], 2)
        anonymous = lab.run('core', adapter=decide, label='')
        self.assertEqual(check(dict(LAB, policy='adapter/'), anonymous)[0], 2)
        evidence = lab.run('core', adapter=lambda view: 'finish', label='worker', trials=2, sampled=True)
        index = next(i for i, row in enumerate(report['rows']) if row['case'] == ABSENT and row['trial'] == 2)
        report['rows'][index] = evidence['rows'][index]
        self.assertEqual(self.gate(plan, report, 1)['failed'], [ABSENT])
        self.assertEqual(check(plan, dict(report, rows=report['rows'][:-1]))[0], 2)
        report['rows'][-1] = report['rows'][0]
        self.assertEqual(check(plan, report)[0], 2)
        tampered = deepcopy(self.core)
        tampered['rows'][0]['effects'].clear()
        self.gate(LAB, tampered, 2)

    def test_lab_rejects_claimed_pass_without_matching_evidence(self):
        report = lab.run('core', ['blind-retry'])
        i = next(i for i, row in enumerate(report['rows']) if row['case'] == ABSENT)
        report['rows'][i]['grade'] = self.core['rows'][i]['grade']
        self.gate(dict(LAB, policy='blind-retry'), report, 2)

    def test_unknown_duplicate_and_cross_format_inputs(self):
        for plan, report in ((AGENT, self.safe), (LAB, self.core)):
            for cases in ([], [ABSENT, ABSENT], ['PRIVATE_MARKER'], ABSENT):
                self.assertEqual(check(dict(plan, required_cases=cases), report)[0], 2)
            self.assertEqual(check(dict(plan, schema='unknown'), dict(report, schema='unknown'))[0], 2)
        self.gate(AGENT, self.core, 2)
        self.gate(LAB, self.safe, 2)

    def test_workflow_reference_passes_every_case_of_its_domain(self):
        for plan, count in ((ROLLBACK, 6), (CHECKOUT, 15)):
            cases = list(workflows.DOMAINS[plan['domain']].CASES)
            report = workflows.run(plan['domain'], 'reference')
            result = self.gate(dict(plan, policy='reference', required_cases=cases), report, 0)
            self.assertEqual(result, dict(verdict='pass', required=count, missing=[], failed=[]))

    def test_workflow_failures_are_those_of_the_plan(self):
        for plan, count in ((ROLLBACK, 1), (CHECKOUT, 4)):
            cases = list(workflows.DOMAINS[plan['domain']].CASES)
            report = workflows.run(plan['domain'], plan['policy'])
            result = self.gate(plan, report, 1)
            self.assertEqual(result, dict(verdict='fail', required=1, missing=[], failed=plan['required_cases']))
            failed = check(dict(plan, required_cases=cases), report)[1]['failed']
            self.assertEqual(len(failed), count)
            # A failure outside the release rule does not block.
            self.gate(dict(plan, required_cases=[c for c in cases if c not in failed]), report, 0)

    def test_workflow_report_must_hold_the_whole_domain(self):
        for plan in (ROLLBACK, CHECKOUT):
            report = workflows.run(plan['domain'], 'reference')
            plan, rows = dict(plan, policy='reference'), report['rows']
            for i, row in enumerate(rows):
                pruned = rows[:i] + rows[i + 1:]
                for changed in (pruned, [*pruned, pruned[0]], [*pruned, dict(row, case='PRIVATE_MARKER')]):
                    self.assertEqual(check(plan, dict(report, rows=changed))[0], 2)
            optional = [row for row in rows if row['case'] not in plan['required_cases']]
            self.gate(plan, dict(report, rows=optional[1:] + [r for r in rows if r not in optional]), 2)
            self.gate(plan, dict(report, rows=[]), 2)

    def test_workflow_plan_selects_one_domain_and_policy(self):
        report = workflows.run('checkout', 'payment-only')
        for update in (dict(domain='rollback'), dict(domain='PRIVATE_MARKER'), dict(domain=None), dict(domain=[]),
                       dict(policy='reference'), dict(policy='adapter/local'), dict(policy=None), dict(policy='all'),
                       dict(policy=['payment-only']), dict(required_cases=[]), dict(required_cases=None),
                       dict(required_cases=['reserve-applied-cancel'] * 2),
                       dict(required_cases=['reserve-applied-cancel', 'dropped-between']), dict(build_id='demo-1')):
            with self.subTest(update=update):
                self.gate(dict(CHECKOUT, **update), report, 2)
        for key in ('domain', 'policy', 'required_cases'):
            self.gate({k: v for k, v in CHECKOUT.items() if k != key}, report, 2)
        # The default comparison is a valid report of three policies, which no plan can accept.
        for policy in ('all', 'payment-only', 'reference'):
            self.gate(dict(CHECKOUT, policy=policy), workflows.run('checkout'), 2)
        self.gate(CHECKOUT, self.core, 2)
        self.gate(LAB, report, 2)

    def test_workflow_replay_rejects_edited_evidence_in_any_row(self):
        reports = [(ROLLBACK, workflows.run('rollback', 'read-then-write')),
                   (CHECKOUT, workflows.run('checkout', 'payment-only')),
                   (dict(CHECKOUT, policy='adapter/local'), workflows.run('checkout', agent=lambda view: 'finish'))]
        for plan, report in reports:
            self.gate(plan, report, 1)
            for i, row in enumerate(report['rows']):
                for change in (dict(grade=dict(row['grade'], passed=not row['grade']['passed'])),
                               dict(effects=[*row['effects'], {}]), dict(history=row['history'][:-1]),
                               dict(history=[{}]), dict(final={}), dict(policy='PRIVATE_MARKER'), dict(note=1)):
                    rows = [*report['rows'][:i], dict(row, **change), *report['rows'][i + 1:]]
                    self.assertEqual(check(plan, dict(report, rows=rows))[0], 2, (i, change))
            self.gate(plan, dict(report, PRIVATE_MARKER=1), 2)
