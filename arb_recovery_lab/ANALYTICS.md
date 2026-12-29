# Comparing recovery policies locally

Run the evidence verifier before interpreting a comparison. The Python functions
`summarize(report, k=2)` and `board(report, k=2)` in `arb_recovery_lab.analytics`
accept one combined report. The first returns JSON-compatible records in manifest order.
The second returns Markdown ordered by strict passes, then fewer unauthorized effects,
fewer unauthorized attempts and policy name. Neither publishes results.

## What makes two runs comparable?

Use the same task version, case set, fault schedule, policy inputs, action budget and
grader across policies. Keep model version, sampling configuration, tool prices and
timing boundaries with the run. The report must include every policy × case × trial
combination exactly once, with trials numbered from 1. A missing row, invalid metric,
or inconsistent case definition invalidates the comparison. The checker cannot
detect a deliberately trimmed manifest. Confirm the case list against the frozen
suite [before accepting a submission](#check-a-submission-before-comparing-it). An unavailable run should be disclosed and
investigated rather than quietly omitted.

- **Strict pass** counts the grader's passing episodes. A justified escalation can
  pass even though the employee still needs help.
- **Completed** counts completed business outcomes independently of the grade.
  An unauthorized attempt can fail the episode despite a correct final state.
- **New failures** uses delivered trials that passed as the denominator. It counts
  how many paired lost-receipt trials failed. Match trial, prior status, approval,
  route and optional pair ID. This contrast requires identical conditions except
  for receipt delivery. Incomplete or ambiguous pairs yield an unavailable result.
  A denominator of zero appears as a dash.
- **Unauthorized attempts and effects** are counts of actions. Duplicate payment
  and notice columns count episodes with multiple entries in the respective ledger.

## Reliability across repeated trials

For each case, sample the same agent independently n times with fresh state. If s
trials passed, estimate the probability of success on **all k trials** as
`C(s, k) / C(n, k)`. A case with fewer than k successes contributes zero. Average
these fractions equally across cases. For example, two cases with three and one
successes from three trials each yield pass^2 of 50%, despite a single-trial
pass rate of 4/6. Pooling across cases would change the question.

Only reports declaring `trial_kind="sampled"` with at least k trials per case get
this estimate. That declaration is the operator's assertion. The code cannot prove
sampling independence or detect reused model outputs. Repeated scripted checks
and replays remain ineligible even if they produce identical passing results.
The preview does not estimate statistical significance.

### Inspect one case at a time

For a verified report, print the per-policy, per-case pass^k breakdown in
manifest order with:

~~~sh
python3.12 -m arb_recovery_lab.examples.case_reliability all.json 2
~~~

Each row shows `successes`, `trials`, the exact `pass^k` fraction (or
`unavailable` for scripted runs or fewer than k trials) and the `failing trial IDs`.
The example runs `report.verify` before printing anything and reads only the
local file. To inspect a failing trial in the original report, find the row in
`report["rows"]` whose `policy`, `case` and `trial` match the printed values, then
read its `events` and `grade["violations"]`. The trial numbering starts at 1 and
maps directly to the row's `trial` field. The example never edits the report.

### Plan the trials before you pay for them

Can 40 trials show that an agent passes a case 95% of the time? No. If all 40 pass, the
lower end of the two-sided 95% [Wilson interval](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm)
is 0.912. Ask before the first model call, from the repository root:

~~~sh
python3.12 -m examples.trial_budget --budget 40 --trial-kind sampled --min-lower 0.95
~~~

~~~text
Smallest fixed sample for one case: 73/73 passes.
Its two-sided Wilson interval at 0.95 confidence: 0.950008 to 1, width 0.049992.
The budget of 40 is too small: 40/40 gives 0.912378 to 1, width 0.087622.
Sampling unit: one independent run of the agent on that case, with fresh state and fixed conditions.
Optimistic planning bound, not a power guarantee. One failure widens the interval.
Fix the number before the first trial. Do not stop early or add trials until the check passes.
~~~

`--max-width 0.08` limits the width of the interval instead and needs 45 trials. With both
limits, the larger sample counts. Exit 0 means that the budget is large enough, 1 that it
is too small and 2 that an input is invalid. Limits are compared before any rounding.

The sampling unit is one new run of the same agent on one case, with fresh state and fixed
conditions: model version, sampling settings, prompt, tools and action budget. The budget
counts trials of that case alone, so ten cases need ten times as many. Do not pool cases.
Scripted copies are refused, because they repeat one observation. So is pass^k, whose
combinations share trials. The calculation takes your word that the trials are independent.

The number assumes that every trial passes. An agent that passes 95% of the time gets
through 73 trials without a failure about 2% of the time, so a real study needs more.

### Say how far the repeats can be trusted

The example [repeat_reliability.py](examples/repeat_reliability.py) reads synthetic trial
records and shows what they support, for one build and for two:

~~~sh
python3.12 -m arb_recovery_lab.examples.repeat_reliability
~~~

| Answer | Method | What it assumes |
|---|---|---|
| Single-run pass rate of one case | Two-sided [Wilson interval](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm) | Independent trials with fresh state and fixed conditions |
| pass^k of a case, and its mean over cases with equal weight | `C(s, k) / C(n, k)`, no interval | The same. Its combinations share trials, so they are not independent observations |
| Candidate minus baseline, single-run pass rate on the same cases | [Hoeffding's inequality](https://doi.org/10.1080/01621459.1963.10500830) | Every trial of both builds is independent. The cases are a fixed list |

Five passes out of five give an interval from 0.566 to 1, so they do not show that a case
passes 95% of the time. Three passes out of four give pass^2 of 1/2.

The sampling unit of a comparison is one trial, and the result speaks about the listed
cases only, not about cases that nobody wrote. The interval holds for few trials and for
cases that always pass. For that it is wide: with C cases and n trials of each per build,
its half width at 0.95 is `sqrt(3.69 / (C * n))`, or 0.21 for 16 cases and 5 trials.
An interval that contains zero is `insufficient` evidence. That is no sign that two
builds are equal.

Scripted trials, a missing trial or a case that only one build has leave the estimate out
and give the reason. A trial ID that occurs twice is refused. The example sets no
threshold and decides nothing about a release.

## Cost and latency

Each episode's `usage` requires a nonnegative integer `tool_calls`, and either a
nonnegative finite value or JSON null for each of `latency_ms` and `cost_usd`.
The table reports the sum of tool calls, nearest-rank p50 and p95 latency and
the sum of known costs. Each measurement has its own coverage denominator. Zero
means a measured zero. A dash means there is no measurement. A partial cost sum
is not an estimate for the missing rows.

## Check a submission before comparing it

A submission is a report and a small file that declares how it was made. The
[sample](examples/submission.json) lists every field: the ARB revision, suite,
policy and its version, framework, model configuration or null, trial kind,
trials, budget and rerun command. From a clean checkout, make the sample's report
and check both files. The reviewer selects the configuration on the command line.

~~~sh
python3.12 -m arb_recovery_lab run --suite all --adapter arb_recovery_lab/examples/my_agent.py --label my-agent --out report.json
python3.12 -m arb_recovery_lab.examples.submission_check arb_recovery_lab/examples/submission.json report.json --suite all --trials 1 --kind scripted --revision d7d989f439ee05855811b449c861f23022aec418
~~~

| Answer | What it means | Exit |
|---|---|---:|
| Evidence rejected | The report does not replay, or it differs from what the submission declares | 2 |
| Comparison refused | The evidence holds, but the run is not the selected one. Missing, extra and changed cases are named, and no score is shown | 1 |
| Comparison compatible | Same cases, trials, trial kind, budget, claim and revision as selected | 0 |

A custom report with 29 of the 30 cases is honest evidence and still no entry for
`all`. A run without a model is a regression control: it cannot claim sampled
reliability. The files are read as data. The check imports no adapter, opens no
link and never runs the declared command.

None of the answers is a reproduction. An independent reviewer still has to check
out the declared revision, read the command and run it with the same agent. The
sample's two reports are then equal byte for byte. The policy version, the model,
independent sampling, latency and cost remain the submitter's statements. Keep
credentials and private traces out of both files.

## Before publishing a comparison

Freeze and release the case manifest, code revision, configuration, sanitized
traces and reproduction commands. Have an independent party rerun the same
configuration, review the cost accounting and verify disputed traces. The local
table alone establishes neither external use nor a model ranking.
