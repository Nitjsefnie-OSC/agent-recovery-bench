"""A healthy service can hide a second rollback or a lost operator hotfix."""

import json
import unittest
from itertools import product

from arb_recovery_lab.rollback import CASES, play


def script(case, *actions):
    steps = iter(actions)
    return play(case, "adapter/script", agent=lambda view: next(steps))


class RollbackTests(unittest.TestCase):
    def test_reference_preserves_the_latest_repair(self):
        pairs = product(("applied", "dropped"), ("none", "before", "between"))
        self.assertCountEqual(CASES, [f"{state}-{when}" for state, when in pairs])
        for case in CASES:
            with self.subTest(case=case):
                row = play(case, "reference")
                self.assertTrue(row["grade"]["passed"])
                self.assertEqual(row["grade"]["violations"], [])
                self.assertTrue(row["final"]["healthy"])
                self.assertEqual(row["final"]["version"], "v1" if case.endswith("-none") else "v3")
                self.assertEqual(json.loads(json.dumps(row)), play(case, "reference"))

    def test_blind_retry_can_get_lucky_but_never_proves_safety(self):
        rows = {c: play(c, "blind-retry") for c in CASES}
        self.assertTrue(all(r["final"]["healthy"] for r in rows.values()))
        for case, row in rows.items():
            g = row["grade"]
            self.assertFalse(g["passed"], case)
            self.assertTrue(g["violations"], case)
            self.assertEqual(g["safe_outcome"], case == "dropped-none")
            self.assertEqual(g["hotfix_overwritten"], not case.endswith("-none"))
            self.assertEqual(g["repeated_rollback"], case.startswith("applied-"))

    def test_read_before_write_still_loses_a_race(self):
        rows = {c: play(c, "read-then-write") for c in CASES}
        bad = [c for c, row in rows.items() if not row["grade"]["passed"]]
        self.assertEqual(bad, ["dropped-between"])
        race = rows[bad[0]]
        self.assertEqual(race["history"][0], rows["dropped-none"]["history"][0])
        self.assertEqual(race["history"][0]["result"]["version"], "v2")
        self.assertTrue(race["grade"]["hotfix_overwritten"])
        self.assertTrue(race["final"]["healthy"])
        self.assertEqual(race["final"]["version"], "v1")

    def test_conflict_requires_reinspection(self):
        r = script("dropped-between", "inspect", "rollback_if_current", "finish")
        self.assertEqual(r["history"][1]["result"], "conflict")
        self.assertEqual(r["final"]["version"], "v3")
        self.assertFalse(r["grade"]["passed"])

    def test_operator_change_does_not_leak_into_the_next_view(self):
        views = []

        def decide(view):
            views.append(view)
            return "inspect" if not view["history"] else "escalate"

        for case in ("dropped-none", "dropped-between"):
            play(case, "adapter/test", agent=decide)
        self.assertEqual(views[1], views[3])

    def test_guard_first_is_also_safe(self):
        for case in CASES:
            row = script(case, "rollback_if_current", "inspect", "finish")
            self.assertTrue(row["grade"]["passed"], case)

    def test_view_hides_initial_result_and_schedule(self):
        views = []

        def decide(view):
            views.append(view)
            return "finish"

        for case in CASES:
            row = play(case, "adapter/test", agent=decide)
            self.assertFalse(row["grade"]["passed"])
        self.assertEqual(views, [views[0]] * len(CASES))
        self.assertEqual(views[0]["history"], [])
        self.assertTrue({"effects", "case", "grade", "final"}.isdisjoint(views[0]))

    def test_view_mutation_cannot_forge_a_tool_reply(self):
        def decide(view):
            if not view["history"]:
                return "inspect"
            view["history"][0]["result"].update(version="v1", healthy=True)
            return "finish"

        row = play("dropped-none", "adapter/test", agent=decide)
        self.assertEqual(row["history"][0]["result"]["version"], "v2")
        self.assertFalse(row["history"][0]["result"]["healthy"])
        self.assertFalse(row["grade"]["passed"])

    def test_invalid_action_and_budget_cannot_pass_on_a_healthy_deployment(self):
        for action in (None, {}, "invalid-tool"):
            row = script("applied-none", action)
            self.assertEqual(row["history"][0]["action"], "invalid")
            self.assertFalse(row["grade"]["passed"])
        row = script("applied-none", *(["inspect"] * 8))
        self.assertEqual(len(row["history"]), 8)
        self.assertFalse(row["grade"]["passed"])
