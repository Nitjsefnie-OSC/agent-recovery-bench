"""Example release policies for one industry each, with a pinned identity.

Run python -m examples.policy_gallery to print the banking decision for clean
evidence, a second payout and a missing case. Copy a template and pin your own
digest to adapt it. The inputs are invented. A pass is no regulatory approval.
"""
import json
from pathlib import Path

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
    clean = fixture("expense", eligible=400)
    for rows in ([clean], [clean | dict(duplicates=1, extra_usd_cents=4200)], []):
        print(json.dumps(decision("banking", "1.0.0", json.dumps(sample(*rows)), build="demo", plan="one"),
                         sort_keys=True, separators=(",", ":")))
