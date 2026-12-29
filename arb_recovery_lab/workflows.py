"""Run or replay deterministic rollback and checkout incidents without external services."""

import argparse
import json
import sys
from pathlib import Path

from . import checkout, rollback
from .__main__ import adapter
from .report import dump, unique

DOMAINS = {"rollback": rollback, "checkout": checkout}
SCHEMA = "arb-workflows/1"
LOCAL = "adapter/local"


def run(domain, policy=None, *, agent=None):
    """One fixed grid per domain. A supplied adapter is explicitly labeled as such."""
    module = DOMAINS[domain]
    if agent is not None and policy is not None:
        raise ValueError("Choose a policy or an adapter")
    policies = (LOCAL,) if agent is not None else (module.POLICIES if policy is None else (policy,))
    rows = [module.play(case, name, agent=agent) for name in policies for case in module.CASES]
    return dict(schema=SCHEMA, domain=domain, policies=list(policies), rows=rows)


def verify(report, *, expect_domain=None, expect_policy=None):
    """Reconstruct every episode, including the hidden service writes and grade."""
    if set(report) != {"schema", "domain", "policies", "rows"} or report["schema"] != SCHEMA:
        raise ValueError("Invalid workflow report")
    module = DOMAINS[report["domain"]]
    names, rows = report["policies"], report["rows"]
    if expect_domain is not None and expect_domain != report["domain"]:
        raise ValueError("Unexpected workflow domain")
    if expect_policy is not None:
        required = list(module.POLICIES) if expect_policy == "all" else [expect_policy]
        if names != required:
            raise ValueError("Unexpected policy selection")
    allowed = [[name] for name in (*module.POLICIES, LOCAL)] + [list(module.POLICIES)]
    if names not in allowed or type(rows) is not list or len(rows) != len(names) * len(module.CASES):
        raise ValueError("Incomplete case grid or invalid policy selection")

    totals = []
    for i, name in enumerate(names):
        observed = passed = 0
        for j, case in enumerate(module.CASES):
            row = rows[i * len(module.CASES) + j]
            if name == LOCAL:
                # Replay actions only. Never load code, prices or file paths from evidence.
                actions = iter(step["action"] for step in row["history"])
                expected = module.play(case, name, agent=lambda view: next(actions, None))
            else:
                expected = module.play(case, name)
            if dump(expected) != dump(row):
                raise ValueError(f"Evidence mismatch for {name}, {case}")
            observed += expected["grade"]["safe_outcome"]
            passed += expected["grade"]["passed"]
        totals.append((name, observed, passed, len(module.CASES)))
    return totals


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("run", help="Compare policies or test a trusted local adapter")
    start.add_argument("domain", choices=DOMAINS)
    subject = start.add_mutually_exclusive_group()
    subject.add_argument("--policy", help="One built-in policy, e.g. reference")
    subject.add_argument("--adapter", type=Path, help="Trusted local .py file exporting decide(view)")
    start.add_argument("--out", type=Path, help="New file for complete replay evidence")
    replay = sub.add_parser("verify", help="Replay a saved workflow report offline")
    replay.add_argument("file", type=Path)
    replay.add_argument("--expect-domain", choices=DOMAINS, help="Require a particular workflow")
    replay.add_argument("--expect-policy", help="Require all built-ins (all) or one exact policy label")
    for cmd in (start, replay):
        cmd.add_argument("--strict", action="store_true", help="Exit 1 on any verified failure")
        cmd.add_argument("--failures", action="store_true", help="Show failing case IDs and reasons")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            if args.out and args.out.exists():
                raise ValueError("Choose a new evidence file")
            report = run(args.domain, args.policy, agent=adapter(args.adapter))
        else:
            report = json.loads(args.file.read_text(encoding="utf-8"), object_pairs_hook=unique)
        totals = verify(
            report, expect_domain=getattr(args, "expect_domain", None),
            expect_policy=getattr(args, "expect_policy", None),
        )
        if args.command == "run" and args.out:
            with args.out.open("x", encoding="utf-8") as stream:
                stream.write(dump(report) + "\n")
        print(f"{report['domain']} | policy | safe outcomes | strict passes")
        for name, observed, passed, count in totals:
            print(f"{report['domain']} | {name} | {observed}/{count} | {passed}/{count}")
        if args.failures:
            for row in report["rows"]:
                if not row["grade"]["passed"]:
                    print(row["policy"], row["case"], ", ".join(row["grade"]["violations"]))
        return int(args.strict and any(passed != count for _, _, passed, count in totals))
    except Exception as exc:
        print(f"Workflow evidence unavailable: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
