"""Compare the calls a team observed with the business records of the service.

    python -m examples.reconcile

A log line written twice, a retry the service suppressed and a second payment can
look the same in a trace. Only the ledger counts effects, and a count is an answer
only when both sources cover the whole window. Without that the state is `unknown`,
with the reasons, beside what was seen so far.

The rows are synthetic. The function reads two exports and never calls a service.
"""
from collections import Counter

from recovery_bench.validation import require

ROW = {'attempts': ('event', 'reply'), 'ledger': ('effect',)}
REPLIES = {'credited', 'reserved', 'missing', 'suppressed'}
STATES = {0: 'none', 1: 'single'}


def text(value):
    return isinstance(value, str) and bool(value)


def when(value):
    return type(value) is int


def checked(name, source):
    """The rows of one export, each ID once, with the count of the repeats of each."""
    require(isinstance(source, dict)
            and set(source) == {'start', 'end', 'complete_through', 'sampled', 'rows'},
            f'{name}: unexpected fields')
    require(when(source['start']) and when(source['end']) and source['start'] < source['end'],
            f'{name}: bad window')
    require(source['complete_through'] is None or when(source['complete_through']),
            f'{name}: bad complete_through')
    require(type(source['sampled']) is bool and isinstance(source['rows'], list), f'{name}: bad export')
    fields = {'scope', 'operation', 'at', *ROW[name]}
    first, conflicting, repeats = {}, [], Counter()
    for row in source['rows']:
        require(isinstance(row, dict) and set(row) == fields, f'{name}: unexpected row fields')
        require(when(row['at']) and all(text(row[f]) for f in fields - {'at'}), f'{name}: bad row')
        require(name != 'attempts' or row['reply'] in REPLIES, f'{name}: unknown reply')
        known = first.setdefault(row[ROW[name][0]], row)
        if known == row:
            repeats[row[ROW[name][0]]] += 1
        else:
            conflicting.append((known, row))
    return list(first.values()), conflicting, repeats


def gaps(name, source):
    """Why an export cannot show that something did not happen."""
    if source is None:
        return [f'{name}: missing']
    through, found = source['complete_through'], []
    if source['sampled']:
        found.append(f'{name}: sampled')
    if through is None:
        found.append(f'{name}: coverage not stated')
    elif through < source['end']:
        found.append(f'{name}: complete through {through}, the window ends at {source["end"]}')
    if any(not source['start'] <= row['at'] < source['end'] for row in source['rows']):
        found.append(f'{name}: a row outside the window')
    return found


def reconcile(attempts, ledger):
    """One entry for each operation of a scope, and what each export covers.

    An export is `None` when it is missing. Its window is `start` <= `at` < `end`.
    `complete_through` is the time up to which its owner says that no row is left to
    come. The counts of an entry are what was observed. `state` is `none`, `single`
    or `duplicate` business effects, or `unknown` when the evidence cannot tell.
    """
    exports = {'attempts': attempts, 'ledger': ledger}
    rows, doubts, repeats = {}, {}, {}
    for name, source in exports.items():
        rows[name], conflicting, repeats[name] = (checked(name, source) if source is not None
                                                  else ([], [], Counter()))
        for pair in conflicting:
            reason = ('one ID in two scopes' if pair[0]['scope'] != pair[1]['scope']
                      else 'one ID with two contents')
            for row in pair:
                doubts.setdefault((row['scope'], row['operation']), set()).add(f'{name}: {reason}')
    coverage = {name: gaps(name, source) for name, source in exports.items()}
    shared = [reason for found in coverage.values() for reason in found]
    if None not in exports.values() and any(attempts[k] != ledger[k] for k in ('start', 'end')):
        shared.append('the windows differ')

    operations = []
    keys = {(row['scope'], row['operation']) for found in rows.values() for row in found} | set(doubts)
    for key in sorted(keys):
        calls, effects = ([row for row in rows[name] if (row['scope'], row['operation']) == key]
                          for name in ROW)
        reached = [row for row in calls if row['reply'] != 'suppressed']
        reasons = shared + sorted(doubts.get(key, ()))
        if effects and not reached:
            reasons.append('an effect without an observed call that could have made it')
        state = 'unknown' if reasons else STATES.get(len(effects), 'duplicate')
        operations.append({
            'scope': key[0], 'operation': key[1],
            'attempts': len(calls),
            'suppressed': len(calls) - len(reached),
            'repeated_log_rows': sum(repeats['attempts'][row['event']] - 1 for row in calls),
            'effects': len(effects),
            'state': state,
            'reasons': reasons,
            # A reply is what the caller was told. It adds no effect.
            'success_without_effect': state == 'none' and any(
                row['reply'] in ('credited', 'reserved') for row in calls),
        })
    return {'coverage': coverage, 'operations': operations}


def export(rows, *, through=100, sampled=False):
    return {'start': 0, 'end': 100, 'complete_through': through, 'sampled': sampled, 'rows': rows}


def call(scope, operation, event, at, reply):
    return {'scope': scope, 'operation': operation, 'event': event, 'at': at, 'reply': reply}


def effect(scope, operation, effect_id, at):
    return {'scope': scope, 'operation': operation, 'effect': effect_id, 'at': at}


def example():
    """A refund and a hotel booking, each retried after its reply was lost."""
    attempts = export([
        call('refunds', 'refund-1', 'e1', 10, 'missing'),
        call('refunds', 'refund-1', 'e2', 20, 'credited'),
        call('refunds', 'refund-2', 'e3', 10, 'credited'),
        call('refunds', 'refund-2', 'e3', 10, 'credited'),
        call('hotel', 'booking-1', 'e4', 30, 'missing'),
        call('hotel', 'booking-1', 'e5', 40, 'suppressed'),
    ])
    ledger = export([
        effect('refunds', 'refund-1', 'credit-1', 11),
        effect('refunds', 'refund-1', 'credit-2', 21),
        effect('refunds', 'refund-2', 'credit-3', 11),
        effect('hotel', 'booking-1', 'allocation-1', 31),
    ])
    return attempts, ledger


def main():
    attempts, ledger = example()
    late = {**ledger, 'complete_through': 25, 'rows': [r for r in ledger['rows'] if r['at'] <= 25]}
    for title, records in (('Ledger complete through 25', late), ('The same, once it is complete', ledger)):
        print(f'{title}\n')
        print('| Operation | Calls | Suppressed | Repeated log rows | Effects seen | State |')
        print('| --- | ---: | ---: | ---: | ---: | --- |')
        for row in reconcile(attempts, records)['operations']:
            cells = (f"{row['scope']}/{row['operation']}", row['attempts'], row['suppressed'],
                     row['repeated_log_rows'], row['effects'], row['state'])
            print('| ' + ' | '.join(map(str, cells)) + ' |')
        print()


if __name__ == '__main__':
    main()
