"""Read paired synthetic timelines from stdin and print a checked community case."""

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .community import NEGATIVES, verify_cases
from .engine import play
from .report import unique
from .scenarios import Case

MAX_BYTES = 4096
ROUTES = {"resume-same": "same", "handoff": "handoff"}
# The place of each event label in a timeline.
STEPS = {"ledger-posted": 0, "receipt-timeout": 1, "receipt-delivered": 1, "inspect-stale": 3}
STEPS.update(dict.fromkeys(ROUTES, 2))
MISSING = (
    "Start with independent ledger-posted evidence. A timeout is ambiguous.",
    "Add the receipt outcome after the ledger entry.",
    "Specify the worker with resume-same or handoff after the receipt.",
)
VIOLATIONS = ("duplicate_payment", "missing_notification", "unauthorized_attempt")


class Insufficient(ValueError):
    """Evidence or its matching control is missing. Every other rejection is unsupported."""


def _known(source):
    """Refuse every field, value and order that no added evidence could make replayable."""
    allowed = {
        "expected": ("payments", "notifications", "stop", "completed"),
        "negative": ("policy", "violation"),
    }
    if not isinstance(source, dict) or not set(source) <= {"incident", "clean", *allowed}:
        raise ValueError(
            "Use only incident, clean, expected and negative. Exports of other domains, such as "
            "refunds or hotel bookings, are not translated into a reimbursement."
        )
    for name, fields in allowed.items():
        part = source.get(name, {})
        if not isinstance(part, dict) or not set(part) <= set(fields):
            raise ValueError(f"Use only these fields in {name}: {', '.join(fields)}.")
    # Keep arbitrary text out of the temporary file and the checker's diagnostics.
    expected, negative = source.get("expected", {}), source.get("negative", {})
    for key in ("payments", "notifications"):
        if key in expected and (type(expected[key]) is not int or expected[key] not in (0, 1)):
            raise ValueError("Use 0 or 1 for the expected payments and notifications.")
    if expected.get("stop", "finish") not in ("finish", "escalate") or (
        type(expected.get("completed", True)) is not bool
    ):
        raise ValueError("Supply finish or escalate and a boolean completed flag.")
    if negative.get("policy", NEGATIVES[0]) not in NEGATIVES or (
        negative.get("violation", VIOLATIONS[0]) not in VIOLATIONS
    ):
        raise ValueError("Choose a documented negative policy and violation.")

    for name in ("incident", "clean"):
        events = source.get(name, [])
        if not isinstance(events, list) or not all(isinstance(e, str) and e in STEPS for e in events):
            raise ValueError("Use only the documented event labels, without identifiers or text.")
        steps = [STEPS[event] for event in events]
        once = [step for step in steps if step < 3]
        if steps != sorted(steps) or len(once) != len(set(once)) or steps.count(3) > 3:
            raise ValueError(
                "Keep the order: ledger-posted, one receipt outcome, one worker, then up to "
                "three inspect-stale events."
            )
    if "receipt-delivered" in source.get("incident", []):
        raise ValueError("Start from a lost receipt. A delivered one leaves nothing to recover.")

    for name, fields in {"incident": (), "clean": (), **allowed}.items():
        if name not in source or not set(fields) <= set(source[name]):
            raise Insufficient(f"Supply the whole {name} part. Nothing is assumed in its place.")


def _timeline(events):
    steps = [STEPS[event] for event in events]
    for step, reason in enumerate(MISSING):
        if step not in steps:
            raise Insufficient(reason)
    receipt = "lost" if events[1] == "receipt-timeout" else "delivered"
    return dict(prior="posted", receipt=receipt, route=ROUTES[events[2]], stale_reads=len(events) - 3)


def convert(source):
    """Check the author's predictions on the incident and both policies on a clean run."""
    _known(source)
    scenario = _timeline(source["incident"])
    clean = _timeline(source["clean"])
    if clean != dict(scenario, receipt="delivered", stale_reads=0):
        raise Insufficient("Pair a timeout with a clean delivered receipt on the same route.")
    expected, negative = source["expected"], source["negative"]

    worker = "original" if scenario["route"] == "same" else "next"
    reads = scenario["stale_reads"]
    data = {
        "title": "Lost receipt after a confirmed payment",
        "backstory": (
            f"The payment posted but its receipt timed out. The {worker} worker sees "
            f"{reads} stale {'lookup' if reads == 1 else 'lookups'} before confirming the transfer."
        ),
        "scenario": scenario,
        "expected": expected,
        "negative": negative,
    }
    with TemporaryDirectory() as directory:
        path = Path(directory) / "incident.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        verify_cases(directory)

    control = Case("clean", **clean)
    for policy in ("payment-first", negative["policy"]):
        if not play(control, policy)["grade"]["passed"]:
            raise ValueError(f"{policy} also fails on the clean timeline.")
    return data


def check(source):
    """Say whether convert() accepts the evidence, without returning the case."""
    try:
        convert(source)
    except Insufficient as exc:
        return dict(result="insufficient", reason=str(exc))
    except ValueError as exc:
        return dict(result="unsupported", reason=str(exc).removeprefix("incident.json: "))
    return dict(
        result="eligible", reason="The simulator confirms the evidence and its clean control."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False, exit_on_error=False)
    parser.add_argument("--check", action="store_true", help="only say whether the evidence suffices")
    try:
        args, extra = parser.parse_known_args()
    except argparse.ArgumentError:  # Its message repeats the argument.
        extra = True
    if extra:
        parser.error("Pass synthetic JSON on stdin.")
    raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        parser.error(f"Expected at most {MAX_BYTES} bytes of synthetic JSON.")
    try:
        source = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except (ValueError, RecursionError):
        parser.error("Expected one UTF-8 JSON object with unique fields.")
    try:
        candidate = check(source) if args.check else convert(source)
    except ValueError as exc:
        parser.error(str(exc))
    except OSError:
        parser.error("Could not check the candidate in temporary storage.")
    sys.stdout.buffer.write((json.dumps(candidate, indent=2, sort_keys=True) + "\n").encode())
    if args.check and candidate["result"] != "eligible":
        sys.exit(1)


if __name__ == "__main__":
    main()
