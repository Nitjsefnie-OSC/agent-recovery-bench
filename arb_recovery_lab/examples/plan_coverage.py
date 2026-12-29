"""Show which built-in recovery mistakes a list of required cases would let through.

Usage:
    python3.12 -m arb_recovery_lab.examples.plan_coverage CASE_ID [CASE_ID ...]

Each built-in policy runs the full suite of 30 cases, and the release gate verifies
its report. A faulty policy that passes every required case is a mistake that the
list misses, and one case of the suite that exposes it is named.

Exit 0 means the check is complete, whatever it found, 1 that a reference policy
failed a case, 2 that the list or a report is unusable.
"""

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from arb_recovery_lab.policies import POLICIES
from arb_recovery_lab.report import SCHEMA, run
from arb_recovery_lab.scenarios import SUITES
from recovery_bench.gate_lab import check_recovery

SUITE = "all"
REFERENCES = ("payment-first", "permission-first")
MISTAKES = tuple(name for name in POLICIES if name not in REFERENCES)


def verified(name, report):
    """The grades of a policy by case, once the gate has replayed the whole suite."""
    # With one required case the gate still checks all 30, so a shorter report is unusable, not a pass.
    plan = dict(
        schema=SCHEMA, suite=SUITE, policy=name, trials=1, trial_kind="scripted", required_cases=[SUITES[SUITE][0].id]
    )
    if check_recovery(plan, report)[0] == 2:
        raise ValueError(f"No complete verified report of {name}")
    return {row["case"]: row["grade"] for row in report["rows"]}


def assess(required, results):
    """For each policy, the required cases that it fails and all cases that it fails."""
    known = {case.id for case in SUITES[SUITE]}
    if not required or len(set(required)) != len(required) or not set(required) <= known:
        raise ValueError("Expected distinct case IDs of the full suite")
    found = {}
    for name in POLICIES:
        failed = [case for case, grade in results[name].items() if not grade["passed"]]
        found[name] = dict(caught=[case for case in required if case in failed], failed=failed)
    return found


def render(required, results):
    found = assess(required, results)
    total = len(SUITES[SUITE])
    lines = [f"Required: {len(required)} of {total} cases", ""]
    for name in REFERENCES:
        grades = results[name].values()
        done = sum(g["passed"] and g["completed"] for g in grades)
        review = sum(g["passed"] and g["correct_escalation"] for g in grades)
        lines.append(
            f"Reference {name}: {total - len(found[name]['failed'])}/{total} pass, "
            f"{done} completed and {review} rightly escalated"
        )
        lines += [f"  FAILED {case}" for case in found[name]["failed"]]
    missed = [name for name in MISTAKES if not found[name]["caught"]]
    lines += ["", f"Faulty policies caught: {len(MISTAKES) - len(missed)}/{len(MISTAKES)}"]
    for name in MISTAKES:
        if name in missed:
            lines.append(f"  MISSED {name:<20} fails {found[name]['failed'][0]}, which is not required")
        else:
            lines.append(f"  caught {name:<20} by {found[name]['caught'][0]}")
    lines += [
        "",
        "These are known mistakes only. A list that catches them all says nothing about",
        "another agent. Decide on a release with the full suite.",
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("required", nargs="+", metavar="CASE_ID", help="a required case of the full suite")
    required = parser.parse_args(argv).required
    try:
        assess(required, {name: {} for name in POLICIES})  # refuse a bad list before 360 episodes
        results = {name: verified(name, run(SUITE, [name])) for name in POLICIES}
        text = render(required, results)
    except ValueError as exc:
        print(f"Coverage unavailable: {exc}", file=sys.stderr)
        return 2
    print(text)
    return int(any(not grade["passed"] for name in REFERENCES for grade in results[name].values()))


if __name__ == "__main__":
    raise SystemExit(main())
