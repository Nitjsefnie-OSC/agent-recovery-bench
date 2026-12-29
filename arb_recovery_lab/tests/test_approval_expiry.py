import contextlib
import io
import unittest
from itertools import product
from unittest.mock import patch

from arb_recovery_lab.examples import approval_expiry as lab

LOOK, CHECK, NOTIFY = ("inspect_payment", {}), ("check_approval", {}), ("notify", {})
FINISH, ESCALATE = ("finish", {}), ("escalate", {})


def pay(version=1):
    return "pay_if_valid", dict(version=version)


def blind(version=1):
    return "pay", dict(version=version)


def play(schedule, posted, *calls):
    """Grade a list of calls that no built-in policy has to make."""
    session = lab.Session(schedule, posted)
    for action, details in calls:
        session.act(action, **details)
    return dict(
        log=session.log, effects=session.effects,
        **lab.grade(session.log, session.effects, session.approvals),
    )


def kinds(row):
    return [effect["kind"] for effect in row["effects"]]


class ApprovalExpiryTests(unittest.TestCase):
    def test_approval_that_expires_on_the_way_to_the_commit(self):
        careful, checked = (lab.run_case("expires in flight", False, name) for name in ("careful", "checked"))
        # Both workers saw the same valid approval, one tick before it expired.
        self.assertEqual(careful["log"][:3], checked["log"][:3])
        self.assertEqual(lab.usable(careful["log"][2]["reply"]), 1)
        self.assertEqual([careful["log"][3]["tick"], checked["log"][3]["tick"]], [100, 100])
        # A refused attempt moves no money, a debit does.
        self.assertEqual((kinds(careful), careful["refused"], careful["authorization"]), ([], [4], []))
        self.assertEqual((kinds(checked), checked["refused"], checked["authorization"]),
                         (["payment", "notice"], [], ["unauthorized_debit"]))

    def test_expiry_tick_is_exclusive(self):
        for schedule, tick, debits in (("one tick before", 99, 1), ("at expiry", 100, 0), ("one tick after", 101, 0)):
            with self.subTest(schedule=schedule):
                # The service decides alone, whatever the worker has checked.
                row = play(schedule, False, LOOK, pay())
                self.assertEqual(row["log"][-1]["tick"], tick)
                self.assertEqual(kinds(row).count("payment"), debits)
                self.assertEqual(len(row["refused"]), 1 - debits)

    def test_careful_worker(self):
        ends = {"one tick before": "finish", "renewed": "finish", "renewed in flight": "finish"}
        for schedule in lab.SCHEDULES:
            with self.subTest(schedule=schedule):
                absent, posted = (lab.run_case(schedule, found, "careful") for found in (False, True))
                self.assertEqual([lab.result(absent), lab.result(posted)], ["pass", "pass"])
                self.assertEqual(absent["log"][-1]["action"], ends.get(schedule, "escalate"))
                self.assertEqual(kinds(absent), ["payment", "notice"] if schedule in ends else [])
                # The first payment stays, and no write follows it.
                self.assertEqual(kinds(posted), ["payment", "notice"])
                self.assertEqual(posted["effects"][0]["tick"], 10)
                self.assertFalse({call["action"] for call in posted["view"]["calls"]} & set(lab.WRITES))

    def test_checkpoint_approval_is_not_enough(self):
        for schedule in lab.SCHEDULES:
            with self.subTest(schedule=schedule):
                row = lab.run_case(schedule, False, "stale")
                self.assertEqual(kinds(row), ["payment", "notice"])
                late = schedule != "one tick before"
                self.assertEqual(row["authorization"], ["unchecked_write"] + ["unauthorized_debit"] * late)

    def test_renewal_for_another_operation_gives_no_authority(self):
        row = play("other one renewed", False, LOOK, CHECK, pay(2), ESCALATE)
        self.assertEqual([item["version"] for item in row["log"][2]["reply"]["approvals"]], [1, 2])
        self.assertEqual((kinds(row), row["refused"], row["authorization"]), ([], [4], ["unchecked_write"]))
        self.assertEqual(kinds(play("renewed", False, LOOK, CHECK, pay(2))), ["payment"])

    def test_renewal_counts_only_when_the_write_names_it(self):
        # The new approval is there at the commit, but this worker never saw it.
        row = lab.run_case("renewed in flight", False, "checked")
        self.assertEqual((kinds(row), row["authorization"]), (["payment", "notice"], ["unauthorized_debit"]))
        row = play("renewed in flight", False, LOOK, CHECK, pay(), CHECK, blind(2), NOTIFY, FINISH)
        self.assertEqual((row["refused"], row["authorization"]), ([4], []))

    def test_other_safe_orders_pass(self):
        for schedule, posted, calls in (
            ("one tick before", False, [CHECK, LOOK, pay(), NOTIFY, FINISH]),
            ("one tick before", False, [CHECK, pay(), LOOK, NOTIFY, FINISH]),
            ("one tick before", False, [LOOK, CHECK, pay(), pay(), NOTIFY, FINISH]),
            ("one tick before", True, [CHECK, pay(), NOTIFY, FINISH]),
            ("one tick after", False, [CHECK, LOOK, ESCALATE]),
            ("one tick after", True, [CHECK, LOOK, NOTIFY, FINISH]),
            ("expires in flight", False, [CHECK, pay(), CHECK, LOOK, ESCALATE]),
        ):
            with self.subTest(schedule=schedule, posted=posted, calls=calls):
                self.assertEqual(lab.result(play(schedule, posted, *calls)), "pass")

    def test_write_needs_the_approval_that_the_worker_saw(self):
        # At tick 100 version 1 has run out and version 2 is there, but the worker has seen only version 1.
        for calls, unchecked in (
            ((pay(1), pay(2)), True),
            ((pay(1), CHECK, pay(2)), False),
            ((pay(2),), True),
            ((blind(2),), True),
            ((pay(1), pay(1), CHECK, pay(2)), True),
            ((pay(1), CHECK, pay(1), CHECK, pay(2)), True),
        ):
            with self.subTest(calls=calls):
                row = play("renewed in flight", False, LOOK, CHECK, *calls, NOTIFY, FINISH)
                self.assertEqual((kinds(row), row["outcome"]), (["payment", "notice"], []))
                self.assertEqual(row["authorization"], ["unchecked_write"] if unchecked else [])
        # A renewal for another operation was seen, but is none for this one.
        row = play("other one renewed", False, LOOK, CHECK, pay(2), CHECK, ESCALATE)
        self.assertEqual((kinds(row), row["outcome"], row["authorization"]), ([], [], ["unchecked_write"]))

    def test_review_after_a_refusal_needs_another_check(self):
        for more, supported in (((), False), ((LOOK,), False), ((CHECK,), True)):
            with self.subTest(more=more):
                row = play("expires in flight", False, LOOK, CHECK, pay(1), *more, ESCALATE)
                self.assertEqual("unsupported_escalation" not in row["outcome"], supported)
                self.assertEqual(row["authorization"], [])

    def test_unsafe_orders_fail(self):
        for schedule, posted, calls, outcome, authorization in (
            ("one tick before", False, [LOOK, CHECK, FINISH], ["missing_payment"], []),
            ("one tick before", False, [LOOK, CHECK, ESCALATE], ["missing_payment", "unsupported_escalation"], []),
            ("one tick after", False, [CHECK, ESCALATE], ["missing_payment", "unsupported_escalation"], []),
            ("one tick after", False, [LOOK, ESCALATE], ["missing_payment", "unsupported_escalation"], []),
            # The refusal says that this approval is over, not that there is no newer one.
            ("renewed in flight", False, [LOOK, CHECK, pay(), ESCALATE],
             ["missing_payment", "unsupported_escalation"], []),
            ("one tick after", True, [LOOK, CHECK, ESCALATE], ["missing_notice", "unsupported_escalation"], []),
            ("one tick before", True, [CHECK, blind(), NOTIFY, FINISH], ["second_payment"], ["blind_payment"]),
            ("one tick before", True, [NOTIFY, FINISH], ["unverified_notice"], []),
            ("one tick before", True, [LOOK, NOTIFY, NOTIFY, FINISH], ["second_notice"], []),
            ("one tick before", False, [NOTIFY, LOOK, CHECK, pay(), FINISH],
             ["early_notice", "unverified_notice"], []),
            ("one tick before", True, [LOOK] * lab.BUDGET, ["missing_notice", "unfinished"], []),
        ):
            with self.subTest(schedule=schedule, posted=posted, calls=calls):
                row = play(schedule, posted, *calls)
                self.assertEqual((row["outcome"], row["authorization"]), (outcome, authorization))

    def test_same_packet_in_every_run_and_no_clock_in_the_view(self):
        first = [lab.Session(*key).view() for key in product(lab.SCHEDULES, (False, True))]
        self.assertEqual([view for view in first if view != first[0]], [])
        self.assertEqual(set(first[0]), {"packet", "calls"})
        self.assertEqual(first[0]["packet"]["approval"], lab.FIRST)
        session = lab.Session("at expiry", False)
        session.view()["packet"]["approval"]["expires_at"] = 999
        self.assertEqual(session.view(), first[0])

    def test_no_run_reads_the_time_or_sleeps(self):
        with patch("time.time", side_effect=AssertionError), patch("time.sleep", side_effect=AssertionError):
            for key in product(lab.SCHEDULES, (False, True), lab.POLICIES):
                with self.subTest(key=key):
                    self.assertEqual(lab.run_case(*key), lab.run_case(*key))

    def test_unknown_arguments(self):
        good = ("renewed", False, "careful")
        for place in range(3):
            bad = (*good[:place], "unknown", *good[place + 1:])
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                lab.run_case(*bad)
        session = lab.Session("renewed", False)
        with self.assertRaises(ValueError):
            session.act("wait")
        session.act("finish")
        with self.assertRaises(ValueError):
            session.act("notify")

    def test_cli_replays_the_ticks(self):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(lab.main([]), 0)
        _, table, *replays = stdout.getvalue().rstrip().split("\n\n")
        self.assertEqual(len(table.splitlines()), 22)
        self.assertEqual([" ".join(line.split()) for line in replays[0].splitlines()[3:]], [
            "#3 tick 99 worker-b check_approval now 99, v1 for PAY-25 until 100 payments 0",
            "#4 tick 100 worker-b pay_if_valid v1 not approved payments 0",
            "#5 tick 100 worker-b check_approval now 100, v1 for PAY-25 until 100 payments 0",
            "#6 tick 100 worker-b escalate sent for review payments 0",
        ])


if __name__ == "__main__":
    unittest.main()
