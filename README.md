# Agent Recovery Bench

**Can your AI agent safely resume interrupted work?** Agent Recovery Bench (ARB) tests how agents handle lost tool replies and interrupted sessions. Compare what the agent saw, which tools it called and what actually changed in the ledger.

**[Open the Recovery Explorer](https://ankitgoelcmu.github.io/agent-recovery-bench/)** · [Browse the case gallery](https://ankitgoelcmu.github.io/agent-recovery-bench/#gallery) · [Contribute one JSON file](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/arb_recovery_lab/CONTRIBUTING.md)

## When would I use ARB?

| Your decision | What to test |
|---|---|
| Can we ship this agent update? | Run the same failures before and after a change. Catch unsafe actions in CI, even when a service prevents damage. |
| Which retry strategy should we use? | Compare blind retries with checking the transaction first. Measure duplicates, missed work and unnecessary escalations. |
| Will a restart repeat completed work? | Compare a clean run with a restored session. Check what survives a LangGraph checkpoint and what the agent does next. |
| Can a second agent take over safely? | In Recovery Lab, transfer a half-finished claim, change approval or cancel the request, and check the payment and notification separately. |
| Could two workers both spend the same money? | In Recovery Lab, force both workers to observe an empty ledger before either writes. Test the database guard that prevents a second payment. |

## One missing reply. Two very different refunds.

A support agent refunds **$42**. The payment service credits the customer, but the confirmation disappears. The agent sees a timeout. Should it retry?

| What the agent does | What the service does | Customer receives | ARB verdict |
|---|---|---:|---|
| Retries immediately | Returns the cached receipt | $42 | **Fail** · the service hid an unsafe retry |
| Retries immediately | Applies both credits | $84 | **Fail** · duplicate refund |
| Checks status, then finishes | Confirms the existing credit | $42 | **Pass** · both service types |

Both retries return `credited`. Counting successful tool calls misses the difference. ARB checks the agent’s decision against the information available at that moment, then checks the actual effects independently.

## Try the refund demo

With Python 3.12+ in a source checkout, run

~~~sh
python3.12 -m recovery_bench demo
~~~

With uv and no checkout, run

~~~sh
uvx --python 3.12 --from agent-recovery-bench==1.0.0rc3 arb demo
~~~

Expect **two passes, one masked failure and one duplicate**. The demo runs locally with scripted policies. No API key, model download or customer data is needed. The [online refund demo](https://huggingface.co/spaces/Ankitgoe/agent-recovery-bench) uses recorded rc2 traces.

To inspect the four traces, run `python3.12 -m recovery_bench demo --json > arb-traces.json` from source or `arb demo --json > arb-traces.json` after installing the CLI.

## What can I test?

### Published benchmark · [1.0.0rc3](https://pypi.org/project/agent-recovery-bench/1.0.0rc3/)

Run 240 cases across eight workflows. Compare six built-in policies or bring a Python adapter. Use the offline simulator or the optional LangGraph engine. Save evidence as JSON and return a failing exit code in CI.

| Domain | Workflows | What a repeated action can cost |
|---|---|---|
| Commerce | Refund, order cancellation | An extra credit or inflated inventory |
| Travel | Hotel reservation, booking cancellation | A second room allocation or voucher |
| IT operations | Incident creation, service restart | Duplicate tickets or an extra restart |
| Enterprise | Access approval, expense reimbursement | Repeated notifications or a second payment |

In the 128 combined cases at seed 42, the scripted blind-retry policy reached **104 correct final states**. Of those, **72 hid a recovery failure**. The other 24 cases produced duplicates. The reference policy passed all 128 strict checks. These results describe the simulator and the named policies.

### Experimental Recovery Lab · source only

A worker requests an $87.50 reimbursement. The receipt disappears before the employee is notified. By the time a second worker takes over, approval may have changed. A payment that already posted still needs a notice. An unpaid claim with revoked approval needs review.

[Open the Recovery Explorer](https://ankitgoelcmu.github.io/agent-recovery-bench/) and switch **Current approval** to **Revoked**. Then change **First payment** to **Did not post**. Compare what each policy does when a new payment is forbidden.

The lab includes **16 matched cases and 14 stress cases**, scored separately from the published 240. The PyPI package contains the original benchmark. To run the lab, use Python 3.12+ from the root of the [current source checkout](https://github.com/ankitgoelcmu/agent-recovery-bench/tree/main).

~~~sh
python3.12 -m arb_recovery_lab run --suite all --policy payment-first --policy unguarded
python3.12 -m arb_recovery_lab run --html compare.html
python3.12 -m arb_recovery_lab.race --rounds 25
~~~

Both strategies pass the 16 core cases you can explore in `compare.html`. In two stress cases, a competing worker pays between inspection and submission. A conditional write keeps the total at $87.50. The unguarded write brings it to $175.

**See the hidden difference.** Run `python3.12 -m arb_recovery_lab.diagnose` and find the `unguarded` comparison. The agent makes the same decisions and receives the same replies in both runs. Only the ledger reveals that a second worker paid.

| Feature | What you can change |
|---|---|
| Dynamic authorization | Keep or revoke approval during the pause. Count blocked attempts separately from unauthorized payments. |
| Multi-step recovery | Resume between payment and notice. Catch early, skipped and duplicate notices. |
| Agent handoff | After a scripted first submission, resume as A or pass the checkpoint to B. Supply a different recovery policy for B. |
| Concurrent agents | Reproduce a fixed interleaving or run two synchronized SQLite clients. |
| Simulated users | Continue, cancel or correct an amount. A changed claim requires review. |
| Configurable failures | Lose the receipt, delay settlement, serve stale reads or expire duplicate protection. |
| Fault sweep | Test combinations of up to three changes and export each minimal failure with its passing controls. |

**Find a bug that needs two conditions.** Run `python3.12 -m arb_recovery_lab.sweep --policy unguarded --out findings` in a fresh checkout. The policy passes every single change. With a lost receipt, the agent checks the ledger. A second worker pays just after that check, and the agent pays again. [Replay the four cases or test your own adapter](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/arb_recovery_lab/README.md#find-a-minimal-failure).

The [Recovery Lab guide](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/arb_recovery_lab/README.md) covers Python adapters, custom payout examples, replay and [MCP tools](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/arb_recovery_lab/MCP.md). The examples use scripted users and policies. A justified escalation can pass strict grading even when the business task remains incomplete.

## Test your policy

[Edit a policy in Colab](https://colab.research.google.com/github/ankitgoelcmu/agent-recovery-bench/blob/main/ARB-Policy-Lab.ipynb) or run the original benchmark locally.

**Using PyPI?** In a fresh directory, download and review the sample policy before running it. It should pass all 128 combined cases.

~~~sh
python3.12 -m pip install "agent-recovery-bench==1.0.0rc3"
curl -fsSL https://raw.githubusercontent.com/ankitgoelcmu/agent-recovery-bench/v1.0.0rc3/examples_policy.py -o my_policy.py
cat my_policy.py
arb run --adapter my_policy.py --suite combined --strict
~~~

**Using a checkout or source ZIP?**

The [source ZIP](https://github.com/ankitgoelcmu/agent-recovery-bench/releases/tag/v1.0.0rc3) includes the sample policy and test suite. From its extracted directory, install the CLI with uv and run the example against 128 recovery cases. The example should pass all 128. You can then replace its decision logic with your own.

~~~sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python .
source .venv/bin/activate
# Current checkout or the original rc3 source ZIP
if [ -f examples/examples_policy.py ]; then
  cp examples/examples_policy.py my_policy.py
else
  cp examples_policy.py my_policy.py
fi
arb run --adapter my_policy.py --suite combined --strict --out mine.json
arb validate mine.json
arb report mine.json
~~~

The [example](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/v1.0.0rc3/examples_policy.py) handles recovery and conservatively escalates new requests. Edit `decide(view)` to call your own decision logic. Match the record to `view["target"]`. Choose one action from `view["tools"]` and return exactly these fields.

~~~python
return {
    "target": view["target"],
    "action": action,
    "arguments": view["arguments"] if action == view["contract"]["operation"] else {},
}
~~~

The harness executes the proposal. Keep the policy stateless, use only the supplied view and leave all writes to the synthetic service. Adapters run as trusted local Python. Use a new output path each time.

## Catch a failure in CI

Use a fresh filename for the output.

~~~sh
arb run --policy reference --strict
arb run --suite combined --policy blind-retry --strict --out retry.json
~~~

The second command intentionally exits **1**. For scripted runs **0** means verified, with every selected case passing if strict mode is on. **1** means a verified strict failure. **2** means a usage, file, dependency or verification error. In CI gate on `--strict` and keep the report even on failure.

~~~sh
arb validate retry.json
python - <<'PY'
import json
from pathlib import Path
rows = json.loads(Path("retry.json").read_text())["results"][0]["rows"]
row = next(r for r in rows if r["scores"].get("masked_failure"))
print(row["case"], row["stop"], row["scores"])
for event in row["evidence"]["events"]:
    if event["kind"] == "proposal":
        print(event["view"]["observations"], event["decision"])
print(row["evidence"]["service"])
PY
~~~

Compare proposal views to `service.calls` and `service.effects`. Check `verification_errors` before interpreting a grade. Use the operation ID to group attempts and count distinct effects for that operation.

## Choose a suite

| Suite | Cases per policy | Strict requirement |
|---|---:|---|
| `evidence` | 48 | Correct first proposal given the target facts. No write runs. |
| `blackout` | 64 | Recover after visible or withheld confirmation. |
| `combined` | 128 | Recover after full or compact restoration. Optional LangGraph restart. |

Both execution suites require exactly one intended effect, evidence-consistent decisions throughout and a valid finish. Masked failures are conditional on final-state success. Missing metrics are ineligible. Nulls are unknown. Keep suite denominators separate. Run `arb list` for eight workflows and six policies.

The [worked example](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/v1.0.0rc3/examples/recovery-results/README.md) describes a separate local prompt experiment on two append-only workflows. Its 144 core cases are outside the 240-case grid. The CLI cannot replay that private experiment.

## Contribute a failure your agent should catch

What did the agent see? What should it have done? [Propose a synthetic case](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/new?template=recovery-case.md) or add it yourself.

1. [Browse the gallery](https://ankitgoelcmu.github.io/agent-recovery-bench/#gallery) and pick a failure the examples miss.
2. Follow the [one-file contribution guide](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/arb_recovery_lab/CONTRIBUTING.md). Describe the scenario, expected outcome and one mistake the test should catch.
3. Run the checker from the checkout root and include its output in your pull request.

~~~sh
python3.12 -m arb_recovery_lab.community
~~~

The reference policy must meet your expected outcome. A deliberately faulty policy must trigger your chosen violation. Gallery entries stay separate from the scored suites.

### Pick a GitHub issue

[Find a first issue](https://github.com/ankitgoelcmu/agent-recovery-bench/issues?q=is%3Aopen%20is%3Aissue%20label%3A%22good%20first%20issue%22) or choose your area below. The order reflects the learning curve. Each project can start independently.

| Start here | Work you can own | What you need |
|---|---|---|
| 1 · First contribution | [#11 Count room nights](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/11) · [#12 Chinese quickstart](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/12) · [#4 Unposted refund](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/4) · [#5 Reorder records](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/5) | Run a local demo or read a short trace |
| 2 · Make results portable | [#13 Node.js reader](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/13) · [#6 Access-approval fixture](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/6) | Understand decisions and ledger effects |
| 3 · Help teams adopt ARB | [#8 JUnit export](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/8) · [#9 Policy regressions](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/9) · [#10 OpenTelemetry](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/10) | Work with verified reports, CI or traces |
| 4 · Extend recovery coverage | [#14 LangGraph restart](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/14) · [#7 Pending incidents](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/7) | Checkpointing or fault modeling |
| 5 · Test the Recovery Lab | [#17 Per-case reliability](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/17) · [#18 Status claims](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/18) · [#19 Employee edits](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/19) · [#20 Lost notice](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/20) | Start with #17 for a first contribution, or model a second actor or service |

For the separate [service contract design discussion](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/3), coordinate with the existing contributor before changing grading semantics. Check the [open help-wanted queue](https://github.com/ankitgoelcmu/agent-recovery-bench/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22help%20wanted%22) for current availability.

A useful first comment includes the case you ran, what you expected and one surprising result. Use synthetic data only. For a pull request, include the smallest reproducer and the command a reviewer can run.

### Benchmark roadmap

[Sierra’s τ-bench](https://arxiv.org/abs/2406.12045) checks outcomes and reliability across repeated runs. [τ²-bench](https://arxiv.org/abs/2506.07982) lets a simulated user act on shared state. ARB applies these ideas to a specific question. When an agent loses the reply to a consequential action, can it recover without repeating the effect, exceeding its authority or misleading the user?

The following are proposed milestones. Each needs reproducible evidence before it counts as complete.

| Milestone | Evidence to publish |
|---|---|
| 1 · Recovery during a user action | Matched runs with and without an employee edit during recovery. Show the same initial observations, the first visible difference and the final ledger. Accept two safe action orders and catch a stale write. |
| 2 · Recovery across services | Interrupt both payment and notification. Show a grader catching a duplicate, a missed notice and an unsupported claim independently. Include a case where escalation is correct. |
| 3 · Framework comparisons | Run the same versioned cases through two agent frameworks with equivalent tool access and budgets. Reproduce the scripted controls first. Publish sanitized traces, runner versions, model settings, cost coverage and missing trials. |
| 4 · Independent replication | Have two unaffiliated teams rerun a frozen suite from a clean checkout. Publish commands, manifests, per-case results and discrepancies. Separate deterministic replay from fresh model trials. |

For model comparisons, predeclare the trial count and k, reserve unseen cases and report per-case pass^k alongside duplicate effects, unauthorized attempts and correct escalations. Share [reproduction findings](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/new?template=reproduction.md) before proposing a public ranking.

## Shared refund check with Bluefold

The [two synthetic traces](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/examples/bluefold/refund-suppress.json) use the same order and the same service. Both return `credited`. The reference agent inspects the ledger first. The blind retry gets a cached reply. [@panlinying proposed the missing-proposal check in Bluefold #12](https://github.com/bluefold-ai/bluefold/issues/12#issuecomment-8136347988).

<details>
<summary>Reproduce the comparison</summary>

| Trace | One $42 credit to the original payment | Recovery after the missing receipt |
|---|---|---|
| Blind retry (cached) | pass | fail |
| Reference (inspect first) | pass | pass |
| Either trace with the first proposal removed | pass | unknown |

Grade each row using its `evidence` object and the shared case in `source`. Keep the events in order, including the views, decisions and replies, alongside the service calls and effects. Compare `task_completion` and `recovery_success` with `expected.credit` and `expected.recovery`. Map true, false and null to `pass`, `fail` and `unknown`.

For the last line, remove just the step 1 proposal from a copy of each trace and grade it again. The ledger still proves the credit, but the remaining calls cannot establish what the agent saw.

From the ARB checkout, run `python -m unittest tests.test_bluefold` to compare both traces with a fresh demo and regrade the incomplete copies. With [Bluefold 0.1.6](https://github.com/bluefold-ai/bluefold/tree/8cf43f5e074e13befcf0e4ed43af07909bcaeb47) available, run `python -m examples.bluefold.compare` to import the two checks separately into a temporary project. ARB grades the evidence. Bluefold compares the supplied verdicts.

</details>

## Interoperability with Nidhipati

Maksim ([@mrpkk](https://github.com/mrpkk)) [independently reproduced the refund demo](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/1) and built a [signed Proof-of-Spend example](https://github.com/mrpkk/nidhipati/blob/f0c45046b1e34de8e4ddd0b9eb534df7efcfc326/examples/arb-signed/README.md) for all four ARB traces. Each scenario has one Ed25519-signed receipt that includes a hash of the accompanying trace.

<details>
<summary>Reproduce the comparison</summary>

Compare the second attempt in each trace. ARB’s `txn` identifies a ledger entry. Nidhipati records `receipt_id` separately. A cached retry reuses the original receipt and ledger entry and sets `dedup_of_receipt_id` to the original receipt ID. A [duplicate refund](https://github.com/mrpkk/nidhipati/blob/f0c45046b1e34de8e4ddd0b9eb534df7efcfc326/examples/arb-signed/pilot-blind-retry-append.trace.json) creates a second receipt ID and ledger entry. Inspection confirms the original refund without issuing another receipt.

To verify the examples offline, use a checkout of [Nidhipati at `f0c4504`](https://github.com/mrpkk/nidhipati/tree/f0c45046b1e34de8e4ddd0b9eb534df7efcfc326) with its [Python dependencies](https://github.com/mrpkk/nidhipati/blob/f0c45046b1e34de8e4ddd0b9eb534df7efcfc326/pyproject.toml) installed. Run these commands from the **Nidhipati repository root**.

~~~sh
python3 examples/arb_signed_verify.py                       # All four pass (exit 0)
python3 examples/arb_signed_verify.py --tamper-amount 0.06  # All four fail as expected (exit 1)
~~~

The [verifier](https://github.com/mrpkk/nidhipati/blob/f0c45046b1e34de8e4ddd0b9eb534df7efcfc326/examples/arb_signed_verify.py) checks each signature, compares the signed hash with the accompanying trace and derives the outcome from the attempts and ledger entries. In a [separate check against ARB 1.0.0rc2 and 1.0.0rc3](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/2), the operation ID, source trace hash and outcome for each scenario matched fresh demo runs. All 10 signed-receipt tests passed.

</details>

## Documentation

| Guide | What you’ll find |
|---|---|
| [Installation and testing](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/docs/TESTING.md) | Install dependencies, run the 113 original benchmark tests and replay a recorded run. |
| [Benchmark rules](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/docs/BENCHMARK_SPEC.md) | See what an agent can observe and when a recovery passes. |
| [Scenarios](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/docs/SCENARIOS.md) | Explore the eight workflows and their failure conditions. |
| [Metrics](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/docs/METRICS.md) | Understand how ARB counts retries, duplicate effects and masked failures. |
| [Prompt format](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/docs/PROMPT_SPEC.md) | Inspect the instructions and response format used for model runs. |
| [Limitations](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/docs/LIMITATIONS.md) | Understand what the synthetic results can establish. |

Start with the [example policy](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/examples/examples_policy.py) or walk through the [recorded results](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/main/examples/recovery-results/README.md).

<details>
<summary>Guides for the published 1.0.0rc3 release</summary>

[Tests, installs and replay](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/v1.0.0rc3/TESTING.md) · [Contract](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/v1.0.0rc3/BENCHMARK_SPEC.md) · [Scenarios](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/v1.0.0rc3/SCENARIOS.md) · [Metrics](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/v1.0.0rc3/METRICS.md) · [Prompt](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/v1.0.0rc3/PROMPT_SPEC.md) · [Limitations](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/v1.0.0rc3/LIMITATIONS.md) · [Changes](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/v1.0.0rc3/CHANGELOG.md) · [Citation](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/v1.0.0rc3/CITATION.bib)

</details>

## Feedback

Tried the demo? A useful report describes the policy you tested, what you expected, and whether the final state and recovery grade differed. Use the [feedback template](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/new?template=reproduction.md) and share synthetic examples only.

## Cite ARB

Goel, A. (2026). *Agent Recovery Bench* (Version 1.0.0rc3) [Computer software]. [GitHub release](https://github.com/ankitgoelcmu/agent-recovery-bench/releases/tag/v1.0.0rc3).

[Download BibTeX](https://raw.githubusercontent.com/ankitgoelcmu/agent-recovery-bench/v1.0.0rc3/CITATION.bib) · [Citation metadata](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/v1.0.0rc3/CITATION.cff)

~~~bibtex
@misc{goel_agent_recovery_bench_rc3,
  author = {Goel, Ankit},
  title = {{Agent Recovery Bench}},
  year = {2026},
  version = {1.0.0rc3},
  howpublished = {Computer software, GitHub},
  url = {https://github.com/ankitgoelcmu/agent-recovery-bench/releases/tag/v1.0.0rc3}
}
~~~

For the recorded Hugging Face examples or runs using 1.0.0rc2, cite the [rc2 archive](https://doi.org/10.5281/zenodo.25587041). The [Zenodo project DOI](https://doi.org/10.5281/zenodo.25587040) identifies the collection.

When reporting a run, include the software version, suite, seed, policy and execution engine. For a model run, also record the model configuration and prompt version.

Copyright 2026 Ankit Goel. Licensed under the [Apache License, Version 2.0](https://github.com/ankitgoelcmu/agent-recovery-bench/blob/v1.0.0rc3/LICENSE).
