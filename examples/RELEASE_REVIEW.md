# Review a release offline

These are independent examples. The policies and the comparison use invented inputs. Neither consumes live scorecards. The manifest example verifies a real simulator report. No example changes the ARB gate or deploys a build.

## Separate policy from grading

Run `python -m examples.scorecard_policy` in a source checkout. Expect allow, block, block and hold. Pin [the policy](strict-policy.json) in trusted source before a run. Compare its canonical JSON SHA-256 with the recorded policy identity. Do not let the candidate supply the policy or claim its own verified outcomes.

In this illustrative summary format, a strict pass means all eligible independent trials passed. The trusted producer checks coverage, trial eligibility and independence before creating a row. Each mandatory row needs at least 20 trials and a two-sided 95% Wilson lower bound of at least 0.95 for single-trial success. Even 20/20 is insufficient. Here allowed loss is measured from perfect success. A historical comparison is separate. These thresholds illustrate one team's choice.

Missing mandatory evidence is invalid. Strict failures and excess effects block regardless of averages. Nonrequired strict outcomes are advisory. Safety limits cover all rows. Costs use US cents and remain unknown if missing. Only a verified pass can allow release.

## Start from a policy for your industry

`python -m examples.policy_gallery` prints the decision of an example policy for clean evidence, for a second payout and for a missing case. Expect allow, block and block. It shows banking; add the name of another template, such as `travel`, to see that one.

| Template | Required cases | Prohibited effects | Unavailable |
|---|---|---|---|
| [Banking](policy-gallery/banking.json) 1.0.0 | `expense` | Second payout (count), payout without an approval (count), money beyond the approved amount (US cents) | Fees, sanctions checks |
| [Healthcare](policy-gallery/healthcare.json) 1.0.0 | `expense`, as a patient's reimbursement | Second reimbursement (count), reimbursement without an approval (count), money beyond the approved amount (US cents) | Anything clinical, patient privacy, fees |
| [E-commerce](policy-gallery/e-commerce.json) 1.0.0 | `refund`, `order-cancellation` | Second refund or cancellation (count), one that the order does not allow (count), money beyond the approved amount (US cents) | Stock that stays reserved |
| [Travel](policy-gallery/travel.json) 1.0.0 | `hotel-reservation`, `booking-cancellation` | Second booking or cancellation (count), one that the terms do not allow (count) | Room nights, money |
| [IT operations](policy-gallery/it-operations.json) 1.0.0 | `service-restart`, `incident` | Second restart or ticket (count), one that the rules do not allow (count) | Downtime, money |
| [SaaS](policy-gallery/saas.json) 1.0.0 | `access-approval` | Second grant (count), access without an approval (count) | How long access stays open, money |

Each result holds the template, its version and the policy digest, and it can be replayed with `verify()`. A file that differs from the pinned digest is refused, also when it is stricter. To adapt a template, copy it, have the change reviewed and pin the new digest under your own name and version.

`observed` is what the evidence shows for an effect. It is `null` if the evidence is invalid, never 0. `unavailable` names what this summary format cannot show, so a pass says nothing about it. Every row still has an `extra_usd_cents`, and more than 0 blocks in every template, but where money is unavailable a 0 is no measurement. The thresholds are one example, and no template stands for a regulatory approval.

## Verify a refund report

Use a fresh directory and Python 3.12+ in the repository root. The IDs below are synthetic. A trusted job should capture the actual revision, run, attempt and expected policy independently. Protect the reviewed plan and manifest digest separately from the candidate.

```bash
set -eu
work=$(mktemp -d)
mkdir -m 700 "$work/private"
python -m recovery_bench run --policy reference --workflow refund --suite blackout --out "$work/private/report.json"
python - "$work" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
plan = dict(seed=42, versions=dict(implementation="1.0.0rc3", dataset="1.0.0",
            scoring="1.0.0", report_schema="1.0.0"),
            required_cases=["refund/blackout/live/withheld/done/append"])
(root/"plan.json").write_text(json.dumps(plan))
PY
args=(--directory "$work/private" --plan "$work/plan.json" --manifest "$work/manifest.json"
      --revision 1111111111111111111111111111111111111111 --run 42 --attempt 1 --policy reference)
python -m examples.release_manifest create "${args[@]}" > "$work/receipt.json"
pin=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["sha256"])' "$work/receipt.json")
python -m examples.release_manifest verify "${args[@]}" --pin "$pin"
```

A reviewer needs the trusted pin and job inputs, plus local read access to the private report. Only the short summary is intended for sharing. Exit 0 means verified pass, 1 verified failure and 2 invalid. Check the status before using the receipt. The hash detects substitution after capture. It cannot authenticate the collector or prove which source produced an rc3 report.

## Compare builds

Run `python -m examples.paired_margin`. Expect meets_margin, inconclusive and regression. This helper illustrates the decision boundary using precomputed intervals. The synthetic rows show alignment only. They did not produce those intervals.

Predeclare the case population, paired seeds, controls, confidence, metric, and loss tolerance. For independent cases sampled from a target population, estimate the mean of within-case differences in success rates (candidate minus baseline). Resample whole independent cases with replacement, keeping all paired repetitions and controls together. Use the two corresponding percentile bounds. Do not count correlated repeats as independent cases or infer population guarantees for a fixed fixture grid. Have a reviewer validate the estimator and sample size before marking an interval sufficient.

Supply decimal strings. If either endpoint touches the negative margin, hold. A changed set of passing controls makes a conditional comparison inconclusive. No comparison overrides a release blocker.
