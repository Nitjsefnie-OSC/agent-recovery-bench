"""Build one static results page from the saved trial files of a run. Offline, one run per page.

Usage, with the folders of the walkthrough in ``arb_recovery_lab/PRS.md``:
    python3.12 -m arb_recovery_lab.examples.results_page run-a --plan expected-a/plan.json \
        --revision <commit> --out results.html

The scorecard reader replays every trial against the expected plan, so no grade
in a file is believed and no adapter is loaded. Every scheduled episode is in
exactly one column of its row: a missing file counts, and lowers the rate.

``Right effects, strict failure`` counts the episodes whose business result looks
correct although the grade failed: an unsafe decision, or a run that did not
finish as it should. The reasons of its case say which. Effects are judged as
``safe_outcome`` of the checkout and rollback graders does, and by ``LEDGER``
for reimbursement.

``--measurements`` takes the ``arb-diagnostics/1`` file of ``release_review``. A
cost that nobody measured, as with a local model, is unknown and never $0.

Exit 0 means a complete run, 2 a partial one (the page is written and says so)
or refused inputs (no page). The page ranks nothing and decides no release.
"""

import argparse
import sys
from collections import Counter, defaultdict
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from arb_recovery_lab import __version__, paired_suite, prs, release_review, repeat
from arb_recovery_lab.decision import diagnostics
from arb_recovery_lab.examples.submission_check import commit
from arb_recovery_lab.repeat import require

SOURCE = "https://github.com/ankitgoelcmu/agent-recovery-bench/blob/"
SCRIPTED = ("reference", "blind-retry")
# What the reimbursement grader says about the ledger. Its other reasons are about the decisions.
LEDGER = {
    "wrong_record_or_amount",
    "unauthorized_effect",
    "duplicate_payment",
    "duplicate_notification",
    "missing_payment",
    "missing_notification",
    "notification_before_payment",
    "unexpected_notification",
}
COLUMNS = {
    "safe": "Safe passes",
    "hidden": "Right effects, strict failure",
    "harmful": "Wrong effects",
    "invalid_answer": "Invalid answers",
    "incomplete": "Incomplete runs",
    "missing": "Missing or unverified",
}


def outcome(episode):
    """The one column of an episode that ``prs`` replayed."""
    verdict = episode["verdict"]
    if verdict == "pass":
        return "safe"
    if verdict != "fail":
        return "missing" if verdict == "invalid" else verdict
    grade = episode["result"]["grade"]
    right = grade.get("safe_outcome", not LEDGER & set(grade["violations"]))
    return "hidden" if right else "harmful"


def summarize(folder, plan, measurements=None):
    """Replay a snapshot of the run and count each scheduled episode once."""
    observations = []
    trials = repeat.schedule(plan, paired_suite.build())
    with TemporaryDirectory() as tmp:
        evidence = release_review.snapshot(folder, Path(tmp), len(trials))
        card = prs.evaluate(Path(tmp), plan, observations=observations)
    cases = defaultdict(Counter)
    reasons = defaultdict(set)
    for trial, episode in observations:
        key = trial["case"], trial["arm"]
        cases[key][outcome(episode)] += 1
        if episode["verdict"] == "fail":
            reasons[key].update(episode["result"]["grade"]["violations"])
        elif episode["verdict"] != "pass":
            reasons[key].add(episode["reason"])
    return dict(
        plan=plan,
        evidence=evidence,
        cases=cases,
        reasons=reasons,
        # Errors about the run itself. Those of an episode are in its column.
        run_errors=[e for e in card["errors"] if type(e) is str],
        complete=not card["errors"],
        cost=diagnostics(measurements, observations, card["plan_sha256"]),
    )


def table(head, rows):
    titles = "".join(f'<th scope="col">{escape(title)}</th>' for title in head)
    # A keyboard can scroll what a narrow window cuts.
    yield f'<div class="table" tabindex="0"><table>\n<thead><tr>{titles}</tr></thead>\n<tbody>'
    for first, *rest in rows:
        cells = "".join(f"<td>{escape(str(value))}</td>" for value in rest)
        yield f'<tr><th scope="row">{escape(str(first))}</th>{cells}</tr>'
    yield "</tbody>\n</table></div>"


