"""Keep one pull request comment with the current release decision.

Without --publish, this prints the comment and needs no network. With it, the comment is
created or updated through the GitHub CLI, for a job that holds only saved evidence and a
token for pull requests. The gate decides the release. This only reports it.
"""
import argparse
from collections import namedtuple
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    # As in the action: the working directory and site packages are not trusted.
    sys.path.insert(0, str(ROOT))

from recovery_bench import gate
from recovery_bench.reporting import read
from recovery_bench.validation import require
from scripts.recovery_action import TITLES, failure_reasons, names

BOT = 'github-actions[bot]'
MARKER = re.compile(r'<!-- arb-release-check run=([1-9][0-9]{0,9}) attempt=([1-9][0-9]{0,9}) -->')
# number and attempt order the runs of one workflow. link is the page of that run.
Run = namedtuple('Run', 'number attempt revision link')


def literal(value):
    """Untrusted text for a code span, where Markdown, HTML, links and mentions stay inert."""
    text = ''.join(c if c.isprintable() and c != '`' else ' ' for c in str(value))
    return ' '.join(text.split())[:200] or 'unknown'


def assess(plan, candidate):
    """Check the saved report again: the gate's code and result, and each required failure with its reason."""
    code, result = gate.evaluate(plan, candidate)
    failed = result.get('failed', [])
    reasons = failure_reasons(read(plan), read(candidate)) if failed else {}
    return code, result, [(case, reasons[case]) for case in failed]


def render(code, result, blockers, run, repository):
    """The comment as Markdown: the same input gives the same bytes. No trace, path or label of a report."""
    require(type(run.number) is int and type(run.attempt) is int, 'the run needs a number and an attempt')
    marker = f'<!-- arb-release-check run={run.number} attempt={run.attempt} -->'
    require(MARKER.fullmatch(marker), 'the run needs a number and an attempt')
    require(re.fullmatch(r'[0-9a-f]{40}', run.revision), 'the revision must be a full commit hash')
    require(re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9._-]+', repository), 'expected owner/name')
    require(re.fullmatch(rf'https://github\.com/{re.escape(repository)}/actions/runs/[0-9]+(/attempts/[0-9]+)?', run.link),
            'the evidence must be a workflow run of this repository')
    lines = [marker, f'### ARB · {TITLES[code]}', f'Revision `{run.revision}`']
    missing = [literal(case) for case in result.get('missing', [])]
    if missing:
        lines.append('Missing required cases: ' + names(missing))
    if 'failed' in result:
        lines.append(f"Required: {result['required']}. Failed: {len(blockers)}.")
    else:
        lines.append('No case is verified. Check the plan and the evidence.')
    if blockers:
        lines.append('\n'.join(f'- `{literal(case)}` · `{literal(reason)}`' for case, reason in blockers[:5]))
    if len(blockers) > 5:
        lines.append(f'And {len(blockers) - 5} more failed.')
    lines.append(f'[Evidence: run {run.number}, attempt {run.attempt}]({run.link})')
    return '\n\n'.join(lines)


def order(body):
    """The run that a comment reports, or None when its first line is not the marker."""
    found = MARKER.fullmatch((body or '').partition('\n')[0].rstrip('\r'))
    return tuple(map(int, found.groups())) if found else None


def publish(client, body, run, head):
    """Create or update the one comment of the bot, and say which. An older run changes nothing."""
    if run.revision != head:
        return 'stale'
    mine = [comment for comment in client.comments()
            if comment['user'] and comment['user']['login'] == BOT and order(comment['body'])]
    # Which of two is current cannot be told, so neither is touched.
    require(len(mine) < 2, 'more than one release comment: delete all but one')
    if not mine:
        client.create(body)
        return 'created'
    if order(mine[0]['body']) > (run.number, run.attempt):
        return 'stale'
    if mine[0]['body'] == body:
        return 'unchanged'
    client.update(mine[0]['id'], body)
    return 'updated'


class GitHub:
    """The comments of one pull request, through the GitHub CLI and its GH_TOKEN."""

    def __init__(self, repository, pull):
        self.repository, self.pull = f'repos/{repository}', pull

    def call(self, path, *options, body=None):
        text = None if body is None else json.dumps({'body': body})
        done = subprocess.run(['gh', 'api', f'{self.repository}/{path}', *options], input=text,
                              capture_output=True, text=True, encoding='utf-8', timeout=60, check=True)
        return json.loads(done.stdout)

    def head(self):
        return self.call(f'pulls/{self.pull}')['head']['sha']

    def comments(self):
        pages = self.call(f'issues/{self.pull}/comments?per_page=100', '--paginate', '--slurp')
        return [comment for page in pages for comment in page]

    def create(self, body):
        self.call(f'issues/{self.pull}/comments', '--input', '-', body=body)

    def update(self, comment, body):
        self.call(f'issues/comments/{comment}', '--method', 'PATCH', '--input', '-', body=body)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--plan', required=True, help='team-owned JSON release plan')
    parser.add_argument('--candidate', required=True, help='the saved report of the run')
    parser.add_argument('--repository', required=True, help='owner/name')
    parser.add_argument('--revision', required=True, help='the head commit that the run checked')
    parser.add_argument('--run-id', required=True, type=int)
    parser.add_argument('--run-number', required=True, type=int)
    parser.add_argument('--run-attempt', required=True, type=int)
    parser.add_argument('--publish', type=int, metavar='PULL', help='post to this pull request')
    args = parser.parse_args()
    link = f'https://github.com/{args.repository}/actions/runs/{args.run_id}/attempts/{args.run_attempt}'
    run = Run(args.run_number, args.run_attempt, args.revision, link)
    try:
        body = render(*assess(args.plan, args.candidate), run, args.repository)
        if args.publish is None:
            print(body)
        else:
            client = GitHub(args.repository, args.publish)
            print('ARB comment ' + publish(client, body, run, client.head()))
    except ValueError as error:
        print(f'ARB comment refused: {error}', file=sys.stderr)
        return 2
    except (OSError, KeyError, TypeError, subprocess.SubprocessError):
        # The output of the CLI can hold private data.
        print('ARB comment failed: GitHub could not be read or written.', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
