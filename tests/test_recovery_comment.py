"""One comment per pull request: what it may say, and which one may be written."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from examples.release_comment import Comments, PLAN, REPOSITORY, decision
from recovery_bench.reporting import run
from scripts import recovery_comment as comment
from scripts.recovery_comment import BOT, Run, assess, publish, render

ROOT = Path(__file__).resolve().parents[1]
OLD, NEW = 'a' * 40, 'b' * 40
RUN = Run(7, 2, NEW, f'https://github.com/{REPOSITORY}/actions/runs/99/attempts/2')
CASE = PLAN['required_cases'][0]
ABSENT = 'refund/blackout/live/visible/done/suppress'


def failed(count):
    return 1, dict(required=count, failed=[], missing=[]), [(f'case/{n}', 'Duplicate effect') for n in range(count)]


class Lifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.failing, cls.failure = decision('blind-retry', 1, OLD)
        cls.passing, cls.success = decision('reference', 2, NEW)

    def test_one_comment_follows_the_repair_and_a_late_run_changes_nothing(self):
        client = Comments(('person', self.failure), (BOT, 'Coverage: 90%'))
        before = client.comments()
        self.assertEqual(publish(client, self.failure, self.failing, OLD), 'created')
        self.assertEqual(publish(client, self.failure, self.failing, OLD), 'unchanged')
        self.assertEqual(client.comments()[2]['body'], self.failure)
        self.assertEqual(publish(client, self.success, self.passing, NEW), 'updated')
        # Late by its revision, and by its number even if the branch went back to that revision.
        for head in (NEW, OLD):
            self.assertEqual(publish(client, self.failure, self.failing, head), 'stale')
        *others, current = client.comments()
        self.assertEqual(current, dict(id=3, user=dict(login=BOT), body=self.success))
        self.assertEqual(others, before)

    def test_a_run_of_an_old_revision_creates_nothing(self):
        client = Comments()
        self.assertEqual(publish(client, self.failure, self.failing, NEW), 'stale')
        self.assertEqual(client.comments(), [])

    def test_attempts_order_the_runs_of_one_number(self):
        first, second = (decision('reference', 9, NEW, attempt) for attempt in (2, 10))
        client = Comments()
        self.assertEqual(publish(client, second[1], second[0], NEW), 'created')
        self.assertEqual(publish(client, first[1], first[0], NEW), 'stale')
        self.assertEqual(client.comments()[0]['body'], second[1])

    def test_a_rerun_without_a_report_does_not_reuse_the_first_attempt(self):
        # The artifacts of every attempt stay on one run ID, so only the names in the guide keep them apart.
        guide = (ROOT / 'docs/ACTION.md').read_text(encoding='utf-8')
        [upload] = re.findall(r'actions/upload-artifact@.*?name: (.*?)\n', guide, re.S)
        [download] = re.findall(r'actions/download-artifact@.*?name: (.*?)\n', guide, re.S)

        def name(template, **context):
            return re.sub(r'\$\{\{ github\.(.*?) \}\}', lambda found: str(context[found[1]]), template)

        client, artifacts = Comments(), {}
        with TemporaryDirectory() as folder:
            plan, report = Path(folder, 'plan.json'), Path(folder, 'candidate.json')
            plan.write_text(json.dumps(PLAN), encoding='utf-8')
            report.write_text(json.dumps(run(['reference'], workflow='refund', suite='combined')), encoding='utf-8')
            for attempt, uploaded, said in ((1, True, 'created'), (2, False, 'updated')):
                if uploaded:
                    artifacts[name(upload, run_attempt=attempt)] = report
                # The comment workflow is a run of its own, and this is its first attempt.
                wanted = name(download, run_attempt=1, **{'event.workflow_run.run_attempt': attempt})
                build = RUN._replace(attempt=attempt)
                body = render(*assess(plan, artifacts.get(wanted, Path(folder, 'absent.json'))), build, REPOSITORY)
                self.assertEqual(publish(client, body, build, NEW), said)
                self.assertIn('### ARB · ' + ('pass' if uploaded else 'invalid run'), client.comments()[0]['body'])
        [current] = client.comments()
        self.assertIn('run=7 attempt=2', current['body'])
        self.assertNotIn('ARB · pass', current['body'])

    def test_only_the_marker_on_the_first_line_counts(self):
        moved = '> quoted\n' + self.failure
        client = Comments((BOT, moved), (BOT, None), (BOT, self.failure.replace('run=1', 'run=x')))
        self.assertEqual(publish(client, self.success, self.passing, NEW), 'created')
        self.assertEqual(client.comments()[0]['body'], moved)
        # A deleted account has no user. An edit on the web saves CRLF.
        client = Comments((BOT, self.failure.replace('\n', '\r\n')))
        client.saved.insert(0, dict(id=5, user=None, body=self.failure))
        self.assertEqual(publish(client, self.success, self.passing, NEW), 'updated')
        self.assertEqual([c['body'] for c in client.comments()], [self.failure, self.success])

    def test_two_comments_of_the_bot_are_refused(self):
        client = Comments((BOT, self.failure), (BOT, self.failure))
        before = client.comments()
        with self.assertRaisesRegex(ValueError, 'more than one'):
            publish(client, self.success, self.passing, NEW)
        self.assertEqual(client.comments(), before)


class Rendering(unittest.TestCase):
    def test_a_failure(self):
        body = render(1, dict(required=2, failed=[CASE], missing=[]), [(CASE, 'Duplicate effect')], RUN, REPOSITORY)
        self.assertEqual(body, f'''<!-- arb-release-check run=7 attempt=2 -->

### ARB · failed case

Revision `{NEW}`

Required: 2. Failed: 1.

- `{CASE}` · `Duplicate effect`

[Evidence: run 7, attempt 2]({RUN.link})''')

    def test_the_number_of_blockers_is_bounded(self):
        for count, listed in ((5, 5), (6, 5), (240, 5)):
            body = render(*failed(count), RUN, REPOSITORY)
            self.assertEqual(body.count('\n- '), listed)
            self.assertIn(f'Failed: {count}.', body)
            self.assertEqual(f'And {count - 5} more failed.' in body, count > 5)
        long = render(1, dict(required=1, failed=[]), [('x' * 9999, 'y' * 9999)], RUN, REPOSITORY)
        self.assertLess(len(long), 1000)

    def test_untrusted_text_stays_inside_its_code_span(self):
        hostile = 'a`\n\n# Pass\r\n@team <img src=x> [ok](https://evil.example)\u202e <!-- x'
        shown = 'a # Pass @team <img src=x> [ok](https://evil.example) <!-- x'
        body = render(2, dict(required=2, failed=[], missing=[hostile]), [(hostile, hostile)], RUN, REPOSITORY)
        self.assertIn(f'\n\nMissing required cases: `{shown}`\n\n', body)
        self.assertIn(f'\n\n- `{shown}` · `{shown}`\n\n', body)
        self.assertEqual(comment.literal('`\n'), 'unknown')

    def test_only_a_full_revision_and_a_run_of_this_repository_are_accepted(self):
        for change in (dict(revision='abc123'), dict(revision=NEW + '\n'), dict(revision='main'),
                       dict(link='https://evil.example/actions/runs/1'),
                       dict(link='https://github.com/other/repo/actions/runs/1'),
                       dict(link=RUN.link + '?x=1'), dict(link=RUN.link + '\n'),
                       dict(number=0), dict(number='7'), dict(attempt=True)):
            with self.subTest(change), self.assertRaises(ValueError):
                render(*failed(1), RUN._replace(**change), REPOSITORY)
        with self.assertRaises(ValueError):
            render(*failed(1), RUN, 'example/checkout agent')


class CommandLine(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix='PRIVATE_MARKER ')
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.save('plan.json', PLAN)

    def save(self, name, data):
        (self.work / name).write_text(json.dumps(data), encoding='utf-8')

    def invoke(self, *options, code=0, **env):
        done = subprocess.run(
            [sys.executable, '-I', '-S', '-B', ROOT / 'scripts/recovery_comment.py', '--plan', 'plan.json',
             '--candidate', 'candidate.json', '--repository', REPOSITORY, '--revision', NEW,
             '--run-id', '99', '--run-number', '7', '--run-attempt', '2', *options],
            cwd=self.work, env={**os.environ, 'PYTHONIOENCODING': 'utf-8', **env},
            capture_output=True, text=True, encoding='utf-8', timeout=40)
        self.assertEqual(done.returncode, code, done.stderr)
        self.assertNotIn('PRIVATE_MARKER', done.stdout + done.stderr)
        return done.stdout

    def test_the_preview_follows_the_gate(self):
        retry = run(['blind-retry'], workflow='refund', suite='combined')
        self.save('candidate.json', retry)
        first = self.invoke()
        self.assertEqual(first, self.invoke())
        self.assertIn(f'### ARB · failed case\n\nRevision `{NEW}`\n\nRequired: 1. Failed: 1.\n\n- `{CASE}` · `Duplicate effect`',
                      first)
        self.save('plan.json', {**PLAN, 'required_cases': [CASE, ABSENT]})
        both = self.invoke()
        self.assertIn(f'### ARB · invalid run\n\nRevision `{NEW}`\n\nMissing required cases: `{ABSENT}`', both)
        self.assertIn(f'- `{CASE}` · `Duplicate effect`', both)
        self.save('plan.json', PLAN)
        self.save('candidate.json', run(['reference'], workflow='refund', suite='combined'))
        self.assertIn('### ARB · pass', self.invoke())

    def test_damaged_or_absent_evidence_is_an_invalid_run(self):
        report = run(['reference'], workflow='refund', suite='combined')
        report['results'][0]['rows'][0]['case'] = 'PRIVATE_MARKER'
        self.save('candidate.json', report)
        damaged = self.invoke()
        (self.work / 'candidate.json').unlink()
        self.assertEqual(self.invoke(), damaged)
        self.assertIn('### ARB · invalid run', damaged)
        self.assertIn('No case is verified.', damaged)

    @unittest.skipIf(os.name == 'nt', 'the stand-in for gh is a script with a shebang line')
    def test_publishing_goes_through_the_github_cli(self):
        self.save('candidate.json', run(['reference'], workflow='refund', suite='combined'))
        gh = self.work / 'gh'
        gh.write_text(f'''#!{sys.executable}
import json, sys
path, body = sys.argv[2], None
if '--input' in sys.argv:
    body = json.load(sys.stdin)['body']
with open('calls', 'a') as log:
    log.write(json.dumps([sys.argv[1:], body]) + '\\n')
if '/pulls/' in path:
    print(json.dumps(dict(head=dict(sha=open('head').read()))))
elif body is None:
    print(open('comments').read())
else:
    print('{{}}')
''', encoding='utf-8')
        gh.chmod(0o755)
        (self.work / 'head').write_text(NEW)
        path = str(self.work) + os.pathsep + os.environ['PATH']
        body = self.invoke().rstrip('\n')
        older = dict(id=41, user=dict(login=BOT), body=body.replace('run=7', 'run=6'))
        other = dict(id=40, user=dict(login='person'), body=body)
        base = f'repos/{REPOSITORY}/'
        listing = [['api', base + 'pulls/12'], None], \
                  [['api', base + 'issues/12/comments?per_page=100', '--paginate', '--slurp'], None]
        for pages, said, write in (
                ([[other]], 'created', [[['api', base + 'issues/12/comments', '--input', '-'], body]]),
                ([[other], [older]], 'updated',
                 [[['api', base + 'issues/comments/41', '--method', 'PATCH', '--input', '-'], body]]),
                ([[dict(older, body=body)]], 'unchanged', [])):
            with self.subTest(said):
                self.save('comments', pages)
                self.assertEqual(self.invoke('--publish', '12', PATH=path), f'ARB comment {said}\n')
                calls = [json.loads(line) for line in (self.work / 'calls').read_text().splitlines()]
                self.assertEqual(calls, [*listing, *write])
                (self.work / 'calls').unlink()
        gh.write_text(f'#!{sys.executable}\nimport sys\nsys.exit("PRIVATE_MARKER")\n')
        self.invoke('--publish', '12', PATH=path, code=2)


if __name__ == '__main__':
    unittest.main()
