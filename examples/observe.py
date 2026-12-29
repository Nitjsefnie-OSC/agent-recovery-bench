"""Read a small local export of recovery events, without prompts or customer records.

    python -m examples.observe
    python -m examples.observe events.json

`arb-observe/1` is one JSON object with `format`, `operations` (how many the export
holds) and `events`. An event has exactly the six fields of `FIELDS`, and each takes only
a short alias, a small number or a known word. Anything else is refused, and no message
repeats what was in it. Even an alias can be sensitive to somebody who knows its owner.

The reader opens one file, writes nothing and gives no verdict on the agent.
"""
import json
import re
import sys

from examples.otel_spans import episode
from recovery_bench.demo import examples
from recovery_bench.validation import decode, require

FORMAT = 'arb-observe/1'
FIELDS = {'build', 'operation', 'attempt', 'sequence', 'kind', 'outcome'}
ALIASES = {'build': 'build', 'operation': 'op', 'attempt': 'attempt'}
REPLIES = {'missing', 'absent', 'credited'}
OUTCOMES = {
    'refund_payment': REPLIES,        # what the agent was told
    'inspect': REPLIES,
    'ledger': {'added', 'not_added'},  # what the ledger shows for that call
    'finish': {'ended'},
    'escalate': {'ended'},
}
CALLS = {'refund_payment', 'inspect'}


def number(value):
    return type(value) is int and 1 <= value <= 9999


def alias(field, value):
    """The number of `op-12`, or None for any other text."""
    found = isinstance(value, str) and re.fullmatch(ALIASES[field] + '-([1-9][0-9]{0,3})', value)
    return int(found[1]) if found else None


def read(text):
    """The checked export, or a ValueError that says what is wrong and never quotes it."""
    data = None
    try:
        data = decode(text)
    except (ValueError, RecursionError):
        pass  # Their messages and attributes can hold the text.
    require(data is not None, 'not a JSON object, or a repeated key')
    require(isinstance(data, dict) and set(data) == {'format', 'operations', 'events'}, 'unexpected top-level fields')
    require(data['format'] == FORMAT, 'unknown format')
    require(number(data['operations']), 'operations must be 1 to 9999')
    require(isinstance(data['events'], list), 'events must be a list')
    seen = set()
    for event in data['events']:
        require(isinstance(event, dict) and set(event) == FIELDS, 'unexpected event fields')
        require(all(alias(field, event[field]) for field in ALIASES), 'an alias has another form')
        require(number(event['sequence']), 'sequence must be 1 to 9999')
        kind, outcome = event['kind'], event['outcome']
        require(isinstance(kind, str) and kind in OUTCOMES, 'unknown kind')
        require(isinstance(outcome, str) and outcome in OUTCOMES[kind], 'unknown outcome for its kind')
        place = event['build'], event['operation'], event['sequence']
        require(place not in seen, 'one sequence number twice in an operation')
        seen.add(place)
    return data


def timeline(events):
    """The steps of one operation, in the order of its sequence numbers, and what is missing."""
    events = sorted(events, key=lambda event: event['sequence'])
    steps, gaps, end, last = [], [], None, 0

    def gap(reason):
        if reason not in gaps:
            gaps.append(reason)

    if [event['sequence'] for event in events] != list(range(1, len(events) + 1)):
        gap('a sequence number is missing')
    for event in events:
        attempt = alias('attempt', event['attempt'])
        if end:
            gap('an event after the end')
        if event['kind'] == 'ledger':
            if steps and last == attempt and steps[-1]['ledger'] is None and not end:
                steps[-1]['ledger'] = event['outcome']
            else:
                gap('a ledger record without its call')
            continue
        if attempt != last + 1:
            gap('an attempt is missing or out of order')
        last = attempt
        if event['kind'] in CALLS:
            steps.append({'attempt': event['attempt'], 'action': event['kind'],
                          'reply': event['outcome'], 'ledger': None})
        else:
            end = event['kind']
    if any(step['ledger'] is None for step in steps):
        gap('a call without its ledger record')
    if not end:
        gap('the end is missing')
    seen = sum(event['kind'] == 'ledger' and event['outcome'] == 'added' for event in events)
    return {
        'build': events[0]['build'], 'operation': events[0]['operation'],
        'coverage': 'unknown' if gaps else 'complete', 'gaps': gaps,
        'steps': steps, 'end': end,
        'effects_seen': seen,
        # A count is an answer only when nothing can be missing. No reply is counted.
        'effects': None if gaps else seen,
    }


def observe(text):
    """The timelines of an export, by the number of the build and of the operation."""
    data = read(text)
    operations = {}
    for event in data['events']:
        key = alias('build', event['build']), alias('operation', event['operation'])
        operations.setdefault(key, []).append(event)
    found = [timeline(operations[key]) for key in sorted(operations)]
    whole = len(found) == data['operations'] and all(row['coverage'] == 'complete' for row in found)
    return {'coverage': 'complete' if whole else 'unknown', 'stated_operations': data['operations'],
            'operations': found}


def events_of(parent, calls, build, operation):
    """The events of one episode, from the attributes of its parent span and of its call spans.

    `arb.agent.step` 0 is `attempt-1`. The action is the kind, the reply its outcome, and
    `arb.evaluator.effects_added` the ledger record after it. The last decision is the end.
    """
    rows = []
    for call in calls:
        attempt = call['arb.agent.step'] + 1
        rows.append((attempt, call['arb.agent.action'], call['arb.agent.reply']))
        rows.append((attempt, 'ledger', 'added' if call['arb.evaluator.effects_added'] else 'not_added'))
    rows.append((len(calls) + 1, parent['arb.agent.decisions'][-1], 'ended'))
    return [{'build': f'build-{build}', 'operation': f'op-{operation}', 'attempt': f'attempt-{attempt}',
             'sequence': sequence, 'kind': kind, 'outcome': outcome}
            for sequence, (attempt, kind, outcome) in enumerate(rows, 1)]


def export(episodes):
    """The export of some episodes, each the attributes of its spans. Policies become aliases."""
    builds, events = {}, []
    for operation, (parent, calls) in enumerate(episodes, 1):
        build = builds.setdefault(parent['arb.policy'], len(builds) + 1)
        events += events_of(parent, calls, build, operation)
    return {'format': FORMAT, 'operations': len(episodes), 'events': events}


def render(result):
    lines = [f"coverage {result['coverage']}: {len(result['operations'])} of "
             f"{result['stated_operations']} operations found"]
    for row in result['operations']:
        lines += ['', f"{row['build']} / {row['operation']}  coverage {row['coverage']}"]
        for step in row['steps']:
            lines.append(f"  {step['attempt']}  {step['action']:<14}  reply {step['reply']:<8}"
                         f"  | ledger {step['ledger'] or 'unknown'}")
        effects = row['effects'] if row['effects'] is not None else f"unknown, at least {row['effects_seen']}"
        lines.append(f"  end {row['end'] or 'unknown'}, ledger effects {effects}")
        lines += [f'  gap: {reason}' for reason in row['gaps']]
    return '\n'.join(lines)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    problem = None
    if len(argv) > 1:
        problem = 'give one file, or none for the demo traces'
    elif argv:
        try:
            with open(argv[0], 'rb') as file:
                text = file.read()
        except (OSError, ValueError):
            problem = 'cannot read the file'  # The error itself can name the path.
    else:
        text = json.dumps(export([episode(row) for row in examples()]))
    if not problem:
        try:
            result = observe(text)
        except ValueError as exc:
            problem = str(exc)
    if problem:
        print(f'Not read: {problem}', file=sys.stderr)
        return 2
    print(render(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
