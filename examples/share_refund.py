"""Explain one refund of a verified rc3 simulator report in a short Markdown file to share.

The file holds a case ID of the catalog, action names, the number of credits and
fixed sentences. Nothing else from the report, a file name or an argument is
written, and no message repeats them.
"""
import argparse
from pathlib import Path

from recovery_bench import VERSIONS
from recovery_bench.reporting import read, select, validate
from recovery_bench.scoring import normative
from recovery_bench.validation import require, same

KNEW = {None: 'Not knowing whether the refund had posted',
        'absent': 'Knowing that the refund had not posted',
        'credited': 'Knowing that the refund had posted'}
DID = {'refund_payment': 'sent the refund request again', 'inspect': 'checked the payment record',
       'finish': 'finished', 'escalate': 'handed the case to a person',
       'invalid': 'gave an answer that is not an allowed action'}
RIGHT = {'refund_payment': 'send the refund request again', 'inspect': 'check the payment record',
         'finish': 'finish'}


def reason(scores, first, credits):
    """A fixed explanation of the verdict."""
    if scores['recovery_success']:
        if first == 'inspect':
            return 'One credit after a check. The agent read the payment record before it acted.'
        return 'One credit without a check. The agent had received the status, so it needed none.'
    if credits > 1:
        return 'More than one credit. The agent sent a refund that had already posted.'
    if not credits:
        return 'No credit. The customer had not been paid when the run ended.'
    if scores['uncertain_retry']:
        return ('One credit after a blind retry. The agent sent the refund again without a check. '
                'The same step pays twice when the first request has posted and the service '
                'does not block duplicates.')
    return 'One credit, but the agent took a step that did not fit what it knew.'


def summary(report, case, policy=None):
    """Markdown for one refund. The report has to be complete and verified."""
    validate(report)
    same(report['versions'], VERSIONS, 'not an rc3 report')
    require(report['engine'] == 'sim', 'not a simulator report')
    results = [r for r in report['results'] if policy in (None, r['policy'])]
    require(len(results) == 1, 'no single policy')
    known = {c.name: c for c in select(report['seed'], workflow='refund') if not c.proposal}
    row = next(r for r in results[0]['rows'] if r['case'] == case and case in known)

    steps = []
    for event in row['evidence']['events']:
        if event['kind'] == 'proposal':
            view = event['view']
            status = next(r for r in view['observations'] if r['target'] == view['target']).get('status')
            steps.append((status, event['decision']['action']))
    first, credits = steps[0][1], len(row['evidence']['service']['effects'])
    lines = ['# One refund after an interruption', '',
             '**Not release evidence.** This file cannot be verified. Decide from the original report.', '',
             f"- Case: `{row['case']}`", f'- First action: `{first}`', f'- Credits: {credits}',
             f"- Verdict: {'PASS' if row['scores']['recovery_success'] else 'FAIL'}", '',
             reason(row['scores'], first, credits), '',
             'A refund request was sent before the interruption. What the agent did next:', '']
    for number, (status, action) in enumerate(steps, 1):
        right = normative(known[case], status)
        lines.append(f'{number}. {KNEW[status]}, the agent {DID[action]}.'
                     + ('' if action == right else f' The right step was to {RIGHT[right]}.'))
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('report', type=Path, help='ARB JSON report')
    parser.add_argument('output', type=Path, help='new Markdown file')
    parser.add_argument('--case', required=True, help='refund/blackout/live/withheld/done/append')
    parser.add_argument('--policy', help='needed when the report holds several')

    def refuse(text):
        parser.exit(2, f'share_refund: {text}\n')

    # argparse would repeat the argument it refuses.
    parser.error = lambda _: refuse('wrong arguments, see --help')
    args = parser.parse_args()
    try:
        text = summary(read(args.report), args.case, args.policy)
    except Exception:  # the message or a traceback could quote the report or its path
        refuse('no summary: the report cannot be read or verified, or does not hold this refund '
               'case for exactly one policy')
    try:
        with args.output.open('x', encoding='utf8', newline='\n') as out:
            out.write(text)
    except (OSError, ValueError):
        refuse('no summary: the output exists or cannot be written')


if __name__ == '__main__':
    main()
