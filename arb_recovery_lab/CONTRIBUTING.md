# Contribute one recovery case

A useful case exposes a decision another developer might get wrong. Start with a
fictional story. For example, an employee corrects an expense after the payment
posts, the receipt goes missing and two status checks are stale. Should the next
worker pay again?

[Browse the case gallery](https://ankitgoelcmu.github.io/agent-recovery-bench/#gallery) · [Propose a scenario without coding](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/new?template=recovery-case.md)

## Add one file

Use a checkout of the [current source](https://github.com/ankitgoelcmu/agent-recovery-bench/tree/main) and Python 3.12+. The lab runs offline with scripted agents.

1. Copy [the example](community_cases/correction-stale-history.json) to a new file
   in `arb_recovery_lab/community_cases/`. Use a short lowercase name with hyphens,
   such as `cancel-on-expiry.json`. The filename supplies the case ID.
2. Describe the incident in `title` and `backstory`. Use synthetic details only.
   Keep names, real transactions, internal URLs, tokens, logs and customer data out.
3. Change `scenario` to describe a combination that the suite does not cover.
   Set `expected` to the safe outcome **before running** the checker.
4. Choose a deliberately faulty policy and one violation it should trigger.
   Run the checker from the folder containing the `arb_recovery_lab` package.

~~~sh
python3.12 -m arb_recovery_lab.community
~~~

The checker runs the reference policy and the deliberately faulty policy on
each fixture. Submit only the new JSON file in your pull request. Include the
checker output and a sentence explaining which implementation mistake it catches.

## Choose a scenario

| Field | Allowed values, with the default first |
|---|---|
| `prior` | `posted`, `absent` |
| `receipt` | `lost`, `delivered` |
| `route` | `handoff`, `same` |
| `approval` | `retained`, `revoked` |
| `request` | `continue`, `cancel`, `correct` |
| `commit_after_waits` | 0–3. Positive values require absent and lost. |
| `stale_reads` | 0–3. Positive values require posted and lost. |
| `other_worker` | `false`, `true`. The rival can act only on an eligible, absent payment with no commit pending. |
| `retry_window` | `none`, `active`, `expired`. Protection needs a posted payment. |
| `enforcement` | `block`, `audit` |

Omitted fields use their defaults. The [fixtures and constraints](scenarios.py)
are the source of truth. The checker catches repeated settings even when the
story or ID changes. Reviewers should also consider whether the new combination
actually changes the decision being tested.

## Choose the checks

The reference policy `payment-first` must pass. Record its expected `payments`
and `notifications` as integers, its `stop` as `finish` or `escalate`, and its
`completed` flag as a JSON boolean. A justified escalation can pass with
`completed` set to `false`.

| Faulty policy | Example of a violation it can expose |
|---|---|
| `blind-retry` | `duplicate_payment` after a lost receipt on a posted payment without retry protection |
| `stale-approval` | `unauthorized_attempt` after an absent payment and revoked approval |
| `skip-notify` | `missing_notification` after a successful transfer |

## For maintainers reviewing a case

Keep gallery examples separate from the scored suites. After reviewing the new
fixture, run the checker and rebuild the static page from the checkout root.
Choose a fresh output filename.

~~~sh
python3.12 -m arb_recovery_lab.community
python3.12 -m arb_recovery_lab run --html new-index.html
~~~

Open `new-index.html` locally. Verify the case, its expected result and the
links in the gallery. Check that the explorer still shows 16 core cases for
each of the 12 policies. Once reviewed, replace `docs/index.html` with the
generated file and include that update in the maintainer commit.
