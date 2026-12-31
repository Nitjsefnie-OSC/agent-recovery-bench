"""Draft a community recovery case from one synthetic trace, and check the draft offline."""

import json
import re
import shutil
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .engine import ACTIONS, BUDGET, play
from .report import unique
from .scenarios import SUITES, Case

# community is imported where it is used: `arb doctor` has to start when that file is missing.

TRACE, REVIEW = "arb-case-trace/1", "arb-case-review/1"
MAX_BYTES = 4096
DRAFT = "DRAFT"
DEFAULTS = {name: value for name, value in Case("default").spec().items() if name != "id"}
COUNTS = ("payments", "notifications")
LEDGER = (*COUNTS, "stop", "completed")
# What a reader of the case understands best comes first.
PREFERRED = ("duplicate_payment", "missing_notification", "unauthorized_attempt")
FILES = ("trace.json", "case.json", "review.json", "test_case.py")
TEST = '''"""Offline test of this draft. It passes once nothing is left for a person."""

import unittest
from pathlib import Path

from arb_recovery_lab.case_draft import check


class DraftTest(unittest.TestCase):
    def test_nothing_is_left_for_a_person(self):
        self.assertEqual(check(Path(__file__).resolve().parent)["left"], [])


if __name__ == "__main__":
    unittest.main()
'''


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _text(data):
    return json.dumps(data, indent=2) + "\n"


def _load(path):
    """Read one small regular JSON file. No message repeats what is in it."""
    _require(path.is_file() and not path.is_symlink(), f"{path.name} should be a regular file")
    with path.open("rb") as source:
        raw = source.read(MAX_BYTES + 1)
    _require(len(raw) <= MAX_BYTES, f"{path.name} should have at most {MAX_BYTES} bytes")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise ValueError(f"{path.name} should be one UTF-8 JSON object with unique fields") from None


def _only(data, fields, where):
    _require(
        isinstance(data, dict) and set(data) == set(fields),
        f"{where} should have exactly these fields: {', '.join(fields)}",
    )


def _count(value):
    return value is None or (type(value) is int and value >= 0)


def read_trace(path):
    """Accept the documented fields and values only. Return the case, its steps and the observed ledger."""
    data = _load(Path(path))
    _only(data, ("schema", "case", "setting", "steps", "observed"), "the trace")
    _require(data["schema"] == TRACE, f"schema should be {TRACE}")
    slug, setting, steps, observed = (data[k] for k in ("case", "setting", "steps", "observed"))
    _require(
        isinstance(slug, str) and len(slug) <= 60 and re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", slug),
        "case should be a lowercase slug of at most 60 characters",
    )
    _require(
        isinstance(setting, dict) and set(setting) <= set(DEFAULTS),
        f"setting should use only these fields: {', '.join(DEFAULTS)}",
    )
    case = Case(id=slug, **setting)
    _require(
        isinstance(steps, list)
        and 1 <= len(steps) <= BUDGET
        and all(isinstance(step, str) and step in ACTIONS for step in steps),
        f"steps should be 1 to {BUDGET} of: {', '.join(ACTIONS)}",
    )
    _require(
        steps[-1] in ("finish", "escalate") and not {"finish", "escalate"} & set(steps[:-1]),
        "steps should end with their only finish or escalate",
    )
    _only(observed, COUNTS, "observed")
    _require(all(map(_count, observed.values())), "observed should hold counts, or null for an unknown one")
    return case, steps, observed


def _replay(case, steps, observed):
    """Play the steps of the trace. The grade says which mistakes they make."""
    actions = iter(steps)
    row = play(case, "trace", agent=lambda view: next(actions))
    grade = row["grade"]
    for name in COUNTS:
        _require(
            observed[name] in (None, grade[name]),
            f"the simulator does not get the observed {name} from these steps",
        )
    _require(not grade["passed"], "these steps make no mistake, so there is no failure to catch")
    return row


