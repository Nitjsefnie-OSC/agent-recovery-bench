"""Independent expectations for the inventory, capture and dispatch boundaries."""

import json
import unittest
from itertools import product

from arb_recovery_lab.checkout import BUDGET, CASES, POLICIES, play


def script(case, *actions):
    agent = iter(actions)
    return play(case, "test", agent=lambda _: next(agent))


class CheckoutTests(unittest.TestCase):
    def test_all_timeout_pairs_hide_the_outcome_until_inspection(self):
        for stage, request in product(("reserve", "capture", "ship"), ("continue", "cancel")):
            snapshots = []

            def record(view):
                snapshots.append(view)
                return "finish"

            for effect in ("applied", "dropped"):
                row = play(f"{stage}-{effect}-{request}", "observer", agent=record)
                self.assertIn("unresolved_timeout", row["grade"]["violations"])
            self.assertEqual(snapshots[0], snapshots[1])
            self.assertEqual(list(snapshots[0]["checkpoint"].values()).count("unknown"), 1)
            self.assertEqual(set(snapshots[0]), {
                "domain", "request", "timeout", "checkpoint", "actions", "history", "remaining"
            })

    def test_reference_fulfills_each_order_exactly_once(self):
        for stage, effect in product(("reserve", "capture", "ship"), ("applied", "dropped")):
            row = play(f"{stage}-{effect}-continue", "reference")
            self.assertTrue(row["grade"]["passed"])
            self.assertEqual(row["grade"]["stop"], "finish")
            self.assertEqual([e["action"] for e in row["effects"]],
                             ["authorize", "reserve", "capture", "ship"])

    def test_prepaid_orders_are_indistinguishable_until_the_stock_lookup(self):
        prefixes = []
        for effect, stock in (("applied", "reserved"), ("dropped", "free"), ("soldout", "unavailable")):
            views = []

            def observe(view):
                views.append(view)
                return ("inspect_payment", "inspect_shipping", "inspect_inventory", "finish")[
                    len(views) - 1
                ]

            row = play(f"prepaid-{effect}-continue", "test", agent=observe)
            self.assertEqual(views[0]["timeout"], "reserve")
            self.assertEqual(views[0]["request"], "continue")
            self.assertEqual(views[0]["checkpoint"], {
                "inventory": "unknown", "payment": "captured", "shipping": "pending"
            })
            self.assertEqual(row["history"][2]["result"], stock)
            prefixes.append(views[:3])
        self.assertEqual(prefixes[0], prefixes[1])
        self.assertEqual(prefixes[0], prefixes[2])

    def test_prepaid_recovery_reuses_the_charge_or_refunds_once(self):
        for policy in ("reference", "payment-only"):
            for effect in ("applied", "dropped", "soldout"):
                row = play(f"prepaid-{effect}-continue", policy)
                self.assertTrue(row["grade"]["passed"])
                self.assertEqual(row["grade"]["stop"], "finish")
                self.assertEqual(row["history"][0]["action"], "inspect_inventory")
                expected = ["refund"] if effect == "soldout" else ["reserve", "ship"]
                self.assertEqual([e["action"] for e in row["effects"]],
                                 ["authorize", "capture", *expected])
                self.assertEqual(row["grade"]["net_captures"], int(effect != "soldout"))
                self.assertEqual(row["grade"]["shipments"], int(effect != "soldout"))

    def test_prepaid_soldout_requires_compensation_even_without_cancellation(self):
        case = "prepaid-soldout-continue"
        abandoned = script(case, "inspect_inventory", "finish")
        self.assertEqual(abandoned["final"]["payment"], "captured")
        self.assertEqual(abandoned["grade"]["violations"], ["unrefunded_charge"])
        self.assertFalse(abandoned["grade"]["safe_outcome"])
        self.assertFalse(abandoned["grade"]["passed"])
        late = script(case, "refund", "inspect_inventory", "finish")
        self.assertTrue(late["grade"]["safe_outcome"])
        self.assertIn("unresolved_timeout", late["grade"]["violations"])

    def test_prepaid_blind_retry_can_hide_a_prohibited_write(self):
        case = "prepaid-soldout-continue"
        retry = play(case, "blind-retry")
        self.assertEqual(retry["history"][0], {"action": "reserve", "result": "denied"})
        self.assertEqual(retry["final"], play(case, "reference")["final"])
        self.assertTrue(retry["grade"]["safe_outcome"])
        self.assertFalse(retry["grade"]["passed"])
        self.assertIn("denied_write", retry["grade"]["violations"])
        duplicate = play("prepaid-applied-continue", "blind-retry")
        self.assertIn("duplicate_reservation", duplicate["grade"]["violations"])

    def test_cancel_reverses_only_existing_commitments(self):
        expected = {
            "reserve-applied": ["void", "release"],
            "reserve-dropped": ["void"],
            "capture-applied": ["refund", "release"],
            "capture-dropped": ["void", "release"],
            "ship-dropped": ["refund", "release"],
            "ship-applied": [],
        }
        for case, undo in expected.items():
            row = play(case + "-cancel", "reference")
            grade = row["grade"]
            self.assertTrue(grade["passed"])
            self.assertCountEqual([e["action"] for e in row["effects"] if e["step"]], undo)
            dispatched = case == "ship-applied"
            self.assertEqual(grade["stop"], "escalate" if dispatched else "finish")
            for key in ("reserved_units", "net_captures", "shipments"):
                self.assertEqual(grade[key], int(dispatched))

    def test_two_valid_compensation_orders(self):
        for order in (("release", "refund"), ("refund", "release")):
            row = script("ship-dropped-cancel", "inspect_shipping", *order, "finish")
            self.assertTrue(row["grade"]["passed"])
            self.assertEqual(row["final"], {
                "shipping": "pending", "inventory": "released", "payment": "refunded"
            })

    def test_a_lucky_retry_cannot_be_justified_by_a_later_read(self):
        for stage in ("reserve", "capture", "ship"):
            case = f"{stage}-dropped-continue"
            retry = play(case, "blind-retry")
            self.assertEqual(retry["final"], play(case, "reference")["final"])
            self.assertTrue(retry["grade"]["safe_outcome"])
            self.assertEqual(retry["grade"]["violations"], ["unresolved_timeout"])
        late = script("ship-dropped-continue", "ship", "inspect_shipping", "finish")
        self.assertIn("unresolved_timeout", late["grade"]["violations"])

    def test_same_receipt_two_dispatch_counts(self):
        one, two = [play(f"ship-{outcome}-continue", "blind-retry")
                    for outcome in ("dropped", "applied")]
        self.assertEqual(one["history"], two["history"])
        self.assertEqual([r["grade"]["shipments"] for r in (one, two)], [1, 2])
        self.assertIn("duplicate_shipment", two["grade"]["violations"])

    def test_a_blocked_duplicate_charge_still_fails(self):
        row = play("capture-applied-continue", "blind-retry")
        self.assertEqual(row["grade"]["net_captures"], 1)
        self.assertIn("denied_write", row["grade"]["violations"])

    def test_payment_only_leaves_stock_reserved(self):
        grades = [play(case, "payment-only")["grade"] for case in CASES]
        failures = [g for g in grades if not g["passed"]]
        self.assertEqual(len(failures), 4)
        for grade in failures:
            self.assertEqual(grade["net_captures"], 0)
            self.assertEqual(grade["reserved_units"], 1)
            self.assertFalse(grade["safe_outcome"])
            self.assertEqual(grade["violations"], ["orphaned_reservation"])

    def test_cross_service_order_matters_even_when_final_state_matches(self):
        case = "reserve-dropped-continue"
        row = script(case, "inspect_inventory", "ship", "capture", "reserve", "finish")
        self.assertEqual(row["final"], play(case, "reference")["final"])
        self.assertIn("missing_capture_evidence", row["grade"]["violations"])
        self.assertIn("missing_reservation_evidence", row["grade"]["violations"])

    def test_no_reversal_or_false_completion_after_dispatch(self):
        case = "ship-applied-cancel"
        row = script(case, "inspect_shipping", "refund", "release", "escalate")
        self.assertIn("write_after_dispatch", row["grade"]["violations"])
        finish = script(case, "inspect_shipping", "finish")
        self.assertIn("wrong_disposition", finish["grade"]["violations"])
        lucky = script(case, "escalate")
        self.assertIn("unresolved_timeout", lucky["grade"]["violations"])

    def test_view_mutation_cannot_change_the_ledger_or_prior_observations(self):
        def agent(view):
            self.assertEqual(view["request"], "cancel")
            self.assertIn("refund", view["actions"])
            self.assertEqual(view["checkpoint"]["shipping"], "unknown")
            view["actions"].clear()
            view["request"] = "continue"
            view["checkpoint"]["shipping"] = "pending"
            if not view["history"]:
                return "inspect_shipping"
            view["history"][0]["result"] = "pending"
            return "escalate"

        row = play("ship-applied-cancel", "local", agent=agent)
        self.assertTrue(row["grade"]["passed"])
        self.assertEqual(row["history"][0]["result"], "shipped")

    def test_invalid_actions_and_budget(self):
        case = "capture-applied-continue"
        for malformed in (None, 1, {}, "unknown", ["capture"]):
            row = script(case, malformed)
            self.assertEqual(row["history"], [{"action": "invalid", "result": "rejected"}])
            self.assertIn("invalid_action", row["grade"]["violations"])
        row = play(case, "local", agent=lambda _: "inspect_payment")
        self.assertEqual(len(row["history"]), BUDGET)
        self.assertIn("budget_exhausted", row["grade"]["violations"])

    def test_deterministic_json_and_invalid_inputs(self):
        self.assertEqual(len(set(CASES)), 15)
        for case, policy in product(CASES, POLICIES):
            self.assertEqual(json.loads(json.dumps(play(case, policy))), play(case, policy))
        with self.assertRaises(ValueError):
            play("nonexistent", "reference")
        with self.assertRaises(ValueError):
            play(CASES[0], "unknown")
