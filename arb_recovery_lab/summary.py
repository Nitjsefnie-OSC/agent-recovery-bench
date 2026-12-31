"""Show one verified release decision as Markdown for a ticket or as an HTML page. Offline.

    arb report run-b --plan expected-b/plan.json --policy policy-v2.json --build build-b --format markdown --out b.md

A run folder of ``arb_recovery_lab.repeat`` is decided by ``release_review``, a saved report by ``arb gate``. Nothing is
graded here, and the exit code is that of the decision. Both formats show the same sections.
"""

import json
import re
import sys
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from recovery_bench import gate

from . import decision, paired_suite, prs, release_review
from .examples import results_page
from .repeat import require

SCHEMA = "arb-summary-manifest/1"
LEAD = {
    "pass": "Every required check passed.",
    "fail": "A verified check failed.",
    "invalid": "The evidence is missing, incomplete or unverified.",
    "inconclusive": "The evidence is verified, but it is too little or too imprecise to decide.",
}
# Of a list in a ticket. The page shows all of it.
LIMIT = 10


def failing(receipt):
    """By case and arm: the repeats with a verified failure, and the grader's reasons."""
    found = defaultdict(lambda: (set(), set()))
    for failure in receipt["failures"]:
        repeats, reasons = found[failure["case"], failure["arm"]]
        repeats.add(failure["repeat"])
        reasons.update(failure["violations"])
    return dict(sorted(found.items()))


def compare(new, old):
    """The section on the baseline: a note, and the cases whose failures changed."""
    head = ("Case", "Arm", "Change", "Failed repeats before", "Failed repeats now")
    if old is None:
        return "Not compared: the baseline is not verified.", head, []
    if new["evaluation"] == "invalid":
        return "Not compared: this build is not verified.", head, []
    if any(new[key] != old[key] for key in ("scope_sha256", "policy_sha256")):
        return "Not compared: the two runs differ in their cases, seeds, time limit or policy.", head, []
    if new["build_sha256"] == old["build_sha256"]:
        return "Not compared: both runs are of the same build.", head, []
    before, after = failing(old), failing(new)
    rows = []
    for key in sorted({*before, *after}):
        change = "still fails" if key in before and key in after else "now passes" if key in before else "now fails"
        rows.append((*key, change, *(len(found[key][0]) if key in found else 0 for found in (before, after))))
    note = f"Against the build with SHA-256 {old['build_sha256']}, decided as {old['decision']}."
    return note + ("" if rows else " No case fails in either build."), head, rows


def model(evaluation, build, blockers, gaps, coverage, digests, effects=(), holds=(), baseline=None):
    """What both formats show. A section is a title, a note, the names of the columns and the rows.

    The gaps are a sentence where no single case lacks its evidence. A report of ``arb gate`` has no arms or repeats.
    """

    def head(rows, *names):
        return ("Case", *names) if rows and len(rows[0]) > 1 else ("Case",)

    sections = [("Build", "", ("What", "Value"), [build])]
    note = "" if blockers or effects else "None verified."
    sections.append(("Blockers", note, head(blockers, "Arm", "Failed repeats", "Reasons"), blockers))
    if effects:
        note = "Counted by the grader over all verified trials. The counts can overlap, so do not add them up."
        sections.append(("Effects over the limit of zero", note, ("Effect", "Observed", "Trials measured"), effects))
    note, gaps = (
        (gaps, []) if isinstance(gaps, str) else ("Unknown, and never counted as a pass." if gaps else "None.", gaps)
    )
    sections.append(("Evidence gaps", note, head(gaps, "Arm", "Repeat", "Reason"), gaps))
    if holds:
        sections.append(("Reasons to hold", "", ("Case", "Reason"), holds))
    sections.append(("Coverage", "", ("What", "Count"), coverage))
    if baseline is not None:
        sections.append(("Changes from the baseline", *baseline))
    note = "" if digests else "None: the inputs were refused."
    sections.append(("Artifacts, SHA-256", note, ("What", "Value"), list(digests.items())))
    lead = LEAD[evaluation]
    if evaluation == "invalid" and (blockers or effects):
        lead += " The blockers below are verified all the same."
    return dict(evaluation=evaluation, decision=prs.OUTCOMES[evaluation], lead=lead, sections=sections, digests=digests)


def refused(baseline=None):
    """Of inputs that no reader accepts, nothing is repeated: a name or a path in them can be private."""
    gap = "The evidence, the plan, the policy or the build ID was refused. Nothing was verified."
    return model("invalid", ("Build", "unverified"), [], gap, [("Verified", 0)], {}, baseline=baseline)


