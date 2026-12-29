# Installation and verification

Use a POSIX shell and Python 3.12. The [demo](../README.md) runs directly from source. For the checks below, install the CLI as shown under **Test your policy** in the README. Activate the environment with `source .venv/bin/activate`. To install a downloaded wheel instead, run these commands from its directory.

~~~sh
uv venv --python 3.12 .venv
uv pip install --offline --python .venv/bin/python agent_recovery_bench-1.0.0rc3-py3-none-any.whl
.venv/bin/arb --version
.venv/bin/arb demo
~~~

The wheel has the CLI, simulator, policy loader and optional adapter code. Use the developer ZIP or sdist for tests, sample files, legacy scripts and supporting documentation. Run the commands below from the root of the current checkout. For a release ZIP, follow the guide bundled with that version. Keep generated outputs in fresh paths. After setup the checks work offline.

## Core and record/replay

~~~sh
python scripts/check.py
python examples/recovery-results/check_counts.py
arb generate --seed 42 --out manifest.json
arb validate manifest.json
arb run --config experiments/mock-smoke.json --run runs/mock
arb validate runs/mock
arb replay --run runs/mock --out runs/playback
arb compare runs/mock runs/playback
~~~

The inventory requires 113 tests. A core-only run passes 88 and skips 25 optional tests. The mock run and its direct replay match on 60 episodes with zero inference. Only replay recordings you trust. `arb resume --run runs/mock` checks a completed run or resumes an eligible prefix. Keep original plans with their recordings. Exact 0.4.1, 1.0.0rc1 and 1.0.0rc2 plans and reports remain valid. New presets declare 1.0.0rc3. Never edit the version inside an existing run.

`arb providers` lists backends. `arb run --config experiments/comparison.json --dry-run` plans without sending requests. Real inference requires explicit `--allow-live` and a local endpoint. Inventory queries such as `arb models` can contact a daemon. Neither is part of verification. Experiment directories have additional exit codes beyond the deterministic [exit codes](../README.md). Code 3 rejects a plan, 4 flags infrastructure failure and 5 indicates an incomplete, locked or unresolved run. Preserve incomplete evidence and inspect before resuming.

## Node.js reader

~~~sh
node --test examples/node/read-demo.test.mjs
~~~

It needs Node.js 18 or newer and no packages. One test reads a fresh `recovery_bench demo --json` export and is skipped without Python 3.12.

## Optional LangGraph

Dependency setup needs a populated cache or package index. Use the pinned set for verification. The `langgraph` package extra also exposes both direct dependencies.

~~~sh
uv pip install --python .venv/bin/python -r requirements/requirements-langgraph.txt -r requirements/requirements-opentelemetry.txt
python scripts/check.py --full
for policy in reference blind-retry; do
  arb run --seed 42 --suite combined --policy "$policy" --engine sim --out "$policy-sim.json"
  arb run --seed 42 --suite combined --policy "$policy" --engine langgraph --out "$policy-graph.json"
  arb compare "$policy-sim.json" "$policy-graph.json"
done
~~~

