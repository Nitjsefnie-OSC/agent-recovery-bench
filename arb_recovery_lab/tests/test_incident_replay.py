"""The offline converter emits one checked candidate and never publishes it."""

import json
import subprocess
import sys
from copy import deepcopy
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from arb_recovery_lab.community import verify_cases
from arb_recovery_lab.engine import play
from arb_recovery_lab.incident_replay import check, convert
from arb_recovery_lab.scenarios import Case

EXAMPLE = Path(__file__).parents[1] / "examples" / "incident-replay.json"


LABELS = (
    "ledger-posted",
    "receipt-timeout",
    "receipt-delivered",
    "resume-same",
    "handoff",
    "inspect-stale",
)


def run_cli(raw, *options):
    return subprocess.run(
        [sys.executable, "-m", "arb_recovery_lab.incident_replay", *options],
        input=raw,
        capture_output=True,
        timeout=10,
    )


class IncidentReplayTests(TestCase):
    def setUp(self):
        self.source = json.loads(EXAMPLE.read_bytes())

    def test_checked_candidate_and_matched_control(self):
        first = run_cli(EXAMPLE.read_bytes())
        self.assertEqual(first.returncode, 0, first.stderr)
        reordered = json.dumps(self.source, sort_keys=True).encode()
        self.assertEqual(first.stdout, run_cli(reordered).stdout)
        with TemporaryDirectory() as directory:
            (Path(directory) / "candidate.json").write_bytes(first.stdout)
            data = verify_cases(directory)["candidate"]
        self.assertEqual(data["expected"], self.source["expected"])
        self.assertEqual(data["negative"], self.source["negative"])
        self.assertEqual(
            data["scenario"],
            dict(prior="posted", receipt="lost", route="same", stale_reads=1),
        )
        case = Case("incident", **data["scenario"])
        self.assertEqual(play(case, "blind-retry")["grade"]["payments"], 2)
        clean = Case("clean", receipt="delivered", route="same")
        self.assertTrue(play(clean, "blind-retry")["grade"]["passed"])

    def test_order_evidence_and_bounds(self):
        posted, timeout, resume, stale = self.source["incident"]
        for events, reason in (
            ([timeout, resume, stale], "ledger"),
            ([posted, posted, timeout, resume], "receipt"),
            ([posted, timeout, stale, resume], "worker"),
            ([posted, "receipt-delivered", resume, stale], "lost receipt"),
            ([posted, timeout, resume, "receipt-delivered"], "inspect-stale"),
            ([posted, timeout, resume] + [stale] * 4, "three"),
            ([posted, timeout, resume], "same scenario as"),
        ):
            with self.subTest(events=events), self.assertRaisesRegex(ValueError, reason):
                convert(dict(self.source, incident=events))
        self.source["incident"].extend([stale, stale])
        self.assertEqual(convert(self.source)["scenario"]["stale_reads"], 3)
        self.source["incident"][2] = self.source["clean"][2] = "handoff"
        self.assertEqual(convert(self.source)["scenario"]["route"], "handoff")
        self.source["incident"].pop()
        with self.assertRaisesRegex(ValueError, "same scenario as stale-twice"):
            convert(self.source)

    def test_author_supplies_effects_and_a_discriminating_control(self):
        for field in ("negative", "expected", "clean"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                convert({k: v for k, v in self.source.items() if k != field})
        for changes, reason in (
            (dict(expected=dict(self.source["expected"], payments=0)), "observed 1"),
            (dict(expected=dict(self.source["expected"], payments=True)), "0 or 1"),
            (dict(expected=dict(self.source["expected"], completed=1)), "boolean"),
            (
                dict(negative=dict(policy="stale-approval", violation="duplicate_payment")),
                "should trigger",
            ),
            (
                dict(negative=dict(policy="skip-notify", violation="missing_notification")),
                "clean",
            ),
            (dict(clean=self.source["incident"]), "clean"),
            (dict(clean=["ledger-posted", "receipt-delivered", "handoff"]), "clean"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, reason):
                convert(dict(self.source, **changes))

    def test_bad_input_never_becomes_output(self):
        unknown = dict(policy="blind-retry", violation="private-marker")
        for raw in (
            b"not-json-private-marker",
            b'{"private-marker":1,"private-marker":2}',
            b"\xff",
            b"[" * 2000,
            b" " * 5000 + EXAMPLE.read_bytes(),
            json.dumps(dict(self.source, external_id="private-marker")).encode(),
            json.dumps(dict(self.source, incident=["private-marker"])).encode(),
            json.dumps(dict(self.source, expected={"log": "private-marker"})).encode(),
            json.dumps(dict(self.source, negative=unknown)).encode(),
        ):
            with self.subTest(raw=raw[:20]):
                result = run_cli(raw)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertTrue(result.stderr)
                self.assertNotIn(b"private-marker", result.stderr)
                self.assertNotIn(b"Traceback", result.stderr)


class EligibilityTests(TestCase):
    def setUp(self):
        self.source = json.loads(EXAMPLE.read_bytes())

    def test_only_the_whole_example_is_eligible(self):
        parts = [(name, label) for name in ("incident", "clean") for label in self.source[name]]
        parts += [(name, key) for name in ("expected", "negative") for key in self.source[name]]
        for kept in product((True, False), repeat=len(parts)):
            removed = [part for part, keep in zip(parts, kept) if not keep]
            source = deepcopy(self.source)
            for name, key in removed:
                if isinstance(source[name], list):
                    source[name].remove(key)
                else:
                    del source[name][key]
            wanted = "insufficient"
            if not removed:
                wanted = "eligible"
            elif removed == [("incident", "inspect-stale")]:
                wanted = "unsupported"  # A built-in case has a timeout without a stale read.
            self.assertEqual(check(source)["result"], wanted, removed)

    def test_every_short_timeline(self):
        """Labels that can still grow into a valid timeline are insufficient, all others unsupported."""
        whole = {
            route: [
                ["ledger-posted", "receipt-timeout", route] + ["inspect-stale"] * n for n in range(4)
            ]
            for route in ("resume-same", "handoff")
        }
        # The built-in cases already have these.
        built_in = {("resume-same", 0), ("handoff", 0), ("handoff", 1), ("handoff", 2)}

        def grows(events, timeline):
            rest = iter(timeline)
            return all(event in rest for event in events)

        for route, timelines in whole.items():
            source = dict(self.source, clean=["ledger-posted", "receipt-delivered", route])
            for length in range(6):
                for events in map(list, product(LABELS, repeat=length)):
                    if events in timelines:
                        known = (route, length - 3) in built_in
                        wanted = "unsupported" if known else "eligible"
                    elif any(grows(events, line) for lines in whole.values() for line in lines):
                        wanted = "insufficient"
                    else:
                        wanted = "unsupported"
                    found = check(dict(source, incident=events))
                    self.assertEqual(found["result"], wanted, (route, events, found))

    def test_other_domains_are_not_translated(self):
        refund = {
            "format": "arb-observe/1",
            "operations": 1,
            "events": [
                {
                    "build": "build-1",
                    "operation": "op-1",
                    "attempt": "attempt-1",
                    "sequence": 1,
                    "kind": "refund_payment",
                    "outcome": "missing",
                }
            ],
        }
        booking = {"scope": "hotel", "operation": "booking-1", "at": 1, "effect": "effect-1"}
        hotel = {"start": 0, "end": 9, "complete_through": 9, "sampled": False, "rows": [booking]}
        for source in (
            refund,
            hotel,
            dict(self.source, **refund),
            dict(self.source, domain="hotel"),
            dict(self.source, incident=refund["events"]),
            dict(self.source, incident=hotel["rows"]),
        ):
            with self.subTest(source=source):
                self.assertEqual(check(source)["result"], "unsupported")

    def test_a_marker_is_refused_everywhere_and_never_repeated(self):
        marker = "private-marker"
        sources = [marker, [marker], {marker: 1}, dict(self.source, **{marker: 1})]
        for name, part in self.source.items():
            # A private value wins over missing evidence: the file cannot be shared as it is.
            sources += [{name: marker}, {name: [marker]}, {name: {marker: 1}}]
            for key in part if isinstance(part, dict) else ():
                sources += [{name: {key: marker}}, {name: {key: [marker]}}]
            if isinstance(part, list):
                sources += [dict(self.source, **{name: [*part, marker]}), {name: [{marker: 1}]}]
        for source in sources:
            with self.subTest(source=source):
                found = check(source)
                self.assertEqual(found["result"], "unsupported")
                self.assertNotIn(marker, json.dumps(found))
        for raw, options, code in (
            (json.dumps(sources[-1]).encode(), ["--check"], 1),
            (b'{"private-marker":1,"private-marker":2}', ["--check"], 2),
            (EXAMPLE.read_bytes(), ["--check=private-marker"], 2),
            (EXAMPLE.read_bytes(), ["--check", "private-marker"], 2),
        ):
            with self.subTest(raw=raw[:20], options=options):
                result = run_cli(raw, *options)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertNotIn(marker.encode(), result.stdout + result.stderr)
                self.assertNotIn(b"Traceback", result.stderr)

    def test_the_command_prints_a_result_and_no_case(self):
        result = run_cli(EXAMPLE.read_bytes(), "--check")
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        found = json.loads(result.stdout)
        self.assertEqual((set(found), found["result"]), ({"result", "reason"}, "eligible"))
        del self.source["clean"]
        result = run_cli(json.dumps(self.source).encode(), "--check")
        self.assertEqual((result.returncode, result.stderr), (1, b""))
        found = json.loads(result.stdout)
        self.assertEqual(found["result"], "insufficient")
        self.assertIn("clean", found["reason"])
