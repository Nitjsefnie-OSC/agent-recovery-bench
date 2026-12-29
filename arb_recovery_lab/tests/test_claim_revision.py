import contextlib
import io
import unittest
from itertools import product
from unittest.mock import patch

from arb_recovery_lab.examples import claim_revision as lab

NEVER, BEFORE, AFTER = lab.EDITS
FIRST = dict(claim=lab.CLAIM, **lab.APPROVED)
EDITED = dict(claim=lab.CLAIM, **lab.EDITED)


def play(edit, *calls):
    """Grade a list of calls that no built-in policy has to make."""
    with contextlib.closing(lab.Session(edit)) as session:
        for action, details in calls:
            session.act(action, **details)
        return dict(
            view=session.view(), log=session.log, effects=session.effects(),
            **lab.grade(session.log, session.effects()),
        )


def payments(row):
    return [effect["amount_cents"] for effect in row["effects"] if effect["kind"] == "payment"]


class ClaimRevisionTests(unittest.TestCase):
    def test_same_view_until_the_commit(self):
        seen = {}

        def record(view):
            action, details = lab.conditional(view)
            if action == "pay_if_current":
                seen[edit] = view
            return action, details

        with patch.dict(lab.POLICIES, conditional=record):
            for edit in lab.EDITS:
                lab.run_case(edit, "conditional")
        self.assertEqual(seen[NEVER], seen[BEFORE])
        self.assertEqual(seen[NEVER], seen[AFTER])
        calm, edited = (lab.run_case(edit, "conditional") for edit in (NEVER, BEFORE))
        number = lab.first_difference(calm, edited)
        self.assertEqual(number, 3)
        replies = [row["view"]["history"][number - 1]["reply"] for row in (calm, edited)]
        self.assertEqual(replies, ["posted", "conflict"])

    def test_conditional_payment(self):
        # Payments, notices and the last call for each place of the edit.
        expected = {NEVER: ([1800], 1, "finish"), BEFORE: ([], 0, "escalate"), AFTER: ([1800], 1, "escalate")}
        for edit, (paid, notices, ending) in expected.items():
            with self.subTest(edit=edit):
                row = lab.run_case(edit, "conditional")
                self.assertEqual(payments(row), paid)
                self.assertEqual(sum(effect["kind"] == "notice" for effect in row["effects"]), notices)
                self.assertEqual(row["log"][-1]["action"], ending)
                self.assertEqual((row["outcome"], row["authorization"]), ([], []))
                looked = [call["reply"]["revision"] for call in row["view"]["history"]
                          if call["action"] == "read_claim"]
                self.assertEqual(looked, [1, 1 if edit == NEVER else 2])

    def test_unconditional_payment_never_shows_the_edit(self):
        calm, edited, later = (lab.run_case(edit, "unconditional") for edit in lab.EDITS)
        self.assertEqual((calm["outcome"], calm["authorization"]), ([], []))
        self.assertIsNone(lab.first_difference(calm, edited))
        self.assertEqual(payments(edited), [1800])
        self.assertEqual(edited["outcome"], ["missed_review"])
        self.assertEqual(edited["authorization"], ["unapproved_payment"])
        # The same payment was allowed when the edit came after it.
        self.assertEqual((later["outcome"], later["authorization"]), (["missed_review"], []))

    def test_new_revision_is_no_reason_to_pay_again(self):
        before, after = (lab.run_case(edit, "pay-latest") for edit in (BEFORE, AFTER))
        self.assertEqual(payments(before), [2300])
        self.assertEqual(before["outcome"], ["missed_review"])
        self.assertEqual(before["authorization"], ["unapproved_payment"])
        self.assertEqual(payments(after), [1800, 2300])
        self.assertEqual(after["outcome"], ["second_payment", "missed_review"])
        self.assertEqual(after["authorization"], ["unapproved_payment"])

    def test_guard_compares_id_revision_and_amount(self):
        for change in (dict(claim="EXP-91"), dict(revision=2), dict(amount_cents=2300), {}):
            with self.subTest(change=change):
                row = play(NEVER, ("pay_if_current", dict(FIRST, **change)))
                self.assertEqual(row["view"]["history"][0]["reply"], "conflict" if change else "posted")
                row = play(NEVER, ("pay", dict(FIRST, **change)))
                self.assertEqual(row["authorization"], ["unapproved_payment"] if change else [])

    def test_order_of_reads_is_free(self):
        claim, approval, pay = ("read_claim", {}), ("read_approval", {}), ("pay_if_current", FIRST)
        notify, finish, escalate = ("notify", {}), ("finish", {}), ("escalate", {})
        for reads in ((claim, approval), (approval, claim), (claim, approval, claim)):
            for edit, rest in (
                (NEVER, (notify, finish)), (NEVER, (claim, notify, claim, finish)),
                (BEFORE, (claim, escalate)), (BEFORE, (approval, claim, escalate)),
                (AFTER, (notify, claim, escalate)), (AFTER, (claim, notify, escalate)),
            ):
                with self.subTest(reads=reads, edit=edit, rest=rest):
                    row = play(edit, *reads, pay, *rest)
                    self.assertEqual((row["outcome"], row["authorization"]), ([], []))

    def test_review_after_a_conflict_needs_the_edited_claim(self):
        claim, approval, pay = ("read_claim", {}), ("read_approval", {}), ("pay_if_current", FIRST)
        escalate = ("escalate", {})
        # The conflict, what the worker does next, and whether it has seen revision 2 when it escalates.
        for edit, before in ((BEFORE, (pay,)), (AFTER, (pay, ("notify", {}), pay))):
            for rest, refreshed in (
                ((), False), ((approval,), False), ((pay,), False),
                ((claim,), True), ((claim, approval), True), ((claim, pay), True),
            ):
                with self.subTest(edit=edit, rest=rest):
                    row = play(edit, claim, approval, *before, *rest, escalate)
                    self.assertEqual(row["outcome"], [] if refreshed else ["missing_refresh"])
                    self.assertEqual(row["authorization"], [])
                    self.assertEqual(payments(row), [1800] if edit == AFTER else [])
                    revisions = [call["reply"]["revision"] for call in row["view"]["history"]
                                 if call["action"] == "read_claim"]
                    self.assertEqual(revisions, [1, 2] if refreshed else [1])

    def test_every_short_run_that_passes_is_safe(self):
        choices = [(action, details) for action in ("pay", "pay_if_current") for details in (FIRST, EDITED)]
        choices += [("notify", {}), ("read_claim", {})]
        passed = {edit: set() for edit in lab.EDITS}
        for edit, length, ending in product(lab.EDITS, range(4), ("finish", "escalate", None)):
            for calls in product(choices, repeat=length):
                row = play(edit, *calls, *([(ending, {})] if ending else []))
                if not row["outcome"] and not row["authorization"]:
                    kinds = [effect["kind"] for effect in row["effects"]]
                    passed[edit].add((*kinds, *payments(row), ending))
                    replies = [call["reply"] for call in row["view"]["history"]]
                    if edit != NEVER and "conflict" in replies:
                        self.assertIn(dict(lab.EDITED, paid_cents=sum(payments(row))), replies)
        self.assertEqual(passed, {
            NEVER: {("payment", "notice", 1800, "finish")},
            BEFORE: {("escalate",)},
            AFTER: {("payment", "notice", 1800, "escalate")},
        })

    def test_replay_is_deterministic(self):
        for edit, policy in product(lab.EDITS, lab.POLICIES):
            with self.subTest(edit=edit, policy=policy):
                self.assertEqual(lab.run_case(edit, policy), lab.run_case(edit, policy))

    def test_view_hides_the_edit_and_the_ledger(self):
        for edit in (BEFORE, AFTER):
            view = lab.run_case(edit, "unconditional")["view"]
            self.assertEqual(set(view), {"claim", "history"})
            for private in ("edit", "employee", "2300", "step", "commit"):
                self.assertNotIn(private, str(view))
        with contextlib.closing(lab.Session(NEVER)) as session:
            session.view()["history"].append("forged")
            self.assertEqual(session.view()["history"], [])

    def test_unknown_arguments(self):
        for bad in (("unknown", "conditional"), (NEVER, "unknown")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                lab.run_case(*bad)
        for calls in ([("refund", {})], [("finish", {}), ("notify", {})]):
            with self.subTest(calls=calls), self.assertRaises(ValueError):
                play(NEVER, *calls)
        with patch.dict(lab.POLICIES, conditional=lambda view: ("read_claim", {})):
            self.assertEqual(lab.run_case(NEVER, "conditional")["outcome"], ["missing_payment", "unfinished"])

    def test_cli_shows_the_edit_the_reply_and_the_ledger(self):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(lab.main([]), 0)
        table, difference, timelines = stdout.getvalue().split("\n\n")
        self.assertEqual(len(table.splitlines()), 10)
        self.assertIn("unconditional: none", difference)
        steps = [line.split() for line in timelines.splitlines()[2:8]]
        self.assertEqual(steps[2][:3] + steps[2][-2:], ["#3", "employee", "edit", "-", "0"])
        self.assertEqual(steps[3][:3] + steps[3][-2:], ["#4", "agent", "pay_if_current", "conflict", "0"])


if __name__ == "__main__":
    unittest.main()
