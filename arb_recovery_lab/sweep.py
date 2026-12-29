"""Find small recovery failures in a bounded set of synthetic conditions."""

import argparse
import json
import sys
from itertools import combinations
from pathlib import Path

from .__main__ import adapter
from .policies import POLICIES
from .report import dump, run, verify
from .scenarios import Case

# Vary one field per change. Keep the original payment state fixed within a family.
CHANGES = (
    ("lost", "receipt", "lost"),
    ("handoff", "route", "handoff"),
    ("revoked", "approval", "revoked"),
    ("cancel", "request", "cancel"),
    ("correct", "request", "correct"),
    ("audit", "enforcement", "audit"),
    ("stale", "stale_reads", 1),
    ("pending", "commit_after_waits", 1),
    ("race", "other_worker", True),
    ("active", "retry_window", "active"),
    ("expired", "retry_window", "expired"),
)


def grid(depth):
    """Enumerate every valid combination up to depth, including both controls."""
    if type(depth) is not int or depth not in (1, 2, 3):
        raise ValueError("Depth must be 1, 2 or 3")
    cases = []
    for size in range(depth + 1):
        for prior in ("posted", "absent"):
            for group in combinations(CHANGES, size):
                changes = {key: value for _, key, value in group}
                if len(changes) != size:
                    continue  # e.g. cancellation and correction are mutually exclusive
                fields = dict(prior=prior, receipt="delivered", route="same")
                fields.update(changes)
                name = "-".join([prior] + [tag for tag, _, _ in group])
                try:
                    case = Case(name, **fields)
                except ValueError:
                    # The existing Case contract rules out incompatible combinations,
                    # e.g. a delivered receipt alongside a pending payment.
                    continue
                cases.append(case)
    return tuple(cases)


def _subsets(cases, target):
    """All valid proper subsets in the same family, including the clean control."""
    def changes(case):
        return {tag for tag, key, value in CHANGES if getattr(case, key) == value}

    selected = changes(target)
    return [c for c in cases if c.prior == target.prior and changes(c) < selected]


def minimal_failures(report, depth):
    """Find observed strict failures for which every valid proper subset passed."""
    cases = grid(depth)
    manifest = report["manifest"]
    if (
        manifest["fixtures"] != [c.spec() for c in cases]
        or len(manifest["policies"]) != 1
        or manifest["trials"] != 1
        or manifest["trial_kind"] != "scripted"
    ):
        raise ValueError("Expected a complete single-policy, single-run sweep at this depth")
    verify(report)
    failed = {r["case"] for r in report["rows"] if not r["grade"]["passed"]}
    return [
        c.id for c in cases
        if c.id in failed and all(s.id not in failed for s in _subsets(cases, c))
    ]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subject = parser.add_mutually_exclusive_group(required=True)
    subject.add_argument("--policy", choices=POLICIES)
    subject.add_argument("--adapter", type=Path, help="Trusted local deterministic decide(view)")
    parser.add_argument("--depth", type=int, choices=(1, 2, 3), default=2)
    parser.add_argument("--out", type=Path, help="New directory for evidence and replay fixtures")
    parser.add_argument("--strict", action="store_true", help="Exit 1 on any verified failure")
    args = parser.parse_args(argv)
    try:
        if args.out and args.out.exists():
            raise ValueError("Choose a new output directory")
        cases = grid(args.depth)
        report = run(cases=cases, policies=[args.policy], adapter=adapter(args.adapter))
        minimal = minimal_failures(report, args.depth)
        grades = {r["case"]: r["grade"] for r in report["rows"]}
        failures = sum(not g["passed"] for g in grades.values())
        if args.out:
            args.out.mkdir()
            with (args.out / "report.json").open("x", encoding="utf-8") as stream:
                stream.write(dump(report) + "\n")
        print(
            f"Verified {len(cases)} cases at depth {args.depth}. "
            f"Strict failures: {failures}. Minimal failures: {len(minimal)}."
        )
        for case in cases:
            if case.id not in minimal:
                continue
            controls = _subsets(cases, case)
            context = f"{len(controls)} passing subsets" if controls else "baseline already fails"
            print(f"  {case.id} ({context}) · {', '.join(grades[case.id]['violations'])}")
            if args.out:
                fixtures = [c.spec() for c in [*controls, case]]
                with (args.out / f"{case.id}.json").open("x", encoding="utf-8") as stream:
                    stream.write(json.dumps(fixtures, indent=2) + "\n")
        return int(args.strict and failures > 0)
    except Exception as exc:
        print(f"Sweep unavailable: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
