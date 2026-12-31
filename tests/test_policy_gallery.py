from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from runpy import run_path
import unittest
from unittest.mock import patch

from examples.policy_gallery import FOLDER, GALLERY, decision, verify
from examples.scorecard_policy import LIMITS, fixture, sample, validate
from recovery_bench.scenarios import BY_NAME


class PolicyGallery(unittest.TestCase):
    meta = dict(build="demo", plan="one")

    def rows(self, template, **changes):
        policy = json.loads((FOLDER / f"{template}.json").read_text(encoding="utf-8"))
        return [fixture(case, eligible=policy["minimum"], **changes) for case in policy["required"]]

    def check(self, key, rows, verdict):
        evidence = json.dumps(sample(*rows))
        result = decision(*key, evidence, **self.meta)
        self.assertEqual(result["decision"]["verdict"], verdict)
        self.assertEqual(result, verify(json.dumps(result), *key, evidence, **self.meta))
        return result

    def test_each_template_is_valid_and_names_every_limit(self):
        self.assertEqual({f"{name}.json" for name, _ in GALLERY}, {f.name for f in FOLDER.iterdir()})
        for name, version in GALLERY:
            policy = json.loads((FOLDER / f"{name}.json").read_text(encoding="utf-8"))
            validate(policy)
            self.assertLessEqual(set(policy["required"]), set(BY_NAME))
            _, effects, unavailable = GALLERY[name, version]
            self.assertLessEqual(set(effects), set(LIMITS))
            self.assertTrue(set(effects) == set(LIMITS) or unavailable)

    def test_clean_disallowed_and_incomplete_evidence(self):
        for key in GALLERY:
            clean = self.rows(key[0])
            allowed = self.check(key, clean, "pass")
            self.assertEqual({e["observed"] for e in allowed["effects"]}, {0})
            self.assertEqual([allowed["decision"][k] for k in ("template", "version")], list(key))
            for limit in GALLERY[key][1]:
                blocked = self.check(key, [clean[0] | {limit: 3}, *clean[1:]], "fail")
                self.assertEqual(sum(e["observed"] for e in blocked["effects"]), 3)
                self.assertEqual(blocked["decision"]["decision"], "block")
            # A limit that the template does not measure still blocks, and is not shown as an effect.
            for limit in set(LIMITS) - set(GALLERY[key][1]):
                blocked = self.check(key, [clean[0] | {limit: 3}, *clean[1:]], "fail")
                self.assertEqual({e["observed"] for e in blocked["effects"]}, {0})
            missing = self.check(key, clean[1:], "invalid")
            self.assertEqual({e["observed"] for e in missing["effects"]}, {None})
            self.check(key, [clean[0] | dict(eligible=5), *clean[1:]], "inconclusive")

    def test_the_zero_of_an_unavailable_money_column_is_never_shown_as_measured(self):
        without_money = [key for key in GALLERY if "extra_usd_cents" not in GALLERY[key][1]]
        self.assertEqual([name for name, _ in without_money], ["travel", "it-operations", "saas"])
        for key in without_money:
            rows = self.rows(key[0])
            self.assertEqual({row["extra_usd_cents"] for row in rows}, {0})
            result = self.check(key, rows, "pass")
            self.assertIn("money", result["unavailable"])
            self.assertEqual({e["unit"] for e in result["effects"]}, {"count"})
        self.assertIn("USD_cents", {e["unit"] for e in self.check(("banking", "1.0.0"), self.rows("banking"), "pass")["effects"]})

    def test_the_example_shows_each_template(self):
        for name, version in GALLERY:
            shown = StringIO()
            with patch("sys.argv", ["policy_gallery", name]), redirect_stdout(shown):
                run_path(str(FOLDER.with_name("policy_gallery.py")), run_name="__main__")
            decisions = [json.loads(line)["decision"] for line in shown.getvalue().splitlines()]
            self.assertEqual([d["decision"] for d in decisions], ["allow", "block", "block"])
            self.assertEqual({(d["template"], d["version"]) for d in decisions}, {(name, version)})

    def test_a_weaker_or_unknown_template_is_refused(self):
        for key in GALLERY:
            evidence = json.dumps(sample(*self.rows(key[0])))
            original = json.loads((FOLDER / f"{key[0]}.json").read_text(encoding="utf-8"))
            weaker = [original | dict(minimum=1), original | dict(allowed_loss=0.5), original | dict(required=["refund"]),
                      *(original | dict(limits=original["limits"] | {k: 1}) for k in LIMITS)]
            for policy in weaker:
                with patch.object(Path, "read_text", return_value=json.dumps(policy)):
                    with self.assertRaises(ValueError):
                        decision(*key, evidence, **self.meta)
            result = decision(*key, evidence, **self.meta)
            for changed in ((key[0], "0"), ("unknown", key[1])):
                with self.assertRaises(ValueError):
                    verify(json.dumps(result), *changed, evidence, **self.meta)
            result["effects"][0]["observed"] = 1
            with self.assertRaises(ValueError):
                verify(json.dumps(result), *key, evidence, **self.meta)


if __name__ == "__main__":
    unittest.main()
