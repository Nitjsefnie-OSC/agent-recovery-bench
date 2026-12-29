"""Compare an approved baseline with the scheduled runs of the same synthetic checks.

    python -m examples.recovery_monitor
    python -m examples.recovery_monitor monitor.json --json

The team writes the schedule first: each window, and the revision it expects there. A window
counts only with exactly one run, the first attempt, of that revision on the suite of the
baseline. Any other window is a gap. A gap changes no state, so it neither closes a
regression nor counts as healthy.

The reader opens saved reports, writes nothing and gives advice. It says where a change shows
first, never why.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from examples.policy_diff import policy_diff
from recovery_bench.reporting import run
from recovery_bench.validation import decode, require

FORMAT = 'arb-monitor/1'
RUN = {'run_id', 'attempt', 'revision', 'started', 'report'}
# What a damaged report can raise in the validator.
DAMAGED = (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError, RecursionError)


def alias(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', value) is not None


def failures(baseline, report):
    """The cases that fail in a report of the baseline's suite, or raise for any other report."""
    suites = policy_diff(baseline, report)['suites'].values()
    return {case for suite in suites for case in suite['regressions'] + suite['unchanged_failures']}


def check(plan, runs):
    require(isinstance(plan, dict) and set(plan) == {'revision', 'accepted_failures', 'schedule'},
            'unexpected plan fields')
    require(alias(plan['revision']), 'the baseline needs a short revision')
    accepted = plan['accepted_failures']
    require(isinstance(accepted, list) and all(isinstance(case, str) for case in accepted),
            'accepted_failures must be a list of case IDs')
    schedule = plan['schedule']
    require(isinstance(schedule, list) and schedule, 'the schedule needs a window')
    for window in schedule:
        require(isinstance(window, dict) and set(window) == {'start', 'end', 'revision'}, 'unexpected window fields')
        require(type(window['start']) is int and type(window['end']) is int and window['start'] < window['end'],
                'a window needs a start before its end')
        require(alias(window['revision']), 'a window needs a short revision')
    require(all(a['end'] <= b['start'] for a, b in zip(schedule, schedule[1:])),
            'the windows must be in order and must not overlap')
    require(isinstance(runs, list), 'runs must be a list')
    for item in runs:
        require(isinstance(item, dict) and set(item) == RUN, 'unexpected run fields')
        require(alias(item['run_id']) and alias(item['revision']), 'a run needs a short run_id and revision')
        require(type(item['attempt']) is int and item['attempt'] > 0 and type(item['started']) is int,
                'a run needs an attempt from 1 and a start')


def in_order(runs):
    return sorted(runs, key=lambda item: (item['started'], item['run_id'], item['attempt']))


def monitor(plan, baseline, runs):
    """The state after each window of the schedule, or raise ValueError for an unusable plan.

    The `report` of a run is the decoded report, or None when it is no evidence of its own.
    """
    check(plan, runs)
    try:
        failing = failures(baseline, baseline)
    except DAMAGED:
        failing = None
    require(failing is not None, 'the baseline report does not verify')
    accepted = plan['accepted_failures']
    require(len(set(accepted)) == len(accepted) and set(accepted) == failing,
            'accepted_failures must name exactly the cases that fail in the baseline')

    ordered = in_order(runs)
    ids = [item['run_id'] for item in ordered]
    windows, changes, regressed, skipped = [], [], set(), 0
    last = {'window': None, 'revision': plan['revision']}
    for number, planned in enumerate(plan['schedule'], 1):
        places = [n for n, item in enumerate(ordered) if planned['start'] <= item['started'] < planned['end']]
        gaps, seen = [], []
        if not places:
            gaps.append('no run')
        if len(places) > 1:
            gaps.append('more than one run')
        for place in places:
            item = ordered[place]
            if item['attempt'] != 1:
                gaps.append('a later attempt')
            if item['revision'] != planned['revision']:
                gaps.append('another revision')
            if item['run_id'] in ids[:place]:
                gaps.append('a run ID seen before')
            try:
                seen.append(failures(baseline, item['report']))
            except DAMAGED:
                gaps.append('a report that is missing, reused, damaged or of another suite')
        row = {'window': number, **planned, 'runs': [ordered[place]['run_id'] for place in places],
               'gaps': list(dict.fromkeys(gaps)), 'regressed': [], 'repaired': [], 'failed_in_gap': []}
        windows.append(row)
        if gaps:
            skipped += 1
            # Not verified, so no change of state, but a failure is never dropped in silence.
            row['failed_in_gap'] = sorted(set().union(*seen) - failing)
            continue
        found, = seen
        row['regressed'], row['repaired'] = sorted(found - failing), sorted(failing - found)
        for change in ('regressed', 'repaired'):
            changes += [{'case': case, 'change': change, 'window': number, 'revision': planned['revision'],
                         'last_verified': last, 'gaps_between': skipped} for case in row[change]]
        regressed = (regressed | set(row['regressed'])) & found
        failing, last, skipped = found, {'window': number, 'revision': planned['revision']}, 0

    unscheduled = [item['run_id'] for item in ordered
                   if not any(w['start'] <= item['started'] < w['end'] for w in plan['schedule'])]
    if regressed:
        result = 'regressed'
    elif unscheduled or any(row['gaps'] for row in windows):
        result = 'unknown'
    else:
        result = 'repaired' if changes else 'unchanged'
    return {'result': result, 'baseline': plan['revision'], 'open_regressions': sorted(regressed),
            'accepted_failures': sorted(failing - regressed), 'windows': windows, 'changes': changes,
            'unscheduled_runs': unscheduled}


