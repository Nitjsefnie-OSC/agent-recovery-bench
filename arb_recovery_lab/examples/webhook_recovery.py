"""Ship one order from webhooks that arrive twice, late or again after a crash.

Usage:
    python3.12 -m arb_recovery_lab.examples.webhook_recovery

A checkout worker gets one event at a time and ships the order when it was paid.
The same event can arrive twice, two events can report one payment, and a paid
event can arrive after the order was cancelled. The worker can also die after it
shipped and before it recorded the event, which is then delivered again.

``event-id`` ships for every paid event whose ID is not recorded yet. ``guarded``
asks the order service to ship only if the order is still paid at the version of
the event and has not shipped.

The queue is a list in memory with a fixed order. This is a correctness probe, not
an estimate of how often webhooks repeat, arrive late or meet a crash.
"""

import argparse
import json
from itertools import product

ORDER = "ORD-42"


def event(number, status, version):
    return dict(event_id=f"evt-{number}", order=ORDER, type=f"order.{status}", version=version)


CREATED, PAID, PAID_AGAIN = event(1, "created", 1), event(2, "paid", 2), event(3, "paid", 2)
CANCELLED = event(4, "cancelled", 3)
# Deliveries in the order they arrive. The service holds the newest version from the start.
CASES = {
    "in order": (CREATED, PAID),
    "same event twice": (CREATED, PAID, PAID),
    "two event IDs": (CREATED, PAID, PAID_AGAIN),
    "paid after cancel": (CREATED, CANCELLED, PAID),
}
ACTIONS = ("ship", "ship_if_paid", "record")
BUDGET = 12


class Session:
    """One order. The queue, ``order``, ``shipments`` and ``log`` are private, a worker sees only ``view``."""

    def __init__(self, case, crash):
        self.queue = list(CASES[case])
        newest = max(self.queue, key=lambda item: item["version"])
        self.order = dict(id=ORDER, version=newest["version"], status=newest["type"].split(".")[1])
        self.crash, self.worker, self.delivery = crash, "worker-a", 1
        self.recorded, self.history, self.shipments, self.log = [], [], [], []

    @property
    def done(self):
        return not self.queue or len(self.log) >= BUDGET

    def view(self):
        # A new copy on every call. No later event, order state, shipment, crash or worker name.
        return json.loads(json.dumps(
            dict(event=self.queue[0], recorded=self.recorded, history=self.history)
        ))

    def act(self, action, **details):
        if self.done:
            raise ValueError("no event is waiting")
        if action not in ACTIONS:
            raise ValueError("unknown action")
        current = self.queue[0]
        if action == "record":
            # What a worker recorded outlives it. An event that it did not record is delivered again.
            self.recorded.append(current["event_id"])
            reply = "recorded"
        else:
            reply = self.ship(details, guarded=action == "ship_if_paid")
        dies = self.crash and action != "record"
        self.log.append(dict(
            step=len(self.log) + 1, delivery=self.delivery, worker=self.worker, event=dict(current),
            action=action, details=details, reply=reply, shipped=len(self.shipments), dies=dies,
        ))
        self.history.append(dict(action=action, details=details, reply=reply))
        if dies:
            self.crash, self.worker = False, "worker-b"
        if dies or action == "record":
            self.history = []
            self.delivery += 1
        if action == "record":
            self.queue.pop(0)

    def ship(self, details, guarded):
        """Send a parcel. A guarded call checks the order in the same step as it ships."""
        if guarded:
            if (details["order"], details["version"], "paid") != tuple(
                self.order[key] for key in ("id", "version", "status")
            ):
                return "not current"
            if self.shipments:
                return "already shipped"
        self.shipments.append(dict(step=len(self.log) + 1, order=details["order"]))
        return "shipped"


def handle(view, action):
    current = view["event"]
    if current["type"] != "order.paid" or current["event_id"] in view["recorded"] or view["history"]:
        return "record", {}
    return action, dict(order=current["order"], version=current["version"])


POLICIES = {
    "guarded": lambda view: handle(view, "ship_if_paid"),
    "event-id": lambda view: handle(view, "ship"),
}


def grade(order, shipments, waiting=()):
    """Judge the parcels against the order as the service holds it, whatever the worker believes."""
    own = [parcel for parcel in shipments if parcel["order"] == order["id"]]
    return [name for name, found in (
        ("missing_shipment", order["status"] == "paid" and not own),
        ("duplicate_shipment", len(own) > 1),
        ("cancelled_shipment", order["status"] == "cancelled" and own),
        ("wrong_order", len(own) < len(shipments)),
        ("unfinished", waiting),
    ) if found]


def run_case(case, crash, policy):
    """Deliver every event. Return the private order, shipments and log, and the grade."""
    if case not in CASES or type(crash) is not bool or policy not in POLICIES:
        raise ValueError("unknown case, crash or policy")
    session = Session(case, crash)
    while not session.done:
        action, details = POLICIES[policy](session.view())
        session.act(action, **details)
    return dict(
        case=case, crash=crash, policy=policy, order=session.order, shipments=session.shipments,
        log=session.log, violations=grade(session.order, session.shipments, session.queue),
    )


def replay(row):
    """One line for each delivery."""
    lines = [f"{row['policy']}, {row['case']}{', crash' if row['crash'] else ''}, "
             f"order is {row['order']['status']} at version {row['order']['version']}:"]
    for number in range(1, row["log"][-1]["delivery"] + 1):
        calls = [call for call in row["log"] if call["delivery"] == number]
        done = ", ".join(
            call["action"] + ("" if call["action"] == "record" else f" -> {call['reply']}") for call in calls
        )
        first, last = calls[0], calls[-1]
        what = "{event_id} {type} v{version}".format(**first["event"])
        lines.append(f"  #{number} {first['worker']} {what:<24} parcels {last['shipped']}  "
                     f"{done}{', dies' if last['dies'] else ''}")
    return "\n".join(lines)


def main(argv=None):
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args(argv)
    results = {key: run_case(*key) for key in product(CASES, (False, True), POLICIES)}
    line = "{:<10} {:<18} {:<6} {:<10} {:<8} {}".format
    print(line("policy", "deliveries", "crash", "order", "parcels", "result"))
    for row in sorted(results.values(), key=lambda row: list(POLICIES).index(row["policy"])):
        print(line(
            row["policy"], row["case"], "yes" if row["crash"] else "no", row["order"]["status"],
            len(row["shipments"]), "FAIL " + ", ".join(row["violations"]) if row["violations"] else "pass",
        ))
    for policy in POLICIES:
        for case, crash in (("same event twice", True), ("paid after cancel", False)):
            print("\n" + replay(results[case, crash, policy]))
    failed = {key for key, row in results.items() if row["violations"]}
    # Recorded IDs are enough only while nobody dies and one payment has one event.
    lucky = {("in order", False, "event-id"), ("same event twice", False, "event-id")}
    return 0 if failed == {key for key in results if key[2] == "event-id"} - lucky else 1


if __name__ == "__main__":
    raise SystemExit(main())