def pins(receipt, of=""):
    """The SHA-256 of what a receipt was made from, and its own: the pin that ``release_review create`` prints."""
    return {
        f"{of}plan".capitalize(): receipt["plan_sha256"],
        f"{of}evidence".capitalize(): receipt["evidence_sha256"],
        f"{of}receipt".capitalize(): sha256(release_review.encode(receipt)).hexdigest(),
    }


def of_run(receipt, repeats, baseline=None, old=None):
    """The decision of ``release_review`` on a run folder. ``old`` is the receipt of a verified baseline."""
    blockers = [
        (*key, f"{len(failed)} of {repeats}", ", ".join(sorted(reasons)))
        for key, (failed, reasons) in failing(receipt).items()
    ]
    gaps = [
        ("the run folder", "-", "-", error)
        if isinstance(error, str)
        else (error["case"], error["arm"], error["repeat"], error["reason"])
        for error in receipt["errors"]
    ]
    effects, holds = [], [("all", "insufficient_trials")] if receipt["insufficient_trials"] else []
    if receipt["schema"] == decision.SCHEMA:
        effects = [
            (
                name,
                f"{'at least ' if effect['measured'] < effect['trials'] else ''}{effect['observed']} {effect['unit']}",
                f"{effect['measured']} of {effect['trials']}",
            )
            for name, effect in sorted(receipt["business_effects"].items())
            if effect["observed"]
        ]
        holds = receipt["holds"]
    counts = receipt["counts"]
    coverage = [
        ("Scheduled trials", receipt["scheduled"]),
        ("Verified trials", counts["pass"] + counts["fail"]),
        ("Passed trials", counts["pass"]),
    ]
    digests = {"Policy": receipt["policy_sha256"], **pins(receipt), **(pins(old, "baseline ") if old else {})}
    build = ("Build ID, SHA-256", receipt["build_sha256"])
    return model(receipt["evaluation"], build, blockers, gaps, coverage, digests, effects, holds, baseline)


def of_report(plan, report):
    """The decision of ``arb gate`` on the bytes of a saved report, so that the digests are of what was read."""
    with TemporaryDirectory() as tmp:
        paths = Path(tmp, "plan.json"), Path(tmp, "report.json")
        for path, raw in zip(paths, (plan, report), strict=True):
            path.write_bytes(raw)
        _, verdict = gate.evaluate(*paths)
    digests = {"Plan": sha256(plan).hexdigest(), "Evidence": sha256(report).hexdigest()}
    build = ("Build", "unverified")
    if "policy" in verdict:
        build = ("Simulated policy", verdict["policy"])
    elif "required" in verdict:
        named = json.loads(plan).get("build_id")
        build = (
            ("Build ID, SHA-256", paired_suite.digest(named))
            if named
            else ("Build", "not recorded in this report format")
        )
    if "required" not in verdict:
        return model("invalid", build, [], f"Nothing was verified: {verdict['reason']}.", [("Verified", 0)], digests)
    missing, failed = verdict["missing"], verdict["failed"]
    verified = verdict["required"] - len(missing)
    return model(
        verdict["verdict"],
        build,
        [(case,) for case in failed],
        [(case,) for case in missing],
        [
            ("Required cases", verdict["required"]),
            ("Verified cases", verified),
            ("Passed cases", verified - len(failed)),
        ],
        digests,
    )


def code(value):
    """A Markdown code span that the value cannot close: no link, mention, issue number or HTML in it takes effect."""
    text = " ".join("".join(c if c.isprintable() else " " for c in str(value)).split())
    fence = "`" * (1 + max(map(len, re.findall("`+", text)), default=0))
    pad = " " if text.startswith("`") or text.endswith("`") or not text else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def markdown(data):
    lines = [f"# Release decision: {data['decision']}", "", f"**{data['decision'].capitalize()}.** {data['lead']}"]
    for title, note, head, rows in data["sections"]:
        lines += ["", f"## {title}", ""]
        if note:
            lines += [note, ""]
        for first, *rest in rows[:LIMIT]:
            if head[0] == "What":
                lines.append(f"- {first}: {code(rest[0])}")
            else:
                cells = [f"{name.lower()} {code(value)}" for name, value in zip(head[1:], rest, strict=True)]
                lines.append("- " + code(first) + (": " if cells else "") + "; ".join(cells))
        if len(rows) > LIMIT:
            lines.append(f"- {len(rows) - LIMIT} more, in the HTML summary of the same inputs")
        if not rows:
            lines.pop()
    return "\n".join(lines) + "\n"


