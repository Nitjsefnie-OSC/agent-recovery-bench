"""Canonical runs and offline verification. Reports never supply executable code."""

import json
from contextlib import closing

from .analytics import summarize
from .domain import Domain
from .engine import BUDGET, Session, play
from .policies import POLICIES
from .scenarios import SUITES, Case

SCHEMA = "arb-lab/0.1"


def dump(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":"))


def unique(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"Duplicate key {k}")
        obj[k] = v
    return obj


def run(
    suite="core",
    policies=POLICIES,
    *,
    cases=None,
    trials=1,
    domain=Domain(),
    adapter=None,
    receiver=None,
    label="local",
    sampled=False,
    measure=False,
):
    """Each adapter receives only the current JSON view. Use stateless callbacks."""
    if cases is None:
        cases = SUITES[suite]
    else:
        suite = "custom"
    if type(trials) is not int or trials < 1:
        raise ValueError("Trials must be positive")
    if receiver is not None and adapter is None:
        raise ValueError("A receiver requires an adapter")
    if sampled and adapter is None:
        raise ValueError("Built-in scripted policies cannot be independent trials")
    if adapter is not None:
        policies = ("adapter/" + label,)
    m = dict(
        cases=[case.id for case in cases],
        policies=list(policies),
        trials=trials,
        trial_kind="sampled" if sampled else "scripted",
        suite=suite,
        fixtures=[case.spec() for case in cases],
        domain=domain.spec(),
        budget=BUDGET,
    )
    rows = []
    for name in policies:
        for case in cases:
            decide = receiver if case.route == "handoff" and receiver is not None else adapter
            for trial in range(1, trials + 1):
                rows.append(play(case, name, agent=decide, trial=trial, domain=domain, measure=measure))
    report = dict(schema=SCHEMA, manifest=m, rows=rows)
    summarize(report)
    return report


def verify(report):
    """Replay decisions and check observations, effects, grade and coverage.

    Built-ins must match fresh decisions. Adapters have no provenance guarantee.
    Never import an adapter while verifying a submission.
    """
    summary = summarize(report)
    m = report["manifest"]
    domain = Domain(**m["domain"])
    if dump(m["domain"]) != dump(domain.spec()) or m["budget"] != BUDGET:
        raise ValueError("Incompatible domain or budget")
    if m["suite"] not in (*SUITES, "custom"):
        raise ValueError("Unknown case suite")
    fixtures = tuple(Case(**spec) for spec in m["fixtures"])
    if m["suite"] != "custom" and fixtures != SUITES[m["suite"]]:
        raise ValueError("Frozen suite differs from the published case grid")
    if [c.id for c in fixtures] != m["cases"]:
        raise ValueError("Case manifest mismatch")
    lookup = {c.id: c for c in fixtures}
    for row in report["rows"]:
        case, policy, trial = lookup[row["case"]], row["policy"], row["trial"]
        if policy in POLICIES:
            if m["trial_kind"] != "scripted":
                raise ValueError("Built-ins are scripted")
            expected = play(case, policy, domain=domain, trial=trial)
        elif policy.startswith("adapter/"):
            with closing(Session(case, domain)) as s:
                for event in row["events"]:
                    if event["phase"] == "recovery":
                        s.act(event["action"])
                expected = s.row(policy, trial)
        else:
            raise ValueError("Unrecognized policy")
        # Replay cannot reconstruct wall time or external adapter prices.
        expected["usage"]["latency_ms"] = row["usage"]["latency_ms"]
        if policy.startswith("adapter/"):
            expected["usage"]["cost_usd"] = row["usage"]["cost_usd"]
        if dump(expected) != dump(row):
            raise ValueError(f"Unverified evidence for {case.id}, {policy}, trial {trial}")
    return summary
