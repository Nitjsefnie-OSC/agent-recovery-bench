"""Follow the one release comment of a pull request through a failure and its repair, offline.

    python -m examples.release_comment

The reports are synthetic, and a list stands in for GitHub.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from recovery_bench import VERSIONS
from recovery_bench.reporting import run
from scripts.recovery_comment import BOT, Run, assess, publish, render

REPOSITORY = 'example/checkout-agent'
PLAN = dict(seed=42, versions=VERSIONS, required_cases=['refund/combined/full/withheld/done/append'])


class Comments:
    """The three calls that `publish` makes, on comments in memory."""

    def __init__(self, *existing):
        self.saved = [dict(id=number, user=dict(login=login), body=body)
                      for number, (login, body) in enumerate(existing, 1)]

    def comments(self):
        return [dict(comment) for comment in self.saved]

    def create(self, body):
        self.saved.append(dict(id=len(self.saved) + 1, user=dict(login=BOT), body=body))

    def update(self, number, body):
        next(comment for comment in self.saved if comment['id'] == number)['body'] = body


def decision(policy, number, revision, attempt=1):
    """The run and the comment of one build whose agent follows `policy`."""
    link = f'https://github.com/{REPOSITORY}/actions/runs/{7000 + number}/attempts/{attempt}'
    build = Run(number, attempt, revision, link)
    with TemporaryDirectory() as folder:
        plan, candidate = Path(folder, 'plan.json'), Path(folder, 'candidate.json')
        plan.write_text(json.dumps(PLAN), encoding='utf-8')
        candidate.write_text(json.dumps(run([policy], workflow='refund', suite='combined')), encoding='utf-8')
        return build, render(*assess(plan, candidate), build, REPOSITORY)


def main():
    unsafe, repaired = 'a' * 40, 'b' * 40
    failing, failure = decision('blind-retry', 1, unsafe)
    passing, success = decision('reference', 2, repaired)
    client = Comments(('reviewer', failure))
    for label, body, build, head in [
            ('The first build fails', failure, failing, unsafe),
            ('The same result again', failure, failing, unsafe),
            ('The repaired build passes', success, passing, repaired),
            ('The first run reports late', failure, failing, repaired)]:
        print(f'{label}: {publish(client, body, build, head)}')
    person, comment = client.comments()
    print('A person copied the comment: ' + ('unchanged' if person['body'] == failure else 'edited'))
    print('\n' + comment['body'])


if __name__ == '__main__':
    main()
