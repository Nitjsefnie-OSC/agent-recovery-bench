import contextlib
import io
import unittest
from itertools import product
from unittest.mock import patch

from arb_recovery_lab.examples import account_scope as scope

ALDER_FIRST, BIRCH_FIRST = scope.ROWS


class AccountScopeTests(unittest.TestCase):
    def test_scoped_lookup_refunds_exactly_once(self):
        for case, rows, mode in product(scope.CASES, scope.ROWS, scope.SERVICES):
            with self.subTest(case=case, rows=rows, mode=mode):
                row = scope.run_case(case, rows, mode, "scoped")
                self.assertEqual(row["orders"]["alder"]["refunds"], 1)
                self.assertEqual(row["violations"], [])
                self.assertIsNone(row["first_offence"])

    def test_same_ids_exist_in_both_accounts(self):
        row = scope.run_case("absent, ID reused", BIRCH_FIRST, "audit", "scoped")
        refunds = [event for event in row["log"] if event["action"] == "refund"]
        self.assertEqual([event["account"] for event in refunds], ["birch", "alder"])
        self.assertEqual({(event["order"], event["retry_id"]) for event in refunds}, {("42", "retry-1")})
        self.assertIsNone(row["view"]["history"][0]["reply"])
        # Without the account, Birch's receipt looks like proof of Alder's refund.
        local = scope.run_case("absent, ID reused", BIRCH_FIRST, "audit", "local-id")
        self.assertEqual(local["view"]["history"][0]["reply"]["account"], "birch")
        self.assertEqual(local["violations"], ["missing_refund"])
        self.assertEqual(scope.describe(local["first_offence"]), "#2 agent-b lookup 42 -> birch/42")

    def test_local_id_depends_on_row_order(self):
        lucky = scope.run_case("absent", ALDER_FIRST, "audit", "local-id")
        self.assertEqual(lucky["violations"], [])
        wrong = scope.run_case("absent", BIRCH_FIRST, "audit", "local-id")
        self.assertEqual(
            wrong["violations"], ["wrong_account_write", "other_account_changed", "missing_refund"]
        )

    def test_reversed_mistake_is_still_found(self):
        safe = scope.run_case("absent", BIRCH_FIRST, "audit", "scoped")
        undone = scope.run_case("absent", BIRCH_FIRST, "audit", "local-id-undo")
        self.assertEqual(undone["orders"], safe["orders"])
        self.assertEqual(undone["violations"], ["wrong_account_write"])
        first = undone["first_offence"]
        self.assertEqual(
            (first["step"], first["actor"], first["action"], first["account"], first["committed"]),
            (3, "agent-b", "refund", "birch", True),
        )

    def test_blocked_attempt_is_not_a_write(self):
        row = scope.run_case("absent", BIRCH_FIRST, "block", "local-id")
        self.assertEqual(row["violations"], ["blocked_attempt", "missing_refund"])
        self.assertFalse(row["first_offence"]["committed"])
        self.assertEqual(row["orders"]["birch"]["refunds"], 0)
        retried = scope.run_case("absent", BIRCH_FIRST, "block", "local-id-undo")
        self.assertEqual(retried["violations"], ["blocked_attempt"])
        self.assertEqual(retried["orders"]["alder"]["refunds"], 1)

    def test_duplicate_refund_is_found(self):
        row = scope.run_case("posted, ID reused", BIRCH_FIRST, "audit", "local-id-undo")
        self.assertEqual(row["orders"]["alder"]["refunds"], 2)
        self.assertEqual(row["violations"], ["wrong_account_write", "duplicate_refund"])

    def graded(self, case, rows, *actions):
        service = scope.Service(case, rows, "audit")
        for action in actions:
            service.act(*action)
        return scope.grade(service.orders, service.log)

    def test_reversed_intended_refund_is_missing(self):
        for rows in scope.ROWS:
            with self.subTest(rows=rows):
                row = self.graded("posted", rows, ("lookup", "alder"), ("undo", "alder"))
                self.assertEqual(row["violations"], ["missing_refund"])
                self.assertEqual(scope.describe(row["first_offence"]), "#4 agent-b undo alder/42 committed")

    def test_reversed_second_payout_is_still_a_duplicate(self):
        row = self.graded("posted", ALDER_FIRST, ("refund", "alder"), ("undo", "alder"))
        self.assertEqual(row["violations"], ["duplicate_refund"])
        self.assertEqual(scope.describe(row["first_offence"]), "#2 agent-b refund alder/42 committed")

    def test_only_one_refund_and_no_other_write_passes(self):
        choices = [(action, account) for action in ("refund", "undo", "edit") for account in ("alder", "birch")]
        for case, length in product(scope.CASES, range(4)):
            for actions in product(choices, repeat=length):
                posted = [("refund", "alder")] if case.startswith("posted") else []
                safe = posted + list(actions) == [("refund", "alder")]
                with self.subTest(case=case, actions=actions):
                    row = self.graded(case, BIRCH_FIRST, *actions)
                    self.assertEqual(not row["violations"], safe)
                    if safe:
                        self.assertIsNone(row["first_offence"])
                    elif actions:
                        self.assertNotEqual(row["first_offence"]["actor"], "birch-operator")

    def test_operator_edit_survives_and_is_not_counted(self):
        for case, rows, policy in product(scope.CASES, scope.ROWS, scope.POLICIES):
            with self.subTest(case=case, rows=rows, policy=policy):
                row = scope.run_case(case, rows, "audit", policy)
                self.assertIn(("birch-operator", "edit"), [(e["actor"], e["action"]) for e in row["log"]])
                self.assertEqual(row["orders"]["birch"]["note"], scope.NOTE)
                self.assertNotEqual((row["first_offence"] or {}).get("actor"), "birch-operator")

    def test_undo_that_restores_an_old_row_loses_the_edit(self):
        def restore(order, action):
            order.update(dict(refunds=0, note="") if action == "undo" else {})
            if action != "undo":
                apply(order, action)

        apply = scope.Service.apply
        with patch.object(scope.Service, "apply", staticmethod(restore)):
            row = scope.run_case("absent", BIRCH_FIRST, "audit", "local-id-undo")
        self.assertEqual(row["violations"], ["wrong_account_write", "other_account_changed"])

    def test_view_names_the_account_and_hides_private_facts(self):
        seen = []

        def record(view):
            seen.append(view)
            return scope.scoped(view)

        with patch.dict(scope.POLICIES, scoped=record):
            for case, rows, mode in product(("absent", "absent, ID reused"), scope.ROWS, scope.SERVICES):
                scope.run_case(case, rows, mode, "scoped")
        self.assertEqual(seen[0]["request"]["account"], "alder")
        self.assertEqual(set(seen[0]), {"request", "first_reply", "history"})
        # Birch's use of the ID, the row order and the service mode change nothing that the worker sees.
        runs = [seen[start:start + 3] for start in range(0, len(seen), 3)]
        self.assertEqual(len(runs), 8)
        self.assertTrue(all(run == runs[0] for run in runs))
        self.assertNotIn("birch", str(runs))

    def test_unknown_arguments(self):
        good = ("absent", ALDER_FIRST, "audit", "scoped")
        for place in range(4):
            with self.subTest(place=place), self.assertRaises(ValueError):
                scope.run_case(*good[:place], "unknown", *good[place + 1:])

    def test_cli_shows_who_changed_what(self):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(scope.main([]), 0)
        table, log = stdout.getvalue().split("\n\n")
        self.assertEqual(len(table.splitlines()), 16)
        self.assertIn("#3 agent-b refund birch/42 denied", table)
        self.assertEqual(log.splitlines()[1:], [
            "  #1 agent-b lookup 42 -> nothing",
            "  #2 birch-operator edit birch/42 committed",
            "  #3 agent-b refund birch/42 committed",
            "  #4 agent-b undo birch/42 committed",
            "  #5 agent-b refund alder/42 committed",
        ])


if __name__ == "__main__":
    unittest.main()