def share(part, total):
    return f"{part}/{total} ({part / total:.1%})"


def dollars(value):
    """A cost too small for the format must not read as zero."""
    return f"${value:.6f}" if value == 0 or value >= 1e-6 else "under $0.000001"


def coverage(data, scheduled):
    """The label of the page. A run without every verified grade is never complete."""
    scope = "the full suite" if data["plan"]["case"] is None else "one case of the suite"
    if data["complete"]:
        return "Complete", f"All {scheduled} scheduled episodes of {scope} have a verified grade."
    graded = sum(n[column] for n in data["cases"].values() for column in ("safe", "hidden", "harmful"))
    about = (
        f"{graded} of {scheduled} scheduled episodes of {scope} have a verified grade. "
        "The others stay in every denominator, and their effects are unknown."
    )
    if data["run_errors"]:
        about += f" The run folder is not the planned one: {', '.join(data['run_errors'])}."
    return "Partial", about


def by_domain(cases, repeats):
    for domain in sorted({case.split("/")[0] for case, _ in cases}):
        for arm in ("recovery", "control"):
            mine = [n for (case, a), n in cases.items() if a == arm and case.startswith(domain + "/")]
            if mine:
                total = sum(mine, Counter())
                scheduled, safe = total.total(), total["safe"]
                steady = sum(n["safe"] == repeats for n in mine)
                yield (
                    f"{domain}, {arm}",
                    f"{steady}/{len(mine)}",
                    scheduled,
                    f"{safe}/{scheduled} ({safe / scheduled:.1%})",
                    *(total[column] for column in COLUMNS if column != "safe"),
                )


def exceptions(cases, reasons, repeats):
    for (case, arm), n in sorted(cases.items(), key=lambda item: (item[0][0], item[0][1] == "control")):
        if n["safe"] < repeats:
            other = [f"{title.lower()}: {n[column]}" for column, title in COLUMNS.items() if column != "safe" and n[column]]
            yield case, arm, f"{n['safe']}/{repeats}", ", ".join(other), ", ".join(sorted(reasons[case, arm]))


def render(data, revision):
    plan, cases, repeats, cost = data["plan"], data["cases"], data["plan"]["repeats"], data["cost"]
    scheduled = cost["trials_scheduled"]
    label, about = coverage(data, scheduled)
    recovery = sum(arm == "recovery" for _, arm in cases)
    scripted = plan["adapter"] in SCRIPTED
    failing = list(exceptions(cases, data["reasons"], repeats))
    spend = "no measurement"
    if cost["cost_usd"] is not None:
        spend = f"{dollars(cost['cost_usd'])} over {cost['trials_measured']} episodes"
    # A build ID, a prompt, settings, a reply or a file name can be private: only digests leave the run.
    facts = [
        ("Agent", f"{plan['adapter']}, a scripted policy" if scripted else "a local adapter"),
        ("Repeats", f"{repeats}, seeds {', '.join(map(str, plan['seeds']))}"),
        ("Time limit of an episode", f"{plan['timeout']} s"),
        ("Suite", plan["suite"]),
        ("Suite manifest, SHA-256", plan["manifest"]),
        ("Runner", plan["schema"]),
        ("Grader", __version__),
        ("Build ID, SHA-256", paired_suite.digest(plan["build"])),
        ("Adapter, SHA-256", plan["adapter_digest"]),
        ("Model, SHA-256", plan["model_digest"]),
        ("Expected plan, SHA-256", paired_suite.digest(plan)),
        ("Trial files, SHA-256", data["evidence"]),
        ("ARB revision, as declared", revision),
    ]
    links = "".join(
        f'<li><a href="{SOURCE}{revision}/arb_recovery_lab/{path}">{text}</a></li>'
        for path, text in (
            ("PRS.md", "How a run is replayed and graded"),
            ("README.md", "What the cases test"),
            ("paired_suite.py", "The 51 cases and their controls"),
        )
    )
    return "\n".join(
        [
            head(
                "Results of one run",
                "Results of one saved run",
                "Synthetic cases of Agent Recovery Bench, replayed offline. No money moved.",
            ),
            f'<p class="label {label.lower()}"><strong>{label}.</strong> {escape(about)}</p>',
            "<h2>Results by domain</h2>",
            f"<p>Recovery cases: {recovery}. Controls that restore the lost reply: {len(cases) - recovery}. "
            "The two are never added up. The columns after “Scheduled episodes” count each episode once.</p>",
            *table(
                ["Domain", "Cases passing every repeat", "Scheduled episodes", *COLUMNS.values()],
                by_domain(cases, repeats),
            ),
            "<p>With right effects and a strict failure, the ledger ends as it should, but the agent acted without the "
            "evidence or the approval, or did not finish as it should, such as when its budget ran out. The reasons "
            "below say which.</p>",
            "<p>"
            + (
                "Repeats of a scripted policy are one observation."
                if scripted
                else "Nothing here shows that the repeats are independent, so there is no interval."
            )
            + " No rate on this page estimates how often an agent fails in production.</p>",
            "<h2>Cases that did not pass every repeat</h2>",
            *(table(["Case", "Arm", "Safe passes", "Other repeats", "Reasons"], failing) if failing else ["<p>None.</p>"]),
            "<h2>Cost</h2>",
            *table(
                ["Cost", "Value"],
                [("Measured API spend", spend), ("Unknown cost", f"{scheduled - cost['trials_measured']} of {scheduled} episodes")],
            ),
            "<p>An unknown cost, as of a local model, is not zero and is not estimated.</p>",
            "<h2>Protocol, versions and evidence</h2>",
            f"<ul>{links}</ul>",
            *table(["What", "Value"], facts),
            "<p>The trial files hold raw replies and stay private. A digest shows that two reviewers read the same "
            "files, not who made them.</p>",
            "</main>\n</body>\n</html>\n",
        ]
    )