def render(found):
    def count(number, noun):
        return f"{number} {noun}{'' if number == 1 else 's'}"

    lines = [f"Result: {found['result']}. Baseline {found['baseline']}, "
             f"{count(len(found['open_regressions']), 'open regression')}, "
             f"{count(len(found['accepted_failures']), 'accepted failure')}.",
             '', '| Window | Time | Expected | Runs | Finding |', '| ---: | --- | --- | --- | --- |']
    for row in found['windows']:
        finding = [count(len(row[change]), change + ' case') for change in ('regressed', 'repaired') if row[change]]
        if row['gaps']:
            finding = ['gap: ' + ', '.join(row['gaps'])]
            if row['failed_in_gap']:
                finding.append(count(len(row['failed_in_gap']), 'unverified new failure'))
        lines.append(f"| {row['window']} | {row['start']} to {row['end']} | {row['revision']} "
                     f"| {', '.join(row['runs']) or 'none'} | {'; '.join(finding) or 'no change'} |")
    if found['changes']:
        lines.append('')
    for change in found['changes']:
        last = change['last_verified']
        place = f"window {last['window']}" if last['window'] else 'the baseline'
        between = f", {count(change['gaps_between'], 'gap')} between" if change['gaps_between'] else ''
        lines.append(f"- {change['change']}: {change['case']}, first seen in window {change['window']} "
                     f"({change['revision']}), last verified otherwise in {place} ({last['revision']}){between}")
    if found['unscheduled_runs']:
        lines += ['', 'Outside the schedule: ' + ', '.join(found['unscheduled_runs'])]
    return '\n'.join(lines)


def identity(path):
    """The file itself, under whatever name or link it is reached."""
    status = path.stat()
    return status.st_dev, status.st_ino


def load(path):
    """The plan, the pinned baseline and the runs of one file. Report names are relative to it."""
    folder, data = Path(path).parent, decode(Path(path).read_text(encoding='utf8'))
    require(isinstance(data, dict) and set(data) == {'format', 'baseline', 'schedule', 'runs'},
            'unexpected top-level fields')
    require(data['format'] == FORMAT, 'unknown format')
    pinned = data['baseline']
    require(isinstance(pinned, dict) and set(pinned) == {'revision', 'sha256', 'accepted_failures', 'report'},
            'unexpected baseline fields')
    plan = {'revision': pinned['revision'], 'accepted_failures': pinned['accepted_failures'],
            'schedule': data['schedule']}
    check(plan, data['runs'])
    require(isinstance(pinned['report'], str), 'the baseline needs a report file')
    raw = (folder / pinned['report']).read_bytes()
    used = {identity(folder / pinned['report'])}
    require(sha256(raw).hexdigest() == pinned['sha256'], 'the baseline report is not the approved one')

    def report(name):
        try:
            # Another file with the same content is a new result, since the checks are deterministic.
            file = identity(folder / name)
            if file in used:
                return None
            used.add(file)
            return decode((folder / name).read_text(encoding='utf8'))
        except (OSError, *DAMAGED):
            return None

    return plan, decode(raw), [dict(item, report=report(item['report'])) for item in in_order(data['runs'])]


def examples():
    """Three schedules on the eight blackout refunds. `blind-retry` stands for a build that forgot to check."""
    good, bad = (run([policy], workflow='refund', suite='blackout') for policy in ('reference', 'blind-retry'))

    def scheduled(*builds):
        plan = {'revision': 'v1', 'accepted_failures': [], 'schedule': [
            {'start': n * 100, 'end': (n + 1) * 100, 'revision': revision}
            for n, (revision, _) in enumerate(builds, 1)]}
        return plan, good, [
            {'run_id': f'run-{n}', 'attempt': 1, 'revision': revision, 'started': n * 100 + 5, 'report': report}
            for n, (revision, report) in enumerate(builds, 1) if report]

    return {
        'Two quiet runs': scheduled(('v1', good), ('v1', good)),
        'A run is missing, then v2 fails': scheduled(('v1', good), ('v2', None), ('v2', bad)),
        'v2 fails, then v3 passes': scheduled(('v2', bad), ('v3', good)),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('file', nargs='?', help='one local monitor file, or none for the examples')
    parser.add_argument('--json', action='store_true', help='print the results as JSON')
    options = parser.parse_args(argv)
    problem = None
    try:
        if options.file:
            found = {None: monitor(*load(options.file))}
        else:
            found = {title: monitor(*example) for title, example in examples().items()}
    except OSError:
        problem = 'cannot read the file or its baseline'  # The error itself can name the path.
    except (json.JSONDecodeError, UnicodeDecodeError):
        problem = 'not a JSON object'
    except ValueError as exc:
        problem = str(exc)
    except (TypeError, RecursionError):
        problem = 'not a monitor file'
    if problem:
        print(f'Not read: {problem}', file=sys.stderr)
        return 2
    if options.json:
        print(json.dumps(found[None] if options.file else found, indent=2))
    else:
        print('\n\n'.join(f'{title}\n\n{render(result)}' if title else render(result)
                          for title, result in found.items()))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
