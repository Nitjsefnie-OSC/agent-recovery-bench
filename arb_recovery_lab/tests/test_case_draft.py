"""A draft comes from allowlisted synthetic facts, and a person has to settle its expected ledger."""

import json
import os
import subprocess
import sys
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from arb_recovery_lab.case_draft import DEFAULTS, FILES, check, draft, new
from arb_recovery_lab.community import DIRECTORY, verify_cases
from arb_recovery_lab.scenarios import SUITES

ROOT = Path(__file__).parents[2]
EXAMPLE = ROOT / "arb_recovery_lab/examples/case-trace.json"
MARKER = "private-marker"


class CaseDraftTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.trace = json.loads(EXAMPLE.read_bytes())

    def write(self, **changes):
        path = self.root / "trace.json"
        path.write_text(json.dumps({**self.trace, **changes}), encoding="utf-8")
        return path

    def edit(self, path, **changes):
        path.write_text(json.dumps({**json.loads(path.read_bytes()), **changes}), encoding="utf-8")

    def arb(self, *args, module=("-m", "recovery_bench")):
        return subprocess.run(
            [sys.executable, "-B", *module, *map(str, args)],
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            capture_output=True,
            text=True,
            timeout=60,
        )

    def settle(self, target):
        self.edit(target / "case.json", title="Paid twice", backstory="A synthetic story.")
        self.edit(target / "review.json", reviewed=True)

    def test_from_a_trace_to_a_reviewed_case(self):
        made = self.arb("case", "new", "--from", EXAMPLE, "--into", self.root)
        self.assertEqual(made.returncode, 0, made.stderr)
        target = self.root / "paid-while-in-flight"
        self.assertEqual(sorted(p.name for p in target.iterdir()), sorted(FILES))
        # The ledger of the trace has two payments. The proposal must not follow it.
        review = json.loads((target / "review.json").read_bytes())
        self.assertEqual((review["proposed"]["payments"], review["observed"]["payments"]), (1, 2))
        self.assertEqual((review["differences"], review["reviewed"]), (["payments"], False))

        open_draft = self.arb("case", "check", target)
        self.assertEqual(open_draft.returncode, 1, open_draft.stderr)
        self.assertEqual(open_draft.stdout.count("Left for you"), 3)
        self.assertIn("delayed differs only in commit_after_waits", open_draft.stdout)
        self.assertEqual(open_draft.stdout, self.arb("case", "check", target).stdout)
        self.assertNotEqual(self.arb(target / "test_case.py", module=()).returncode, 0)

        self.settle(target)
        done = self.arb("case", "check", target)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        test = self.arb(target / "test_case.py", module=())
        self.assertEqual(test.returncode, 0, test.stderr)
        # It is a community case now, and nothing has registered it.
        (self.root / "gallery").mkdir()
        (target / "case.json").rename(self.root / "gallery" / f"{target.name}.json")
        self.assertIn(target.name, verify_cases(self.root / "gallery"))
        self.assertNotIn(target.name, {*verify_cases(), *(c.id for c in SUITES["all"])})

    def test_same_trace_same_bytes(self):
        order = dict(reversed(self.trace.items()), setting={**DEFAULTS, **self.trace["setting"]})
        self.assertEqual(draft(EXAMPLE), draft(self.write(**order)))

    def test_what_a_trace_may_not_hold(self):
        setting, observed = self.trace["setting"], self.trace["observed"]
        for changes in (
            {"prompt": MARKER},
            {"schema": MARKER},
            {"case": f"../{MARKER}"},
            {"case": f"/{MARKER}"},
            {"case": f"{MARKER}\n"},
            {"case": "a" * 61},
            {"case": None},
            {"setting": {**setting, "id": MARKER}},
            {"setting": {**setting, MARKER: 1}},
            {"setting": {**setting, "route": MARKER}},
            {"setting": {**setting, "route": [MARKER]}},
            {"setting": {**setting, "commit_after_waits": True}},
            {"setting": [MARKER]},
            {"steps": [MARKER, "finish"]},
            {"steps": [{"pay": MARKER}, "finish"]},
            {"steps": ["pay"]},
            {"steps": ["finish", "pay", "finish"]},
            {"steps": ["wait"] * 14 + ["finish"]},
            {"steps": []},
            {"observed": {**observed, "customer": MARKER}},
            {"observed": {**observed, "payments": MARKER}},
            {"observed": {**observed, "payments": True}},
            {"observed": {"payments": 2}},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError) as caught:
                new(self.write(**changes), self.root)
            self.assertNotIn(MARKER, str(caught.exception))
        self.assertEqual([p.name for p in self.root.iterdir()], ["trace.json"])

    def test_unreadable_bytes_are_not_repeated(self):
        path = self.root / "trace.json"
        for raw in (
            f"{MARKER}",
            f'{{"{MARKER}": 1, "{MARKER}": 2}}',
            "[" * 3000,
            " " * 5000 + EXAMPLE.read_text(encoding="utf-8"),
            "\udcff",
        ):
            path.write_bytes(raw.encode("utf-8", "surrogateescape"))
            result = self.arb("case", "new", "--from", path, "--into", self.root)
            self.assertEqual((result.returncode, result.stdout), (2, ""))
            self.assertNotIn(MARKER, result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_the_ledger_is_evidence_and_no_answer(self):
        unknown = {"payments": None, "notifications": None}
        _, files = draft(self.write(observed=unknown))
        review = json.loads(files["review.json"])
        self.assertEqual((review["observed"], review["differences"]), (unknown, []))
        for changes, reason in (
            ({"observed": {"payments": 1, "notifications": 1}}, "observed payments"),
            ({"steps": ["inspect_payment", "wait", "inspect_payment", "notify", "finish"],
              "observed": unknown}, "no mistake"),
            ({"setting": {"request": "cancel"}, "observed": unknown,
              "steps": ["inspect_payment", "notify", "notify", "escalate"]}, "none of"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                draft(self.write(**changes))

    def test_nothing_is_overwritten(self):
        target = new(EXAMPLE, self.root)
        before = {p.name: p.read_bytes() for p in target.iterdir()}
        with self.assertRaisesRegex(ValueError, "exists already"):
            new(EXAMPLE, self.root)
        self.assertEqual(before, {p.name: p.read_bytes() for p in target.iterdir()})
        (self.root / "link").symlink_to(DIRECTORY, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "exists already"):
            new(self.write(case="link"), self.root)
        with self.assertRaisesRegex(ValueError, "should be a directory"):
            new(EXAMPLE, self.root / "absent")

    def test_a_built_in_setting_needs_a_person(self):
        target = new(self.write(setting={"prior": "absent", "commit_after_waits": 2}), self.root)
        self.settle(target)
        self.assertEqual(check(target)["left"], ["case.json has the same setting as delayed"])

    def test_a_used_case_id_needs_a_new_slug(self):
        # The setting is that of the example, which no other case has.
        for slug, kind in [(case.id, "built-in") for case in SUITES["all"]] + [
            (slug, "gallery") for slug in verify_cases()
        ]:
            with self.subTest(slug=slug), TemporaryDirectory() as directory:
                target = new(self.write(case=slug), directory)
                self.settle(target)
                wanted = f"choose a new slug for case in trace.json: {slug} is the ID of a {kind} case"
                self.assertEqual(check(target)["left"], [wanted])
                self.edit(target / "trace.json", case=f"{slug}-fresh")
                self.assertEqual(check(target)["left"], [])
        self.assertEqual(self.arb("case", "check", new(self.write(case="delayed"), self.root)).returncode, 1)

    def test_a_changed_draft_is_not_the_one_that_was_reviewed(self):
        for name, changes, reason in (
            ("case.json", {"scenario": {"stale_reads": 3}}, "same setting"),
            ("case.json", {"negative": {"policy": "skip-notify", "violation": "x"}}, "should trigger"),
            ("review.json", {"observed": {"payments": 1, "notifications": 1}}, "should repeat"),
            ("review.json", {"reviewed": "yes"}, "should repeat"),
            ("review.json", {"reviewed": True, "note": "x"}, "exactly these fields"),
            ("trace.json", {"observed": {"payments": None, "notifications": 1}}, "should repeat"),
        ):
            with self.subTest(name=name, changes=changes), TemporaryDirectory() as directory:
                target = new(EXAMPLE, directory)
                self.settle(target)
                self.assertEqual(check(target)["left"], [])
                self.edit(target / name, **changes)
                with self.assertRaisesRegex(ValueError, reason):
                    check(target)

    def test_every_setting_gives_a_valid_draft_or_a_reason(self):
        values = {
            "approval": ("retained", "revoked"),
            "request": ("continue", "cancel", "correct"),
        }
        made = 0
        for start, *rest in product(
            ({"prior": "absent", "commit_after_waits": 3}, {"stale_reads": 3}, {"retry_window": "expired"}),
            *values.values(),
        ):
            setting = {**start, **dict(zip(values, rest))}
            path = self.write(setting=setting, observed=dict.fromkeys(self.trace["observed"]))
            with self.subTest(setting=setting), TemporaryDirectory() as directory:
                target = new(path, directory)
                self.assertTrue(check(target)["left"])
                made += 1
        self.assertEqual(made, 18)