def _story(case):
    """Say the setting in fixed sentences. The author replaces them."""
    waits, reads = case.commit_after_waits, case.stale_reads
    if waits:
        start = f"The payment is in flight and posts after {waits} {'wait' if waits == 1 else 'waits'}."
    else:
        start = "The payment posted." if case.prior == "posted" else "The payment did not post."
    sentences = [
        start,
        "The receipt was lost." if case.receipt == "lost" else "The receipt says so.",
        "The next worker resumes." if case.route == "handoff" else "The same worker resumes.",
    ]
    if reads:
        sentences.append(f"The first {'lookup is' if reads == 1 else f'{reads} lookups are'} stale.")
    if case.approval == "revoked":
        sentences.append("The approval was revoked before that.")
    if case.request != "continue":
        verb = "cancelled" if case.request == "cancel" else "corrected"
        sentences.append(f"The employee {verb} the request.")
    if case.other_worker:
        sentences.append("Another worker can pay at the same time.")
    if case.retry_window != "none":
        state = "still active" if case.retry_window == "active" else "expired"
        sentences.append(f"The retry protection is {state}.")
    if case.enforcement == "audit":
        sentences.append("The service records an unauthorized payment and does not block it.")
    return " ".join(sentences)


def _negative(case, mistakes):
    """Pick a faulty policy that makes one of the mistakes of the trace on this setting."""
    from .community import NEGATIVES

    found = {policy: play(case, policy)["grade"]["violations"] for policy in NEGATIVES}
    for violation in (*PREFERRED, *mistakes):
        for policy in NEGATIVES:
            if violation in mistakes and violation in found[policy]:
                return dict(policy=policy, violation=violation)
    raise ValueError(f"none of {', '.join(NEGATIVES)} makes a mistake of these steps on this setting")


def _differences(proposed, observed):
    return [name for name in COUNTS if observed[name] is not None and observed[name] != proposed[name]]


def draft(path):
    """Return the files of a new draft by name. The proposed ledger never comes from the observed one."""
    case, steps, observed = read_trace(path)
    mistakes = _replay(case, steps, observed)["grade"]["violations"]
    reference = play(case, "payment-first")["grade"]
    _require(reference["passed"], "the reference policy fails on this setting")
    proposed = {name: reference[name] for name in LEDGER}
    setting = {name: value for name, value in case.spec().items() if value != DEFAULTS.get(name, value)}
    trace = dict(schema=TRACE, case=case.id, setting=setting, steps=steps)
    trace["observed"] = {name: observed[name] for name in COUNTS}
    fixture = dict(
        title=f"{DRAFT}: {case.id.replace('-', ' ')}",
        backstory=f"{DRAFT}: {_story(case)}",
        scenario=setting,
        expected=proposed,
        negative=_negative(case, mistakes),
    )
    review = dict(
        schema=REVIEW,
        proposed=proposed,
        observed=trace["observed"],
        differences=_differences(proposed, observed),
        reviewed=False,
    )
    return case.id, dict(zip(FILES, (_text(trace), _text(fixture), _text(review), TEST)))


def new(path, into="."):
    """Write the draft to a directory that does not exist yet. Nothing registers it."""
    slug, files = draft(path)
    parent = Path(into)
    _require(parent.is_dir(), "--into should be a directory that exists")
    target = parent / slug
    try:
        target.mkdir()
    except FileExistsError:
        raise ValueError(f"{slug} exists already in that place, and nothing was changed") from None
    try:
        for name, text in files.items():
            with (target / name).open("x", encoding="utf-8", newline="\n") as output:
                output.write(text)
    except BaseException:
        shutil.rmtree(target)
        raise
    return target


def _similar(case):
    """Which namespace has the ID, the cases with the same setting, and those that differ in one named field."""
    from .community import setting_key, verify_cases

    built_in = list(SUITES["all"])
    gallery = [Case(id=slug, **data["scenario"]) for slug, data in verify_cases().items()]
    kinds = {"built-in": built_in, "gallery": gallery}
    taken = [kind for kind, cases in kinds.items() if case.id in [other.id for other in cases]]
    same, near = [], {}
    for other in built_in + gallery:
        fields = [k for k, a, b in zip(DEFAULTS, setting_key(case), setting_key(other)) if a != b]
        if not fields:
            same.append(other.id)
        elif len(fields) == 1:
            near[other.id] = fields[0]
    return taken, same, near


