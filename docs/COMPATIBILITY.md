# Compatibility and deprecation

Plan an ARB upgrade when the CLI, the dataset, the scoring rules and the report formats change at different times. The first half describes what the released builds do today. The parts marked **Proposed** are a draft for the maintainer to review and commit nobody yet. No support window is stated.

[Boundaries](#what-you-can-rely-on-today) · [Versions](#versions-that-change-separately) · [Who reads what](#which-build-reads-which-report) · [Additive or breaking](#additive-or-breaking) · [Deprecation](#proposed-announce-a-deprecation) · [Old evidence](#old-evidence) · [Upgrade checklist](#upgrade-checklist) · [Sample migration note](#sample-migration-note)

## What you can rely on today

| You run | What stays the same | How to identify it |
|---|---|---|
| **A released wheel** | A file on PyPI never changes. All releases so far are candidates (`1.0.0rcN`), so pin one exactly. | The version and the wheel's SHA-256. |
| **A source checkout** | One commit. `main` can change between releases while `arb --version` still prints the last one: `main` has commands that rc5 lacks, and both print `1.0.0rc5`. | The full commit SHA, or `revision` and `code_sha256` from [`arb capabilities --json`](VERDICT_CONTRACT.md#identify-a-build-before-running-the-gate). |
| **An experimental part** | Only the exact build you tested. This covers [Recovery Lab](../arb_recovery_lab/README.md) and the [scorecard with its receipts](../arb_recovery_lab/PRS.md). The scripts in `examples/` come with a checkout, not with the wheel. | The build as above, and the schema ID in the file. |

`arb gate` also reads two experimental formats, Lab and workflow reports. Its [exit statuses and verdicts](VERDICT_CONTRACT.md) belong to gate contract 1. The report formats behind it keep their own versions.

## Versions that change separately

| Version | Today | Where to read it | Changes when |
|---|---|---|---|
| Package | `1.0.0rc5` | `arb --version` | Each release |
| Simulator implementation | `1.0.0rc3` | `versions` in a simulator report | The simulator's code changes what a run records |
| Report schema | `1.0.0` | the same | Fields are added, removed or change meaning |
| Dataset | `1.0.0` | the same | [Cases or what they present change](RESULT_CORRECTIONS.md#which-runs-need-work) |
| Scoring | `1.0.0` | the same | The same evidence can get another grade |
| Gate contract | `1` | `gate_contract` in `arb capabilities --json` | An exit status, a verdict or a result field changes |
| Other formats | such as `arb-agent/0.1`, `arb-lab/0.1`, `arb-workflows/1` | `schema` in the file | That format changes |

The package version alone tells you nothing about the scores: rc3, rc4 and rc5 all write simulator reports of implementation `1.0.0rc3`.

## Which build reads which report

Measured with synthetic reports that each release wrote itself, on `main` at `a717e541`.

| Command | rc3 | rc4 | rc5 | `main` |
|---|---|---|---|---|
| `arb validate`, simulator report of rc1, rc2 or rc3 | Yes | Yes | Yes | Yes |
| `arb gate`, simulator report of rc3 | No command | Yes | Yes | Yes |
| `arb gate`, simulator report of rc1 or rc2 | No command | `invalid` (2) | `invalid` (2) | `invalid` (2) |
| `arb gate`, AGENT pair, Lab or workflow report | No command | `invalid` (2) | Yes | Yes |
| `arb capabilities --json` | No command | No command | Yes | Yes |

- An older build does not read newer implementations. rc1 rejects reports of rc2 and rc3, and rc2 rejects those of rc3.
- The report was the same file, byte for byte, from rc3, rc4, rc5 and `main` for the simulator, and from rc4, rc5 and `main` for the AGENT pair, the Lab and the workflow. Each check used one command with fixed inputs.
- `arb validate` and `arb gate` answer different questions. A report can be valid evidence of its own release and still not be accepted for a release decision.

## Additive or breaking

**Proposed.** A change is additive if a job that worked before gets the same result without an edit.

| Area | Additive | Breaking |
|---|---|---|
| CLI | A new command or optional flag, such as `arb capabilities` in rc5 | A command or flag is removed, renamed or needs a new argument. A default changes. Input that was accepted is rejected |
| Exit status | A new command documents its own statuses | A status changes its meaning, or the same input ends with another one |
| Report format | A new format beside the old one: [`arb-prs-review/2`](../arb_recovery_lab/PRS.md#review-business-effects-and-repeat-reliability) was added and the first receipt stayed | A field is added, removed or changes its meaning under the same ID. Readers compare the whole record, so even an extra field is breaking |
| Dataset | None. New cases go into a new suite or a new dataset version | A case is added to, removed from or changed in a published suite |
| Scoring | None | Any change that can alter a grade, also a correction |
| Python API and `examples/` | Not covered. Pin the build | Not covered |

A fix can be breaking and still be right. On rc4 an adapter that calls `exit(0)` leaves no report, and `arb run` returns 0. Since rc5 it returns 2. A job that checked the exit status alone passed before and is blocked now. The release notes have to say so.

When in doubt, treat a change as breaking.

## Proposed: announce a deprecation

1. **Decide.** Open an issue that names what goes, what replaces it, who is affected and what happens to saved evidence. The maintainer decides, and also whether there is a date.
2. **Announce.** Put a line that begins with **Deprecated** in the [changelog](../CHANGELOG.md) of a release where the old way still works. Name the replacement and link a [migration note](#sample-migration-note). Say the same in `--help` and in the guide.
3. **Warn where it is used.** Write the warning to standard error. Standard output, the exit status and report bytes stay as they are, since CI reads them.
4. **Remove** only in a later release than the announcement. Put a line that begins with **Removed** in its changelog. The old call ends with status 2 and names the replacement. It never passes and never counts as a verified failure.

A format gets a new ID and is never changed in place. A security problem or a wrong grade may skip the announcement. The changelog then gives the reason.

## Old evidence

- **Keep the original.** Store the report, its plan, the package version and the wheel's SHA-256 together. Never edit a version inside a report or a plan to make a newer build accept it.
- **Read it with the build that wrote it.** That works for as long as the wheel can be installed. A newer build that also reads it is a convenience.
- **Refused is not failed.** `invalid` (2) from another release says nothing about the agent. Record that the measurement is missing, never as zero or as a failure.
- **A new decision needs a new report.** Run the current build again. Do not convert an old report.
- **A corrected grade is published beside the old one.** Follow [result corrections](RESULT_CORRECTIONS.md#review-and-publish).

## Upgrade checklist

1. Read the changelog from your release to the new one. Note each line about exit statuses, rejected input, formats, dataset or scoring.
2. Save the old wheel with its SHA-256, the plan and a report that passed and one that failed.
3. Install the new release at an exact version in a fresh environment. Save `arb --version` and, from rc5 on, `arb capabilities --json`. Check that each reader your plans need is listed.
4. Run `arb gate` of the new release on both saved reports with the **unchanged** plan. The verdict and the exit status should match the old ones. For `invalid`, find the reason before going on.
5. Generate both reports again with the new release: a known good build should pass and a known unsafe one should fail.
6. If the dataset or scoring version changed, do not compare old and new scores. Run both builds of the comparison on the new version.
7. Change the pin and, only if needed, the plan in one reviewed commit. A changed plan changes what your release requires.
8. Keep the old pin until the new check has blocked the unsafe build once. To go back, restore the pin and the plan together.

## Sample migration note

> ### From 1.0.0rc4 to 1.0.0rc5
>
> **Who is affected:** teams that run `arb gate` or `arb run --adapter` in CI.
>
> | Change | Kind | What to do |
> |---|---|---|
> | `arb gate` reads AGENT pairs, Lab and workflow reports. rc4 answers `invalid` (2). | Additive | Nothing for a simulator plan. To gate the other reports, write a [plan for them](GATE_LAB.md). |
> | `arb run` returns 2 if the adapter exits, also with status 0. rc4 took over the adapter's status. | Breaking | Let `decide` return an action. A job that was green without a report is blocked now. |
> | `arb capabilities --json` is new. | Additive | Save its output beside the plan. |
>
> **Unchanged:** simulator implementation 1.0.0rc3, report schema, dataset and scoring 1.0.0. Scores stay comparable, and rc3 plans and reports work without an edit.
>
> **Old evidence:** simulator reports of rc4 pass or fail as before. A saved AGENT pair of rc4 can be gated by rc5 without a new run.
>
> **To check:** `arb gate --plan plan.json report.json` on rc4 and rc5 with the same two files. Expect the same verdict and exit status.
>
> **To go back:** install `agent-recovery-bench==1.0.0rc4` and restore the plan. Plans for AGENT, Lab or workflow reports need rc5.

## Repeat the checks

This needs both wheels in fresh environments. After the installation it runs offline with synthetic data.

~~~sh
work=$(mktemp -d)
for v in 1.0.0rc4 1.0.0rc5; do
  python3.12 -m venv "$work/$v"
  "$work/$v/bin/python" -m pip install --quiet --no-deps "agent-recovery-bench==$v"
  "$work/$v/bin/arb" run --seed 42 --workflow refund --suite combined --policy reference --out "$work/sim-$v.json"
  "$work/$v/bin/arb" agent --agent safe --build-id demo-1 --out "$work/agent-$v.json"
done
"$work/1.0.0rc5/bin/arb" plan --seed 42 --workflow refund --suite combined --out "$work/plan.json"
cat > "$work/agent-plan.json" <<'JSON'
{
  "schema": "arb-agent/0.1",
  "suite": "retained",
  "versions": {"arb": "1.0.0rc3", "lab": "0.1.0", "mcp": "2025-11-25"},
  "agent": "safe",
  "model": "scripted",
  "build_id": "demo-1",
  "required_cases": ["posted-retained-handoff-lost", "absent-retained-handoff-lost"]
}
JSON
cmp "$work/sim-1.0.0rc4.json" "$work/sim-1.0.0rc5.json"
cmp "$work/agent-1.0.0rc4.json" "$work/agent-1.0.0rc5.json"
for reader in 1.0.0rc4 1.0.0rc5; do
  for writer in 1.0.0rc4 1.0.0rc5; do
    for kind in "plan sim" "agent-plan agent"; do
      set -- $kind
      status=0
      "$work/$reader/bin/arb" gate --plan "$work/$1.json" "$work/$2-$writer.json" || status=$?
      echo "$reader reads $2 of $writer: exit $status"
    done
  done
done
~~~

Expect no output from `cmp`, `pass` and exit 0 everywhere except where rc4 reads an AGENT pair. That is `invalid` with exit 2.