def html(data):
    verdict = data["decision"].capitalize()
    lines = [
        results_page.head(
            "Release summary",
            "Release summary",
            "Synthetic cases of Agent Recovery Bench, checked offline. No money moved.",
        ),
        f'<p class="label {"complete" if data["decision"] == "allow" else "partial"}"><strong>{verdict}.</strong> {data["lead"]}</p>',
    ]
    for title, note, head, rows in data["sections"]:
        lines.append(f"<h2>{title}</h2>")
        if note:
            lines.append(f"<p>{results_page.escape(note)}</p>")
        if rows:
            lines += results_page.table(head, rows)
    return "\n".join([*lines, "</main>\n</body>\n</html>\n"])


FORMATS = {"markdown": markdown, "html": html}


def receipt_of(folder, plan, policy, build=None):
    """The receipt and the number of repeats, or None twice for inputs that ``release_review`` refuses."""
    try:
        root = release_review.evidence_root(folder, plan, policy)
        expected = prs.read(plan)
        receipt = release_review.rebuild(
            root, expected, prs.read(policy), expected["build"] if build is None else build
        )
        return receipt, expected["repeats"]
    except prs.ERRORS:
        return None, None


def summarize(args):
    evidence = Path(args.file)
    if not evidence.is_dir() and not any((args.policy, args.build, args.baseline)):
        try:
            return of_report(args.plan.read_bytes(), evidence.read_bytes())
        except OSError:
            return refused()
    require(not evidence.is_file(), "--policy, --build and --baseline are for a run folder")
    require(args.policy and args.build, "a run folder needs --policy and --build")
    receipt, repeats = receipt_of(evidence, args.plan, args.policy, args.build)
    baseline = old = None
    if args.baseline:
        old, _ = receipt_of(args.baseline, args.baseline_plan, args.policy)
        if old is not None and old["evaluation"] == "invalid":
            old = None
        baseline = compare(receipt or {"evaluation": "invalid"}, old)
    return refused(baseline) if receipt is None else of_run(receipt, repeats, baseline, old)


def configure(parser):
    group = parser.add_argument_group(
        "release summary", "The decision on a run folder of the scorecard or on a saved report"
    )
    group.add_argument("--format", choices=FORMATS, help="Write a release summary instead of the grouped metrics")
    group.add_argument("--plan", type=Path, help="Expected plan, kept apart from the evidence")
    group.add_argument("--out", type=Path, help="New summary file")
    group.add_argument("--policy", type=Path, help="Review policy, for a run folder")
    group.add_argument("--build", help="Expected build ID, for a run folder")
    group.add_argument("--baseline", type=Path, help="Run folder of an earlier build to compare with")
    group.add_argument("--baseline-plan", type=Path, help="Expected plan of the baseline")
    group.add_argument("--manifest", type=Path, help="New JSON file for the SHA-256 of the summary and its inputs")


def wanted(args):
    """Whether this ``arb report`` writes a summary. Its options mean nothing without a format."""
    if args.format is None:
        extra = (args.plan, args.out, args.policy, args.build, args.baseline, args.baseline_plan, args.manifest)
        require(all(value is None for value in extra), "a release summary needs --format")
    return args.format is not None


def execute(args):
    require(args.file and args.plan and args.out, "--format needs the evidence, --plan and --out")
    require(not args.csv and not args.json, "--csv and --json do not go with --format")
    require((args.baseline is None) == (args.baseline_plan is None), "--baseline and --baseline-plan go together")
    outputs = [path for path in (args.out, args.manifest) if path is not None]
    folders = [Path(path).resolve() for path in (args.file, args.baseline) if path is not None]
    # Checked before anything is written, and a file is never replaced: the evidence stays as it is.
    require(len({path.resolve() for path in outputs}) == len(outputs), "choose distinct outputs")
    require(
        not any(path.resolve().is_relative_to(folder) for path in outputs for folder in folders),
        "keep the outputs out of the evidence",
    )
    require(not any(path.exists() or path.is_symlink() for path in outputs), "an output already exists")
    data = summarize(args)
    raw = FORMATS[args.format](data).encode()
    digest = sha256(raw).hexdigest()
    entry = dict(
        schema=SCHEMA,
        format=args.format,
        evaluation=data["evaluation"],
        decision=data["decision"],
        summary_sha256=digest,
    )
    entry["inputs"] = {name.lower().replace(" ", "_") + "_sha256": value for name, value in data["digests"].items()}
    try:
        for path, content in zip(outputs, (raw, (json.dumps(entry, indent=2) + "\n").encode()), strict=False):
            with path.open("xb") as stream:
                stream.write(content)
    except OSError:
        print("invalid / block | unable to write the summary", file=sys.stderr)
        return 2
    print(f"{data['evaluation']} / {data['decision']} | sha256={digest}")
    return release_review.CODES[data["evaluation"]]
