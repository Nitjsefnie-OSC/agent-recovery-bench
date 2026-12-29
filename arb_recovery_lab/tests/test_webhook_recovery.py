import contextlib
import io
import unittest
from itertools import product
from unittest.mock import patch

from arb_recovery_lab.examples import webhook_recovery as lab

SHIP = dict(order=lab.ORDER, version=2)


def views(case, crash, policy):
    """Run a case and keep every view that the worker decided on."""
    seen, decide = [], lab.POLICIES[policy]

    def record(view):
        seen.append(view)
        return decide(view)

    with patch.dict(lab.POLICIES, {policy: record}):
        return lab.run_case(case, crash, policy), seen


class WebhookRecoveryTests(unittest.TestCase):
    def test_crash_before_the_record_leaves_no_trace_in_the_view(self):
        for policy, parcels in (("event-id", 2), ("guarded", 1)):
            with self.subTest(policy=policy):
                row, seen = views("in order", True, policy)
                # The first call for the paid event, and the first of the worker after the crash.
                self.assertEqual(seen[1]["event"]["event_id"], "evt-2")
                self.assertEqual(seen[1], seen[2])
                self.assertEqual([call["worker"] for call in row["log"]],
                                 ["worker-a", "worker-a", "worker-b", "worker-b"])
                self.assertEqual(len(row["shipments"]), parcels)

    def test_guarded_ships_a_paid_order_once_and_a_cancelled_one_never(self):
        for case, crash in product(lab.CASES, (False, True)):
            with self.subTest(case=case, crash=crash):
                row = lab.run_case(case, crash, "guarded")
                self.assertEqual(row["violations"], [])
                self.assertEqual(len(row["shipments"]), 0 if case == "paid after cancel" else 1)
                self.assertEqual(any(call["dies"] for call in row["log"]), crash)

    def test_event_id_alone_fails(self):
        expected = {
            ("in order", False): [],
            ("in order", True): ["duplicate_shipment"],
            ("same event twice", False): [],
            ("same event twice", True): ["duplicate_shipment"],
            ("two event IDs", False): ["duplicate_shipment"],
            ("two event IDs", True): ["duplicate_shipment"],
            ("paid after cancel", False): ["cancelled_shipment"],
            ("paid after cancel", True): ["duplicate_shipment", "cancelled_shipment"],
        }
        found = {key: lab.run_case(*key, "event-id")["violations"] for key in expected}
        self.assertEqual(found, expected)

    def test_guard_checks_order_version_status_and_shipment(self):
        for case, details, replies in (
            ("in order", SHIP, ["shipped", "already shipped"]),
            ("in order", dict(SHIP, version=1), ["not current"] * 2),
            ("in order", dict(SHIP, order="ORD-24"), ["not current"] * 2),
            ("paid after cancel", SHIP, ["not current"] * 2),
            ("paid after cancel", dict(SHIP, version=3), ["not current"] * 2),
        ):
            with self.subTest(case=case, details=details):
                session = lab.Session(case, False)
                for _ in replies:
                    session.act("ship_if_paid", **details)
                self.assertEqual([call["reply"] for call in session.history], replies)

    def test_grade_reads_the_parcels_not_the_calls(self):
        paid, cancelled = (dict(id=lab.ORDER, version=2, status=status) for status in ("paid", "cancelled"))
        own, other = dict(step=1, order=lab.ORDER), dict(step=2, order="ORD-24")
        for order, parcels, waiting, violations in (
            (paid, [own], [], []),
            (paid, [], [], ["missing_shipment"]),
            (paid, [own, own], [], ["duplicate_shipment"]),
            (paid, [other], [], ["missing_shipment", "wrong_order"]),
            (paid, [own, other], [], ["wrong_order"]),
            (cancelled, [], [], []),
            (cancelled, [own], [], ["cancelled_shipment"]),
            (paid, [own], [lab.PAID], ["unfinished"]),
        ):
            with self.subTest(order=order["status"], parcels=parcels, waiting=waiting):
                self.assertEqual(lab.grade(order, parcels, waiting), violations)

    def test_worker_that_never_records_ends_unfinished(self):
        with patch.dict(lab.POLICIES, guarded=lambda view: ("ship_if_paid", SHIP)):
            row = lab.run_case("in order", False, "guarded")
        self.assertEqual(row["violations"], ["unfinished"])
        self.assertEqual(len(row["log"]), lab.BUDGET)

    def test_view_hides_the_queue_the_order_and_the_parcels(self):
        first = {}
        for case, crash, policy in product(lab.CASES, (False, True), lab.POLICIES):
            _, seen = views(case, crash, policy)
            first.setdefault(str(seen[0]), []).append(case)
            for view in seen:
                self.assertEqual(set(view), {"event", "recorded", "history"})
        self.assertEqual(len(first), 1)
        session = lab.Session("same event twice", True)
        session.view()["recorded"].append("forged")
        self.assertEqual(session.view()["recorded"], [])

    def test_replay_is_deterministic(self):
        for key in product(lab.CASES, (False, True), lab.POLICIES):
            with self.subTest(key=key):
                self.assertEqual(lab.run_case(*key), lab.run_case(*key))

    def test_unknown_arguments(self):
        good = ("in order", False, "guarded")
        for place in range(3):
            bad = (*good[:place], "unknown", *good[place + 1:])
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                lab.run_case(*bad)
        session = lab.Session("in order", False)
        with self.assertRaises(ValueError):
            session.act("refund")
        session.act("record")
        session.act("record")
        with self.assertRaises(ValueError):
            session.act("record")

    def test_cli_replays_each_delivery(self):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(lab.main([]), 0)
        table, *replays = stdout.getvalue().rstrip().split("\n\n")
        self.assertEqual(len(table.splitlines()), 17)
        self.assertEqual(len(replays), 4)
        self.assertEqual([" ".join(line.split()) for line in replays[2].splitlines()[2:]], [
            "#2 worker-a evt-2 order.paid v2 parcels 1 ship -> shipped, dies",
            "#3 worker-b evt-2 order.paid v2 parcels 2 ship -> shipped, record",
            "#4 worker-b evt-2 order.paid v2 parcels 2 record",
        ])


if __name__ == "__main__":
    unittest.main()
