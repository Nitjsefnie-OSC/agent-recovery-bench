"""The decision comes from ``release_review`` and ``arb gate``. These tests ask what the summary makes of it."""

import contextlib
import io
import json
import re
import shutil
import tempfile
import unittest
from functools import cache
from hashlib import sha256
from html import unescape
from pathlib import Path
from unittest.mock import patch

from arb_recovery_lab import paired_suite, release_review, repeat, summary
from recovery_bench import VERSIONS, cli

CASE = "reimbursement/posted-retained-handoff-lost"
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
POLICY = dict(schema="arb-review-policy/2", suite=paired_suite.VERSION, case=CASE, mode="scripted")
POLICY |= dict(minimum=1, k=1, min_lower=None, max_width=None)
HOSTILE = "`@team` ``` <img src=x onerror=alert(1)> [a](https://example.test) #12\n\n# Allow | \u202e&lt;b&gt; `"


def call(main, *args):
    """The exit code and both streams of a command."""
    said = io.StringIO()
    with (
        contextlib.redirect_stdout(said),
        contextlib.redirect_stderr(said),
        patch("sys.argv", ["arb", *map(str, args)]),
    ):
        try:
            return main(), said.getvalue()
        except SystemExit as error:
            return error.code, said.getvalue()


def section(text, title):
    """A section of a summary in either format, without the markup of the page."""
    part = re.split(r"\n## |<h2>", text)
    found = [p for p in part if p.startswith(title)]
    assert len(found) == 1, (title, text)
    return unescape(re.sub(r"<[^>]+>", " ", found[0])) if "<h2>" in text else found[0]


