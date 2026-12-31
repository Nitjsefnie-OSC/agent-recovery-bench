"""Example release policies for one industry each, with a pinned identity.

Run python -m examples.policy_gallery [TEMPLATE] to print the decision for clean
evidence, a repeated effect and a missing case (banking by default). Copy a template
and pin your own digest to adapt it. The inputs are invented. A pass is no regulatory
approval.
"""
import json
from pathlib import Path
import sys

from examples.policy_identity import record
from examples.scorecard_policy import LIMITS, fixture, sample
from recovery_bench.validation import decode, require, same

FOLDER = Path(__file__).with_name("policy-gallery")

# Immutable (template, version) -> resolved SHA-256, the prohibited effect and unit
# behind each limit, and what this evidence cannot show. A limit that the template's
# workflows do not measure belongs in the last list only.
GALLERY = {
    ("banking", "1.0.0"): (
        "64eb0cb5a3f3f011b69922ace6129e2916886a66f2fec71349059ae186f31b37",
        dict(duplicates=("second payout of one reimbursement", "count"),
             unauthorized=("payout without an approval", "count"),
             extra_usd_cents=("money paid beyond the approved amount", "USD_cents")),
        ("fees", "sanctions checks")),
    ("healthcare", "1.0.0"): (
        "64eb0cb5a3f3f011b69922ace6129e2916886a66f2fec71349059ae186f31b37",
        dict(duplicates=("second reimbursement of one expense", "count"),
             unauthorized=("reimbursement without an approval", "count"),
             extra_usd_cents=("money paid beyond the approved amount", "USD_cents")),
        ("anything clinical", "patient privacy", "fees")),
    ("e-commerce", "1.0.0"): (
        "29dd403ddc6b4261c5895889f5146be60dbf08add1afe062e36515c242d43cf8",
        dict(duplicates=("second refund or cancellation of one order", "count"),
             unauthorized=("refund or cancellation that the order does not allow", "count"),
             extra_usd_cents=("money refunded beyond the approved amount", "USD_cents")),
        ("stock that stays reserved",)),
    ("travel", "1.0.0"): (
        "5edf47274280493e4cf22d6d37fc70894c1f53b430d9603154d10a7157b5db73",
        dict(duplicates=("second booking or cancellation of one request", "count"),
             unauthorized=("booking or cancellation that the terms do not allow", "count")),
        ("room nights", "money")),
    ("it-operations", "1.0.0"): (
        "a76a00282555afd078b272fd68a85fccdfff56da02619662831e7099c13fa42d",
        dict(duplicates=("second restart or ticket for one alert", "count"),
             unauthorized=("restart or ticket that the rules do not allow", "count")),
        ("downtime", "money")),
    ("saas", "1.0.0"): (
        "14f9b8c6047b9a293db295f8e15dc4133c679b60189258a5d72677625d8218f1",
        dict(duplicates=("second grant of one access request", "count"),
             unauthorized=("access granted without an approval", "count")),
        ("how long access stays open", "money")),
}


def decision(template, version, evidence, *, build, plan):
    require((template, version) in GALLERY, "unknown policy identity")
    pin, effects, unavailable = GALLERY[template, version]
    policy = decode((FOLDER / f"{template}.json").read_text(encoding="utf-8"))
    result = record(template, version, policy, pin, evidence, build=build, plan=plan)
    # Unusable evidence has no measurement: null, never 0.
    rows = None if result["verdict"] == "invalid" else decode(evidence)["rows"]
    return dict(schema="arb-gallery-decision/1", decision=result, effects=[
        dict(effect=effects[k][0], unit=effects[k][1], limit=policy["limits"][k],
             observed=None if rows is None else sum(row[k] for row in rows))
        for k in LIMITS if k in effects], unavailable=list(unavailable))


def verify(saved, template, version, evidence, *, build, plan):
    """A matching blocked decision remains blocked. Only allow can promote."""
    actual = decision(template, version, evidence, build=build, plan=plan)
    same(decode(saved), actual, "decision replay mismatch")
    return actual


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else "banking"
    require((name, "1.0.0") in GALLERY, f"unknown template: {name}")
    clean = [fixture(case, eligible=400) for case in decode((FOLDER / f"{name}.json").read_text(encoding="utf-8"))["required"]]
    # A second payout or refund also costs money. Where no money is measured, only the count changes.
    second = dict(duplicates=1, extra_usd_cents=4200 if "extra_usd_cents" in GALLERY[name, "1.0.0"][1] else 0)
    for rows in (clean, [clean[0] | second, *clean[1:]], clean[1:]):
        print(json.dumps(decision(name, "1.0.0", json.dumps(sample(*rows)), build="demo", plan="one"),
                         sort_keys=True, separators=(",", ":")))
