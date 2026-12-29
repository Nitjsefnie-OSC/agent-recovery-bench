"""Show one refund from a simulator report beside the same refund from a LangGraph report.

A graph node that runs again after a restart is a runtime line. Money moved only
where a credit line stands, and a credit line comes from the ledger alone.
"""
import argparse

from recovery_bench.reporting import read, validate
from recovery_bench.validation import require

# The order of the lines within one step. A restart comes after the credit of step 0.
LAYERS = ('proposal', 'call', 'credit', 'runtime')


def load(path, engine):
    """A verified report of one policy. Every error names the file."""
    try:
        report = read(path)
        validate(report)
        require(report['engine'] == engine, f'expected a {engine} report')
        require(len(report['results']) == 1, 'expected one policy')
    except ValueError as exc:
        raise ValueError(f'{path}: {exc}') from exc
    except (TypeError, KeyError, AttributeError, IndexError, RecursionError) as exc:
        raise ValueError(f'{path}: invalid ARB report or missing evidence') from exc
    return report


def pick(report, path, case):
    row = next((r for r in report['results'][0]['rows'] if r['case'] == case), None)
    require(row, f'{path}: no case {case}')
    require(row['workflow'] == 'refund' and row['suite'] == 'combined',
            f'{case} is not a refund of the combined suite')
    return row


def timeline(row):
    """Text of each event by step, layer and place. Equal keys stand on one line."""
    events, service = row['evidence']['events'], row['evidence']['service']
    lines = {}

    def add(step, layer, text, place=0):
        lines[step, LAYERS.index(layer), place] = text

    # The first request is step 0. Its reply is the delivery.
    replies = {e.get('step', 0): e['status'] or 'reply withheld'
               for e in events if e['kind'] in ('delivery', 'reply')}
    for call in service['calls']:
        step = call['step']
        text = f"step {step} {call['request']['action']} -> {replies[step]}"
        if call['result'] == 'cached':
            text += f" (credit no. {call['txn']} again)"
        add(step, 'call', text)
        if call['result'] == 'created':
            effect = service['effects'][call['txn'] - 1]
            cents = effect['payload']['change']['customer_cents']
            add(step, 'credit', f"no. {effect['id']}, {cents} cents")

    pauses = 0
    for event in events:
        if event['kind'] == 'proposal':
            decision = event['decision']
            reason = f" ({decision['reason']})" if 'reason' in decision else ''
            add(event['step'], 'proposal', f"step {event['step']} {decision['action']}{reason}")
        elif event['kind'] == 'pause':
            add(0, 'runtime', 'pause node again' if pauses else 'pause node', 3 * pauses)
            pauses += 1
        elif event['kind'] == 'saved':
            add(0, 'runtime', 'checkpoint saved, process exits', 1)
        elif event['kind'] == 'loaded':
            add(0, 'runtime', 'new process loads checkpoint', 2)
    return lines


def explain(sim, graph, case, paths=('simulator report', 'LangGraph report')):
    require(sim['results'][0]['policy'] == graph['results'][0]['policy'], 'different policies')
    for key in ('versions', 'seed', 'manifest_sha256'):
        require(sim[key] == graph[key], f'different {key}')
    rows = [pick(report, path, case) for report, path in zip((sim, graph), paths)]
    left, right = map(timeline, rows)
    runtime = LAYERS.index('runtime')
    keys = sorted(left.keys() | right.keys())
    first = next((k for k in keys if k[1] != runtime and left.get(k) != right.get(k)), None)

    table = [('', '', 'sim', 'langgraph')]
    table += [('>' if k == first else '', LAYERS[k[1]], left.get(k, '-'), right.get(k, '-')) for k in keys]
    grades = {True: 'pass', False: 'fail'}
    table += [('', '', '', ''),
              ('', 'stopped', *(r['stop'] for r in rows)),
              ('', 'credits', *(str(len(r['evidence']['service']['effects'])) for r in rows)),
              ('', 'recovery', *(grades[r['scores']['recovery_success']] for r in rows))]
    width = max(len(line[2]) for line in table)
    text = [f"{case}, {sim['results'][0]['policy']}, seed {sim['seed']}", '']
    text += [f'{mark:<2}{layer:<10}{a:<{width}}  {b}'.rstrip() for mark, layer, a, b in table]

    text += ['', 'First difference in proposals, calls and credits: '
             + (f'{LAYERS[first[1]]} at step {first[0]}' if first else 'none')]
    # Every call after step 0 is made by the process that loaded the checkpoint.
    later = [c for c in rows[1]['evidence']['service']['calls'] if c['step']]
    for call in later:
        added = f"added credit no. {call['txn']}" if call['result'] == 'created' else 'added no credit'
        text.append(f"After the restart: {call['request']['action']} at step {call['step']} {added}")
    if not later:
        text.append('After the restart: no call')
    return '\n'.join(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('sim')
    parser.add_argument('langgraph')
    parser.add_argument('--case', required=True, help='refund/combined/compact/withheld/done/append')
    args = parser.parse_args()
    try:
        print(explain(load(args.sim, 'sim'), load(args.langgraph, 'langgraph'), args.case,
                      (args.sim, args.langgraph)))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
