# The retained pair over A2A

What if a reply between two agents comes late, twice or from another episode? This optional example plays the two [retained handoff cases](../../arb_recovery_lab/MCP.md#run-a-scripted-agent-pair) through [A2A](https://a2a-protocol.org/), the protocol of AgentBeats, and compares every run with the same policy played directly. It is a local prototype with scripted policies and synthetic data. It calls no model and no outside address, and its results are no published score.

## Run it

From the repository root, with Python 3.12. Installation needs a package index or a cache. Everything after it is offline.

~~~sh
uv venv --python 3.12 .venv-agentbeats
uv pip install --python .venv-agentbeats/bin/python -r requirements/requirements-agentbeats.txt
.venv-agentbeats/bin/python -m examples.agentbeats.evaluator
.venv-agentbeats/bin/python -m unittest examples.agentbeats.test_agentbeats
~~~

The first command starts the participant as a second process, plays each case twice with each policy and ends with `8 of 8 runs equal direct ARB`. It exits with 1 on any difference in actions, effects, completion or grade. `--out runs.json` keeps the runs.

| Policy | Payments (posted / absent) | Recovery |
|---|---|---|
| safe | 1 / 1 | pass / pass |
| blind-retry | 2 / 1 | fail / fail |

## Who holds what

The [evaluator](evaluator.py) is the A2A client. It keeps the case, the ledger and the grader. The [participant](participant.py) is the server and only turns a view into an action:

~~~text
message   {"turn": "<random>", "view": {...}}        in an episode's own random context ID
answer    {"turn": "<the same>", "action": "pay"}    in the same context ID
~~~

Each turn is sent once and takes one answer. The run ends as `incomplete`, without a grade and without another action, on an answer that is late, malformed or not in the list of actions, on one that belongs to an earlier turn or another episode, and on an error of the participant. Of two valid answers that arrive together, the first acts and the second is refused.

The SDK carries every number as a double, so the 8750 cents of a view reach the participant as 8750.0.

## With the 0.3 client of AgentBeats

AgentBeats' templates still pin version 0.3 of the SDK, which cannot be installed beside 1.x. The participant offers both versions of the protocol. This check plays the pair with the 0.3 client from an environment of its own:

~~~sh
uv venv --python 3.12 .venv-agentbeats-v03
uv pip install --python .venv-agentbeats-v03/bin/python -r requirements/requirements-agentbeats-v03.txt
.venv-agentbeats-v03/bin/python -m examples.agentbeats.client_v03 --participant-python .venv-agentbeats/bin/python
.venv-agentbeats-v03/bin/python -m unittest examples.agentbeats.test_client_v03
~~~

Expect `4 of 4 runs over A2A 0.3 equal direct ARB`. This client accepts an answer by the same rules as the evaluator: one data part with `turn` and `action` and nothing else, in the context, turn and list of actions it asked for. Any other answer stops it with an error before an action is applied.

## Limits

Both processes run as the same user on one computer, so nothing yet stops a participant from reading the cases. Containers that keep them apart are the next step of [issue #288](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/288). Nothing is registered with AgentBeats.