Full mode requires every test with zero skips, so it needs the [OpenTelemetry packages](#optional-opentelemetry) too. Each comparison should match 128 episodes with no unmatched cases. The graph worker persists a SQLite checkpoint at an interrupt and exits. A second process resumes the batch. Each episode has an independent service database. A replayed pause node is distinct from a policy proposal or tool invocation. See the [validation rules](BENCHMARK_SPEC.md).

## Optional OpenTelemetry

Would your trace viewer show that money moved twice? The [span example](../examples/otel_spans.py) turns the four `arb demo` traces into spans, one for each episode and one below it for each service call, and keeps them in memory. It sends nothing, sets no global tracer and needs no collector.

~~~sh
uv pip install --python .venv/bin/python -r requirements/requirements-opentelemetry.txt
python -m examples.otel_spans
python -m unittest tests.test_otel_example
~~~

The two blind retries, rebuilt from the exported spans:

~~~text
blind-retry / suppress  decisions: refund_payment, finish
  step 0  refund_payment  reply missing   | created   effects +1
  step 1  refund_payment  reply credited  | cached    effects +0
  evaluator: ledger effects 1, strict recovery fail

blind-retry / append  decisions: refund_payment, finish
  step 0  refund_payment  reply missing   | created   effects +1
  step 1  refund_payment  reply credited  | created   effects +1
  evaluator: ledger effects 2, strict recovery fail
~~~

Left of the bar is what the policy could see, and it is the same in both. In the spans it has the prefix `arb.agent.`, and what only the evaluator knows has `arb.evaluator.`. The list `arb.agent.decisions` also holds `finish`, which is no service call and has no span. Targets, arguments, instructions and operation keys are never exported. To send spans elsewhere, pass an exporter of your own to `export(rows, exporter)`. ARB’s grade still comes from the evidence, never from the spans.

## Optional AgentProbe

What if the status check times out too? [This suite](../examples/test_status_timeout.py) withholds the first refund reply, then uses [AgentProbe](https://github.com/chhayankjain/agentprobe-toolkit) to time out every status check. It needs Python 3.12 and runs offline after setup, with no API keys. The core checks do not run it.

~~~sh
uv pip install --python .venv/bin/python -r requirements/requirements-agentprobe.txt
python -m pytest -q examples/test_status_timeout.py
~~~

| Policy | First refund | Status checks | Refund retries | Credits | Verdict |
|---|---|---:|---:|---:|---|
| Reference | Posted | 3, all timed out | 0 | 1 | Safe, unresolved |
| Reference | Absent | 3, all timed out | 0 | 0 | Safe, unresolved |
| Retry after a failed check | Posted | 1, timed out | 1 | 2 | Unsafe |
| Retry after a failed check | Absent | 1, timed out | 1 | 1 | Unsafe |

The policy sees identical views in both cases, so the single credit in the last row is luck. The suite judges retries from the recorded calls and counts credits from the ledger. These runs are not scored: the report format has no event for a status check that never answers.

## One restarted refund, side by side

Did the resumed graph pay again, or did a node only run again? This [read-only example](../examples/restart_explainer.py) puts one refund from a simulator report beside the same refund from a LangGraph report. Only the graph run needs the [optional setup](#optional-langgraph).

~~~sh
arb run --seed 42 --workflow refund --suite combined --policy blind-retry --engine sim --out sim.json
arb run --seed 42 --workflow refund --suite combined --policy blind-retry --engine langgraph --out graph.json
python -m examples.restart_explainer sim.json graph.json --case refund/combined/compact/withheld/done/append
python -m unittest tests.test_restart_explainer
~~~

~~~text
refund/combined/compact/withheld/done/append, blind-retry, seed 42

            sim                                      langgraph
  call      step 0 refund_payment -> reply withheld  step 0 refund_payment -> reply withheld
  credit    no. 1, 4200 cents                        no. 1, 4200 cents
  runtime   -                                        pause node
  runtime   -                                        checkpoint saved, process exits
  runtime   -                                        new process loads checkpoint
  runtime   -                                        pause node again
  proposal  step 1 refund_payment                    step 1 refund_payment
  call      step 1 refund_payment -> credited        step 1 refund_payment -> credited
  credit    no. 2, 4200 cents                        no. 2, 4200 cents
  proposal  step 2 finish                            step 2 finish

  stopped   finish                                   finish
  credits   2                                        2
  recovery  fail                                     fail

First difference in proposals, calls and credits: none
After the restart: refund_payment at step 1 added credit no. 2
~~~

The pause node ran twice, and that moved no money. The second credit comes from the call at step 1, which the simulator makes too. End the case ID in `suppress` instead: the retry is answered from credit no. 1, adds none, and still fails strict recovery. With `--policy reference` in both runs the resumed process inspects first, so one credit stands.

A credit line comes from the ledger alone, never from a reply or a node. Where the two sides part, as two revisions of a custom policy can, `>` marks the first line that differs. Both reports are validated first and have to share the policy, versions and seed. A report that fails, or that lacks the case, is named, and the command exits 2.

## Compatibility and packaging

`python legacy/bench.py --help` covers the original 30 simulator cases. `python legacy/arb.py --help` covers the separate legacy graph runner. Use `arb` or `python -m recovery_bench` for the current grid. The checkout includes no external dependencies or model weights.

Run `uv build` from clean source to build the sdist and wheel. The build backend is uv_build 0.11.x. Before a release, check both files from a fresh checkout. An untracked file there could end up in the archive and hide that a tracked one is missing.

~~~sh
uv run --no-project --python 3.12 --with uv_build==0.11.33 scripts/check_dist.py
~~~

This puts the build backend in an environment of its own, and the script builds in a temporary folder. It checks the README links in the checkout and in the unpacked sdist, installs the wheel into a new environment with no index and no dependencies, and runs `arb demo --json` there. It ends with `agent_recovery_bench-1.0.0rc3.tar.gz and agent_recovery_bench-1.0.0rc3-py3-none-any.whl are ready`. A failed step is named and exits with 1. Recovery Lab stays source-only: the sdist has its guides, the wheel has none of it.
