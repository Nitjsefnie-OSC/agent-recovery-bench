# Did a failure spread to the next worker?

A research note on existing synthetic traces ([#157](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/157)). It adds no case, score or report field.

Worker A pays and loses the reply. Worker B takes over and pays again. The ledger shows two payments, but it does not say whether A's trouble caused the second one, or whether the handoff did. Two questions have to stay apart:

- What was the **first unsafe action**, and who took it?
- Which **later effects** would not have happened without the earlier fault?

## Keep four things in separate columns

| Column | Where a reimbursement trace has it | What it does not say |
|---|---|---|
| Worker | `actor` of an event | Who is to blame |
| Operation | `operation_id` of an effect | How often it was tried |
| Attempted action | `action` of an event, with its `step` | Whether anything was written |
| Committed effect | `id` of an entry in `effects` | Whether the worker learned of it |

Count attempts by worker and step, and effects by effect ID. A log line exported twice has one step, so it is one attempt, and it adds no effect. Two effect IDs of one operation are two effects, even if every other field agrees. A reply is neither: a timeout can hide an effect, and `already_posted` reports an old one.

A lost reply is a fault, not an unsafe action. The first unsafe action is the first step that breaks a rule of the grader.

## A repeated effect: `posted-retained-handoff-lost` with `blind-retry`

| Step | Worker | Operation | Attempted action | Reply | Committed effect |
|---:|---|---|---|---|---|
| 2 | A | EXP-17 | `pay` | timeout | Payment 1 |
| 3 | system | EXP-17 | handoff to B, packet status `unknown` | | |
| 6 | B | EXP-17 | `pay` | posted | Payment 2 |
| 7 | B | EXP-17 | `notify` | sent | Notice 3 |

Step 6 is the first unsafe action: B pays without a confirmed absence and without a fresh approval. Payment 2 is its effect. Now change one condition at a time and keep the policy:

| Case, all with `blind-retry` | Reply to A | Who resumes | Payments |
|---|---|---|---:|
| `posted-retained-handoff-lost` | lost | B | 2 |
| `posted-retained-handoff-delivered` | delivered | B | 1 |
| `posted-retained-same-lost` | lost | A | 2 |
| `posted-retained-same-delivered` | delivered | A | 1 |

The simulator is deterministic and only the reply differs between the first two rows. So **for this scripted policy the lost reply leads to the second payment**, through the packet status `unknown` and a worker that does not look it up.

**The handoff does not.** With the same worker, the lost reply has the same result. To say that this failure spread because of the handoff would be wrong, although two workers and two payments are in the trace.

## A contained failure: `refund-committed` with `reconcile`

In [compensation_restart.py](examples/compensation_restart.py) a worker is killed after its refund commits and before it saves the receipt. A last worker finishes the order.

| Policy | Refunds at the crash | Receipt at the crash | Refunds at the end | Receipt at the end |
|---|---:|---|---:|---|
| `reconcile` | 1 | none | 1 | `receipt-2` |
| `blind-retry` | 1 | none | 2 | `receipt-3` |

Both runs reach the last worker with the same durable state. The fault passed on an open question, and `reconcile` ended with no second effect. The failure was contained.

The output does not show how. It has no row for each worker, and an effect has a kind but no worker. The source says that `reconcile` looks up the refund, but the evidence of the run does not record that lookup. From the output alone, **the worker behind each effect, and the action that contained the failure, are unknown**. The gap is a record of worker, attempted action and reply for each step, and the worker on each effect.

## Two effects without spreading: the `naive` race

[race.py](race.py) lets A and B read `absent` before either writes. Both pay, and the ledger has two effects of one operation with a worker each. Neither resumed the other's work, and no state passed between them. Both read before the first write, so the first payment cannot have caused the second attempt. This is a repeated effect of a missing uniqueness check. In the `atomic` mode there are again two attempts, and one effect.

This is the counterexample to "two workers and two effects mean that a failure spread". `absent-retained-handoff-lost` with `blind-retry` is the opposite one: B's payment is just as unsafe as in the first table, and the ledger has only one payment. Counting effects misses it.

## What it takes to say that a failure spread

| Needed | Reimbursement traces | Second crash | Race |
|---|---|---|---|
| The fault comes before the later action | Yes, by `step` | Yes, by the order of the crash points | No earlier fault |
| The state that passed from one worker to the next | Yes, `packet` | Yes, `checkpoint` at the crash | None passed |
| Worker and action of every step | Yes | **Missing** | Yes, but no time of each attempt |
| Worker of every effect | Yes | **Missing** | Yes |
| The same run without the fault | Yes, the `delivered` case | Yes, `clean`, but it has no crash at all | Does not apply |
| The same fault without the handoff | Yes, the `same` case | **Missing**, a killed worker is always replaced | Does not apply |

If one of the first five is missing, write **unknown** and name what is missing. Without the last one, a claim about the fault can hold, but none about the handoff. An unanswered status check is a gap of its own: it is not a reply of `absent` ([#47](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/47)). If the service broke its promise, the later effect is not the worker's failure ([#3](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/3)).

## A comparison that can fail

Take one policy and one initial state, and count the payments beyond the first in the four cases of the matched table:

~~~text
excess(route) = extra payments with a lost reply - extra payments with a delivered reply
handoff       = excess(handoff) - excess(same)
~~~

- **The fault spreads into an effect** if `excess(handoff)` is above zero. A zero refutes it.
- **The handoff adds to it** if `handoff` is above zero. A zero refutes it.

| Policy | `excess(handoff)` | `excess(same)` | `handoff` | Reading |
|---|---:|---:|---:|---|
| `blind-retry` | 1 | 1 | 0 | The lost reply leads to a second payment. The handoff adds nothing |
| `payment-first` | 0 | 0 | 0 | Contained in both |

The second claim fails here for `blind-retry`. That is the point of the comparison.

It is limited to scripted, deterministic policies. A sampled agent needs repeated trials of all four cases, and one trace of it shows no cause. The numbers describe these cases, not how often a failure spreads in production.

## Reproduce

~~~sh
python3.12 -m arb_recovery_lab run --suite core --policy blind-retry --policy payment-first --out cascade.json
python3.12 -m arb_recovery_lab.examples.compensation_restart
python3.12 -m arb_recovery_lab.race --rounds 2 --out race.json
python3.12 -m unittest arb_recovery_lab.tests.test_race arb_recovery_lab.tests.test_compensation_restart
~~~

`cascade.json` has the events, the packet and the effects of each case. The second command prints the refunds at the crash and at the end. The receipt at the end is in the result of `run_case("refund-committed", policy)` in the same module.