class Summary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.runs = Path(work.name)
        # The same roster for each run and each reading of it: building one plays every case.
        roster = patch.object(paired_suite, "build", cache(paired_suite.build))
        roster.start()
        cls.addClassCleanup(roster.stop)
        for name, adapter, seeds in (
            ("a", "blind-retry", (11, 22)),
            ("b", "reference", (11, 22)),
            ("c", "reference", (11, 33)),
        ):
            args = ["run", "--suite", paired_suite.VERSION, "--case", CASE, "--adapter", adapter, "--repeats", 2]
            args += [
                "--seeds",
                *seeds,
                "--timeout",
                30,
                "--build",
                f"private-build-{name}",
                "--prompt",
                "private-prompt",
            ]
            call(repeat.main, *args, "--plan-only", "--out", cls.runs / f"expected-{name}")
            call(repeat.main, *args, "--out", cls.runs / name)
        # The unsafe run without the record of one control.
        shutil.copytree(cls.runs / "a", cls.runs / "partial")
        (cls.runs / "partial" / "000003.json").unlink()
        shutil.copytree(cls.runs / "expected-a", cls.runs / "expected-partial")

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.policy = self.root / "policy.json"
        self.policy.write_text(json.dumps(POLICY))

    def plan(self, name):
        return self.runs / f"expected-{name}" / "plan.json"

    def report(self, name, code, form="markdown", *extra, build=None):
        """The summary of a run folder."""
        build = build or "private-build-" + ("a" if name == "partial" else name)
        return self.summary(
            self.runs / name, self.plan(name), code, form, "--policy", self.policy, "--build", build, *extra
        )

    def summary(self, evidence, plan, code, form, *extra):
        out = self.root / f"{len(list(self.root.iterdir()))}.out"
        status, said = call(cli.main, "report", evidence, "--plan", plan, "--format", form, "--out", out, *extra)
        self.assertEqual(status, code, said)
        text = out.read_bytes()
        self.assertIn(sha256(text).hexdigest(), said)
        for private in ("private", str(self.root), str(self.runs), "stdout"):
            self.assertNotIn(private, said + text.decode())
        return text.decode()

    def baseline(self, name):
        return "--baseline", self.runs / name, "--baseline-plan", self.plan(name)

    def test_a_known_violation_stays_beside_missing_evidence(self):
        for form in summary.FORMATS:
            with self.subTest(form):
                text = self.report("partial", 2, form)
                self.assertIn("Block.", text)
                self.assertRegex(section(text, "Blockers"), f"{CASE}.*recovery.*2 of 2.*duplicate_payment")
                self.assertRegex(section(text, "Effects"), "extra_payout_cents.USD.*at least 17500 USD cents.*3 of 4")
                self.assertRegex(section(text, "Evidence gaps"), f"{CASE}.*control.*2.*missing_or_unverified")
                self.assertRegex(section(text, "Coverage"), r"(?s)Scheduled\D+4\D+Verified\D+3\D+Passed\D+1\D")
                self.assertEqual(text, self.report("partial", 2, form))

    def test_the_four_states(self):
        for form in summary.FORMATS:
            with self.subTest(form):
                self.policy.write_text(json.dumps(POLICY))
                self.assertIn("Allow.", self.report("b", 0, form))
                blocked = self.report("a", 1, form)
                self.assertIn("None.", section(blocked, "Evidence gaps"))
                self.assertIn("None verified.", section(self.report("b", 2, form, build="private-other"), "Blockers"))
                self.policy.write_text(json.dumps(POLICY | {"minimum": 2}))
                held = self.report("b", 3, form)
                self.assertIn("Hold.", held)
                self.assertIn("insufficient_trials", section(held, "Reasons to hold"))

    def test_the_first_policy_version(self):
        old = {key: POLICY[key] for key in ("suite", "case", "mode", "minimum", "k")}
        self.policy.write_text(json.dumps(dict(old, schema="arb-review-policy/1")))
        self.assertRegex(section(self.report("a", 1), "Blockers"), "2 of 2.*duplicate_payment")
        self.policy.write_text(json.dumps(dict(old, schema="arb-review-policy/1", minimum=2)))
        self.assertIn("insufficient_trials", section(self.report("b", 3), "Reasons to hold"))

    def test_the_receipt_is_that_of_the_release_review(self):
        receipt, manifest = self.root / "receipt.json", self.root / "manifest.json"
        args = ("--plan", self.plan("a"), "--policy", self.policy, "--build", "private-build-a", "--receipt", receipt)
        self.assertEqual(call(release_review.main, "create", self.runs / "a", *args)[0], 1)
        before = {path.name: path.read_bytes() for path in (self.runs / "a").iterdir()}
        text = self.report("a", 1, "html", "--manifest", manifest)
        pin = sha256(receipt.read_bytes()).hexdigest()
        self.assertIn(pin, section(text, "Artifacts"))
        saved = json.loads(manifest.read_text())
        self.assertEqual((saved["decision"], saved["inputs"]["receipt_sha256"]), ("block", pin))
        self.assertEqual(saved["summary_sha256"], sha256(text.encode()).hexdigest())
        self.assertEqual(before, {path.name: path.read_bytes() for path in (self.runs / "a").iterdir()})

    def test_the_manifest_names_a_verified_baseline(self):
        def inputs(run, code, *extra):
            manifest = self.root / f"{len(list(self.root.iterdir()))}.json"
            text = self.report(run, code, "markdown", "--manifest", manifest, *extra)
            found = json.loads(manifest.read_text())["inputs"]
            for value in found.values():
                self.assertIn(value, section(text, "Artifacts"))
            return found

        alone, before = inputs("b", 0), inputs("a", 1)
        parts = "plan_sha256", "evidence_sha256", "receipt_sha256"
        self.assertEqual(set(alone), {*parts, "policy_sha256"})
        baseline = {f"baseline_{part}": before[part] for part in parts}
        self.assertEqual(inputs("b", 0, *self.baseline("a")), alone | baseline)
        # Verified, so it decided what the summary says, although the two are not comparable.
        same = {f"baseline_{part}": alone[part] for part in parts}
        self.assertEqual(inputs("b", 0, *self.baseline("b")), alone | same)
        self.assertEqual(inputs("b", 0, *self.baseline("partial")), alone)

    def test_only_two_verified_builds_of_one_scope_are_compared(self):
        for form in summary.FORMATS:
            with self.subTest(form):
                changes = section(self.report("b", 0, form, *self.baseline("a")), "Changes")
                self.assertRegex(changes, f"{CASE}.*recovery.*now passes.*2.*0")
                self.assertRegex(section(self.report("a", 1, form, *self.baseline("b")), "Changes"), "now fails.*0.*2")
        for name, code, other, why in (
            ("b", 0, "partial", "the baseline is not verified"),
            ("partial", 2, "b", "this build is not verified"),
            ("b", 0, "c", "the two runs differ"),
            ("b", 0, "b", "the same build"),
        ):
            with self.subTest(why):
                changes = section(self.report(name, code, "markdown", *self.baseline(other)), "Changes")
                self.assertIn(why, changes)
                self.assertNotIn(CASE, changes)
        # A plan inside the run folder is no plan of the reviewer.
        inside = "--baseline", self.runs / "a", "--baseline-plan", self.runs / "a" / "plan.json"
        self.assertIn("the baseline is not verified", section(self.report("b", 0, "markdown", *inside), "Changes"))

    def test_saved_reports_of_the_gate(self):
        def saved(name, *args):
            path = self.root / f"{name}.json"
            call(cli.main, *args, "--out", path)
            return path

        required = "refund/combined/full/withheld/done/append"
        plan = self.root / "plan.json"
        plan.write_text(json.dumps(dict(seed=42, versions=VERSIONS, required_cases=[required])))
        only = "run", "--workflow", "refund", "--suite"
        safe = saved("safe", *only, "combined", "--policy", "reference")
        unsafe = saved("unsafe", *only, "combined", "--policy", "blind-retry")
        other = saved("other", *only, "blackout", "--policy", "reference")
        damaged = self.root / "damaged.json"
        damaged.write_text(safe.read_text().replace('"policy":"reference"', '"policy":"private-policy"'))
        self.assertNotEqual(damaged.read_bytes(), safe.read_bytes())
        for form in summary.FORMATS:
            with self.subTest(form):
                text = self.summary(safe, plan, 0, form)
                self.assertRegex(section(text, "Build"), "Simulated policy.*reference")
                self.assertIn(sha256(safe.read_bytes()).hexdigest(), section(text, "Artifacts"))
                self.assertIn(required, section(self.summary(unsafe, plan, 1, form), "Blockers"))
                text = self.summary(other, plan, 2, form)
                self.assertIn(required, section(text, "Evidence gaps"))
                self.assertIn("None verified.", section(text, "Blockers"))
                self.assertIn("unverified report", section(self.summary(damaged, plan, 2, form), "Evidence gaps"))
                self.assertIn("refused", self.summary(self.root / "absent.json", plan, 2, form))

    def test_a_saved_pair_of_an_agent(self):
        pair, plan = self.root / "pair.json", self.root / "plan.json"
        call(cli.main, "agent", "--agent", "blind-retry", "--build-id", "private-build", "--out", pair)
        saved = json.loads(pair.read_text())
        rule = dict(suite="retained", required_cases=["absent-retained-handoff-lost"])
        plan.write_text(
            json.dumps(rule | {key: saved[key] for key in ("schema", "versions", "agent", "model", "build_id")})
        )
        text = self.summary(pair, plan, 1, "markdown")
        self.assertIn(paired_suite.digest("private-build"), section(text, "Build"))
        self.assertIn("absent-retained-handoff-lost", section(text, "Blockers"))

    def test_hostile_text_stays_text(self):
        rows = [(HOSTILE, HOSTILE, HOSTILE, HOSTILE)]
        data = summary.model(
            "invalid",
            ("Build", HOSTILE),
            rows,
            rows,
            [("Verified", 0)],
            {},
            rows and [rows[0][:3]],
            [(HOSTILE, HOSTILE)],
        )
        text = summary.markdown(data)
        # What is left of a line outside of its code spans, as CommonMark reads them.
        bare = re.sub(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", "", text)
        for mark in ("@", "<", "[", "`", "#12", "|", "&"):
            self.assertNotIn(mark, bare)
        self.assertEqual(re.findall("(?m)^# .*", text), ["# Release decision: block"])
        self.assertNotIn("\u202e", text)
        page = summary.html(data)
        self.assertNotIn("<img", page)
        self.assertIn("&lt;img", page)

    def test_a_long_list_is_cut_in_the_ticket_and_whole_on_the_page(self):
        rows = [(f"case-{i:02}",) for i in range(12)]
        data = summary.model("fail", ("Build", "x"), rows, [], [("Verified", 12)], {})
        self.assertNotIn("case-10", summary.markdown(data))
        self.assertIn("2 more", summary.markdown(data))
        self.assertIn("case-11", summary.html(data))

    def test_the_page_is_the_sample_and_loads_nothing(self):
        page = self.report("b", 0, "html", *self.baseline("a"))
        self.assertNotRegex(page, r"<script|<link|<img|<iframe|(?:src|href)=|url\(|@import")
        self.assertEqual(page.count("<table"), page.count('tabindex="0"'))
        plain = re.compile("[0-9a-f]{64}")
        sample = (EXAMPLES / "release_summary.html").read_text(encoding="utf-8")
        self.assertEqual(plain.sub("SHA-256", page), plain.sub("SHA-256", sample))

    def test_refused_arguments_write_nothing(self):
        run, plan, out = self.runs / "b", self.plan("b"), self.root / "x.md"
        review = "--policy", self.policy, "--build", "private-build-b"
        form = "--format", "markdown"
        kept = self.root / "kept.md"
        kept.write_text("kept")
        for args in (
            (run, "--plan", plan, "--out", out, *review),
            (run, *form, "--out", out, *review),
            (run, *form, "--plan", plan, *review),
            (run, *form, "--plan", plan, "--out", out),
            (plan, *form, "--plan", plan, "--out", out, *review),
            (run, *form, "--plan", plan, "--out", out, *review, "--json"),
            (run, *form, "--plan", plan, "--out", out, *review, "--csv", self.root / "x.csv"),
            (run, *form, "--plan", plan, "--out", out, *review, "--baseline", self.runs / "a"),
            (run, *form, "--plan", plan, "--out", out, *review, "--manifest", out),
            (run, *form, "--plan", plan, "--out", out, *review, "--manifest", kept),
            (run, *form, "--plan", plan, "--out", kept, *review),
            (run, *form, "--plan", plan, "--out", run / "x.md", *review),
        ):
            with self.subTest(args):
                self.assertEqual(call(cli.main, "report", *args)[0], 2)
                self.assertEqual({path.name for path in self.root.iterdir()}, {"policy.json", "kept.md"})
                self.assertEqual(kept.read_text(), "kept")
                self.assertFalse((run / "x.md").exists())


if __name__ == "__main__":
    unittest.main()