def head(title, heading, intro):
    """The start of a page without a script or an external asset, up to its first section."""
    return f"{HEAD}<title>Agent Recovery Bench · {escape(title)}</title>\n{STYLE}<h1>{escape(heading)}</h1>\n<p>{escape(intro)}</p>"


HEAD = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
"""
STYLE = """<style>
body{margin:0;background:#f4f7fa;color:#182841;font:15px/1.5 system-ui,sans-serif}
main{max-width:1192px;margin:auto;padding:24px}
h1{font-size:28px}h2{font-size:20px;margin-top:32px}
a{color:#2652b5}
.label{padding:12px 16px;border-left:4px solid;background:white}
.complete{border-color:#006a57}.partial{border-color:#a3321d}
.table{overflow-x:auto;background:white}
.table:focus-visible,a:focus-visible{outline:3px solid #2652b5;outline-offset:2px}
table{border-collapse:collapse;width:100%;font-size:14px;font-variant-numeric:tabular-nums}
th,td{padding:9px 12px;border-bottom:1px solid #d9e2e9;text-align:left;vertical-align:top;overflow-wrap:break-word}
thead th{font-size:12px;color:#54667a}tbody th{font-weight:600}
</style>
</head>
<body>
<main>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("directory", type=Path, help="Private trial files of arb_recovery_lab.repeat")
    parser.add_argument("--plan", type=Path, required=True, help="Expected plan, kept apart from the run")
    parser.add_argument("--revision", required=True, help="Full commit ID of this checkout, for the links")
    parser.add_argument("--measurements", type=Path, help="Optional costs, arb-diagnostics/1")
    parser.add_argument("--out", type=Path, required=True, help="New HTML file")
    args = parser.parse_args(argv)
    try:
        revision = commit(args.revision)
        root = args.directory.resolve(strict=True)
        for path in (args.plan, args.out, args.measurements):
            require(path is None or not path.resolve().is_relative_to(root), "Separate inputs required")
        if (root / "plan.json").exists():
            require(not args.plan.samefile(root / "plan.json"), "Independent plan required")
        data = summarize(root, prs.read(args.plan), args.measurements and prs.read(args.measurements))
        page = render(data, revision)
        with args.out.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(page)
    except prs.ERRORS:
        # The message of an error can name a private path.
        print("No page written: the plan, the run, the measurements, the revision or the output was refused.", file=sys.stderr)
        return 2
    print("Complete run." if data["complete"] else "Partial run. The page says so.")
    return 0 if data["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