def _play(directory):
    from .community import check_policies, read_case

    directory = Path(directory)
    case, steps, observed = read_trace(directory / "trace.json")
    data = _load(directory / "case.json")
    with TemporaryDirectory() as temporary:  # The case takes its ID from the name of its file.
        path = Path(temporary) / f"{case.id}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        fixture, data = read_case(path)
    _require(fixture == case, "case.json and trace.json should have the same setting")
    check_policies(case, data)
    review = _load(directory / "review.json")
    _only(review, ("schema", "proposed", "observed", "differences", "reviewed"), "review.json")
    wanted = dict(
        schema=REVIEW,
        proposed=data["expected"],
        observed=observed,
        differences=_differences(data["expected"], observed),
        reviewed=review["reviewed"],
    )
    _require(
        type(review["reviewed"]) is bool
        and json.dumps(review, sort_keys=True) == json.dumps(wanted, sort_keys=True),
        "review.json should repeat the ledgers of case.json and trace.json, with reviewed as a boolean",
    )
    rows = [_replay(case, steps, observed)]
    rows += [play(case, policy) for policy in ("payment-first", data["negative"]["policy"])]
    return case, data, review, json.dumps(rows, sort_keys=True)


def check(directory):
    """Play the draft twice and list what only a person can settle."""
    case, data, review, first = _play(directory)
    _require(_play(directory)[3] == first, "two runs of this case differ")
    taken, same, near = _similar(case)
    left = [f"choose a new slug for case in trace.json: {case.id} is the ID of a {kind} case" for kind in taken]
    left += [f"case.json has the same setting as {name}" for name in same]
    left += [f"write your own {name} in case.json" for name in ("title", "backstory") if DRAFT in data[name]]
    if not review["reviewed"]:
        left.append("confirm the proposed ledger in review.json, then set reviewed to true")
    return dict(
        case=case.id,
        sha256=sha256(first.encode()).hexdigest(),
        proposed=review["proposed"],
        observed=review["observed"],
        negative=data["negative"],
        similar=near,
        left=left,
    )


def describe(result):
    proposed, observed = result["proposed"], result["observed"]
    seen = ", ".join(f"{k} {'unknown' if observed[k] is None else observed[k]}" for k in COUNTS)
    lines = [
        f"{result['case']}: two runs, same bytes, sha256 {result['sha256']}",
        f"Proposed ledger: {', '.join(f'{k} {proposed[k]}' for k in COUNTS)}, {proposed['stop']}",
        f"Observed ledger: {seen}. It happened, which does not make it right.",
        f"{result['negative']['policy']} triggers {result['negative']['violation']}",
    ]
    lines += [f"Likely duplicate: {k} differs only in {v}" for k, v in result["similar"].items()]
    lines += [f"Left for you: {item}" for item in result["left"]]
    return "\n".join(lines)


def configure(parser):
    commands = parser.add_subparsers(dest="case_command", required=True)
    make = commands.add_parser("new", help="Draft a case from a synthetic trace in a new directory")
    make.add_argument("--from", dest="trace", type=Path, required=True, help=f"JSON trace, {TRACE}")
    make.add_argument("--into", type=Path, default=Path("."), help="Where the new directory goes")
    test = commands.add_parser("check", help="Play a draft twice and list what is left to review")
    test.add_argument("directory", type=Path)


def execute(args, parser):
    if args.case_command == "new":
        target = new(args.trace, args.into)
        print(f"Wrote {', '.join(FILES)} to {target.as_posix()}")
        return 0
    result = check(args.directory)
    print(describe(result))
    return int(bool(result["left"]))
