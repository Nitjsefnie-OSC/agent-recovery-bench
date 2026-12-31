"""Export the required failures of a verified report as SARIF 2.1.0, offline.

    python -m examples.sarif_report --plan plan.json report.json arb.sarif

A missing required case is a notification of the run, never a finding. A finding has a
location only when --sources maps its case to a line. The exit status is that of the gate.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import quote

from recovery_bench import gate
from recovery_bench.reporting import read
from recovery_bench.validation import require
from scripts.recovery_action import failure_reasons, names

SCHEMA = 'https://json.schemastore.org/sarif-2.1.0.json'
HOME = 'https://github.com/ankitgoelcmu/agent-recovery-bench'
HELP = ('A required recovery case failed on synthetic evidence. Replay the case from the saved report. '
        'A recovery failure is not by itself a security vulnerability.')


def location(entry, root):
    """The place of one case in the source, or raise unless it is a line of a file below root."""
    require(isinstance(entry, dict) and set(entry) == {'path', 'line'}, 'a source needs a path and a line')
    path, line = entry['path'], entry['line']
    require(isinstance(path, str) and path.isprintable() and not set(path) & set('\\:')
            and not {'', '.', '..'} & set(path.split('/')), 'a source path must be relative, with forward slashes')
    root = root.resolve()
    try:
        file = (root / path).resolve(strict=True)
        require(file.is_relative_to(root) and file.is_file(), 'a source path must name a file below the root')
        lines = len(file.read_bytes().splitlines())
    except (OSError, RuntimeError):
        # The message of the system holds a local path.
        raise ValueError('a source path must name a file below the root') from None
    require(type(line) is int and 1 <= line <= lines, 'a source line must exist in its file')
    return dict(physicalLocation=dict(artifactLocation=dict(uri=quote(path)), region=dict(startLine=line)))


def locations(sources, required, root):
    """Every entry is checked, also those of cases that pass today."""
    require(isinstance(sources, dict) and set(sources) == {'schema', 'cases'}
            and sources['schema'] == 'arb-sources/1' and isinstance(sources['cases'], dict),
            'expected an arb-sources/1 mapping')
    require(set(sources['cases']) <= set(required), 'a source is mapped to a case that is not required')
    return {case: location(entry, root) for case, entry in sources['cases'].items()}


def sarif(missing, findings, places):
    """One result for each (case, reason) pair, in the order of the plan."""
    rules, results = {}, []
    for case, reason in findings:
        # Only the grader's fixed reason names a rule, so its ID outlives a case or a build.
        rule = 'arb/' + reason.lower().replace(' ', '-')
        text = reason.capitalize()
        rules.setdefault(rule, dict(
            id=rule, shortDescription=dict(text=text), fullDescription=dict(text=text + ' in a required recovery case.'),
            help=dict(text=HELP), defaultConfiguration=dict(level='error')))
        # GitHub tells two alerts of one rule on one line apart by this hash.
        digest = sha256(f'{rule}\n{case}'.encode()).hexdigest()[:16]
        result = dict(ruleId=rule, ruleIndex=list(rules).index(rule), level='error',
                      message=dict(text=f'{text} in {case}.'),
                      partialFingerprints=dict(primaryLocationLineHash=f'{digest}:1'))
        if case in places:
            result['locations'] = [places[case]]
        results.append(result)
    invocation = dict(executionSuccessful=not missing)
    if missing:
        invocation['toolExecutionNotifications'] = [
            dict(level='error', message=dict(text=f'Missing required case: {case}. This is a gap in the evidence.'))
            for case in missing]
    driver = dict(name='Agent Recovery Bench', informationUri=HOME, rules=list(rules.values()))
    return {'$schema': SCHEMA, 'version': '2.1.0',
            'runs': [dict(tool=dict(driver=driver), invocations=[invocation], results=results)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--plan', type=Path, required=True, help='team-owned JSON release plan')
    parser.add_argument('--sources', type=Path, help='JSON mapping from required cases to source lines')
    parser.add_argument('--root', type=Path, default=Path(), help='the source tree of the mapping (default: here)')
    parser.add_argument('--require-sources', action='store_true',
                        help='write nothing unless every required case has a source line')
    parser.add_argument('report', type=Path, help='ARB JSON report')
    parser.add_argument('output', type=Path, help='new SARIF file')
    args = parser.parse_args()
    code, result = gate.evaluate(args.plan, args.report)
    if 'failed' not in result:
        parser.error('invalid or unverified ARB report')
    try:
        plan = read(args.plan)
        places = locations(read(args.sources), plan['required_cases'], args.root) if args.sources else {}
    except (OSError, RecursionError):
        parser.error('the source mapping cannot be read')
    except ValueError as exc:
        parser.error(str(exc))
    unplaced = [case for case in plan['required_cases'] if case not in places]
    if args.require_sources and unplaced:
        parser.error('required cases without a source line: ' + names(unplaced))
    reasons = failure_reasons(plan, read(args.report)) if result['failed'] else {}
    findings = [(case, reason) for case in result['failed'] for reason in reasons[case].split(', ')]
    text = json.dumps(sarif(result['missing'], findings, places), indent=2) + '\n'
    try:
        with args.output.open('x', encoding='utf-8', newline='\n') as out:
            out.write(text)
    except OSError:
        parser.error('the output must be a new file')
    unmapped = sum(case not in places for case, _ in findings)
    print(f"ARB {result['verdict']}: {len(findings)} findings, {unmapped} without a location, "
          f"{len(result['missing'])} missing cases.")
    return code


if __name__ == '__main__':
    raise SystemExit(main())
