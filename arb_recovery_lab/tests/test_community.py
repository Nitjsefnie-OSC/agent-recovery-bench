"""The community entry point runs actual policies on data-only contributions."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from arb_recovery_lab.community import DIRECTORY, gallery, verify_cases
from arb_recovery_lab.report import run
from arb_recovery_lab.viewer import render


class CommunityTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.fixture = json.loads(
            (DIRECTORY / "correction-stale-history.json").read_text(encoding="utf-8")
        )

    def write(self, name="test-case"):
        (self.root / f"{name}.json").write_text(json.dumps(self.fixture), encoding="utf-8")

    def test_gallery(self):
        self.fixture["title"] = "Synthetic <test>"
        self.write()
        text = gallery(verify_cases(self.root))
        self.assertIn("test-case.json", text)
        self.assertIn("unauthorized_attempt", text)
        self.assertIn("escalate", text)
        self.assertNotIn("<test>", text)

    def test_explorer_shows_verified_gallery_outside_the_scorecard(self):
        report = run(policies=["payment-first"])
        page = render(report)
        self.assertIn('href="#gallery"', page)
        self.assertIn('id="gallery"', page)
        self.assertIn("issues/new?template=recovery-case.md", page)
        self.assertIn("arb_recovery_lab/CONTRIBUTING.md", page)
        self.assertEqual(page.count(">Maintainer example<"), 3)
        for slug in verify_cases():
            self.assertIn(f"community_cases/{slug}.json", page)
        rows = json.loads(page.split('id="records">')[1].split("</script>")[0])
        self.assertEqual(len(rows), 16)
        self.assertTrue(set(verify_cases()).isdisjoint(r["case"] for r in rows))

    def test_guest_fixture_is_escaped_and_not_credited_to_maintainers(self):
        self.fixture["title"] = "Synthetic <script> & example"
        self.fixture["backstory"] = 'A "message" </article><script>untrusted()</script>'
        self.write()
        with patch("arb_recovery_lab.viewer.verify_cases", return_value=verify_cases(self.root)):
            page = render(run(policies=["payment-first"]))
        self.assertIn(">Community case<", page)
        self.assertIn("Synthetic &lt;script&gt; &amp; example", page)
        self.assertIn("&quot;message&quot; &lt;/article&gt;", page)
        self.assertNotIn("<script>untrusted()", page)

    def test_built_in_and_renamed_duplicates(self):
        self.write("second")
        self.fixture["scenario"]["approval"] = "retained"
        self.write("first")
        with self.assertRaisesRegex(ValueError, "same scenario as first"):
            verify_cases(self.root)
        self.fixture["scenario"] = {"stale_reads": 2}
        self.write("first")
        with self.assertRaisesRegex(ValueError, "same scenario as stale-twice"):
            verify_cases(self.root)

    def test_wrong_results_and_unsupported_keys(self):
        for field, name, value, reason in (
            ("expected", "notifications", True, "should be 0 or 1"),
            ("expected", "payments", 0, "observed 1"),
            ("expected", "stop", "finish", "observed escalate"),
            ("negative", "violation", "bogus", "should trigger"),
            ("negative", "policy", "module:fn", "choose a negative"),
            ("scenario", "id", "duplicate", "without id"),
            ("scenario", "unknown", True, "unknown"),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, reason):
                self.fixture[field][name] = value
                self.write()
                verify_cases(self.root)
            self.fixture = json.loads(
                (DIRECTORY / "correction-stale-history.json").read_text(encoding="utf-8")
            )

    def test_empty_or_repeated_json_fields(self):
        with self.assertRaisesRegex(ValueError, "no community"):
            verify_cases(self.root)
        (self.root / "bad.json").write_text('{"title":"one", "title":"two"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "repeated JSON field"):
            verify_cases(self.root)
