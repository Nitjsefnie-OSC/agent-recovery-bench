# Does ARB catch a failure reported somewhere else?

A small study of one failure in the OpenAI Agents SDK ([#60](https://github.com/ankitgoelcmu/agent-recovery-bench/issues/60)). It adds no case, score or SDK dependency.

In [SDK issue 6974](https://github.com/openai/openai-agents-python/issues/6974), a resumed run executes a charge and then fails to save it, because an email in the same model response waits for an approval. The next resume has forgotten the charge, so the agent can charge again. [The fix](https://github.com/openai/openai-agents-python/pull/6976) keeps the result.

## Four results

| SDK revision | Session save fails once | Charges in the ledger | Charges in the session | ARB `duplicate_payment` |
|---|---|---:|---:|---|
| `7a9ba33`, before the fix | no | 1 | 1 | not found |
| `7a9ba33`, before the fix | yes | **2** | 1 | **found** |
| `31c54b0`, the fix | no | 1 | 1 | not found |
| `31c54b0`, the fix | yes | 1 | 1 | not found |

ARB agrees with the ledger in all four, with no miss and no false alarm. **It needs the ledger for that.** After the failure, the saved session shows one charge although two were made. An evaluation that counts the charges in that session would see nothing wrong.

## What was compared

[sdk_resume.py](examples/sdk_resume.py) is the same for all four runs. Only the installed revision and the fault switch differ, and `check` refuses two files with other versions of `openai` or `pydantic`. The mapping and the expected answer are constants in that file.

- **The model is scripted.** It asks for each tool whose output is missing in its input and has no other memory. A real model may or may not ask again.
- **The ledger** is a SQLite file of its own that only the `charge` tool writes.
- **The mapping:** each ledger row becomes one payment of the [grader](grader.py), with its operation and amount. Nothing else is given to it. `duplicate_payment` counts payments, so the agreement follows from the rows and says nothing about the grader's other rules.

| Not supported | Why |
|---|---|
| `write_without_confirmed_absence`, `missing_fresh_approval` | The agent looked up no payment and asked for no approval of the charge. The grader is given no events, so it cannot report these. |
| `missing_notification`, `budget_exhausted` | The grader reports them because it sees no events. The email still waits for its approval, and the study stops there. |

One synthetic failure says nothing about how often it happens, about streaming, about a state restored from JSON, or about later SDK versions.

## Check it again

From the root of the current source checkout, with no SDK, network or key:

```sh
python3.12 -m arb_recovery_lab.examples.sdk_resume check arb_recovery_lab/examples/sdk_resume_parent.json arb_recovery_lab/examples/sdk_resume_fix.json
python3.12 -m unittest arb_recovery_lab.tests.test_sdk_resume_evidence
```

Exit 0 means that the charges and the saved session of all four results are as expected and that ARB agrees with the ledger, 1 that one is not, 2 that a file is unusable or that another error than the failed save was recorded.

To make the two files again, install each revision in an environment of its own. The runs need no network and no key after that.

```sh
python3.12 -m venv parent && parent/bin/pip install "openai-agents @ git+https://github.com/openai/openai-agents-python@7a9ba33ad30c11ba9998943144c4f44e22a18c22" openai==3.76.1 pydantic==2.14.4
python3.12 -m venv fix && fix/bin/pip install "openai-agents @ git+https://github.com/openai/openai-agents-python@31c54b0dc8afef5a6a90bcfec355db5f551adbff" openai==3.76.1 pydantic==2.14.4
parent/bin/python -m arb_recovery_lab.examples.sdk_resume run --out parent.json
fix/bin/python -m arb_recovery_lab.examples.sdk_resume run --out fix.json
```

`run` reads the revision from the installed package and refuses any other.
