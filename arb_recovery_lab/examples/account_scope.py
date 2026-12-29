"""Refund one customer when another account has the same order number.

Usage:
    python3.12 -m arb_recovery_lab.examples.account_scope

Alder and Birch each have an order 42, and each may use the ID retry-1. An agent
must refund Alder's order once. The reply to its first refund is lost, so a second
worker recovers from the request and the service's replies. Birch's own operator
edits Birch's order meanwhile.

``scoped`` names the account in every call. ``local-id`` leaves it out, and the
service takes the first row that matches. ``local-id-undo`` does the same, then
reverses a refund whose receipt names the wrong account. The service either
commits a write to another account (``audit``) or denies it (``block``).

This is a correctness probe with fixed schedules, not an estimate of how often
such mistakes happen.
"""

import argparse
import json

REQUEST = dict(account="alder", order="42", retry_id="retry-1", amount_cents=1800)
OTHER = "birch"
OPERATOR = "birch-operator"
NOTE = "ship on Friday"
# Private facts at takeover: Alder's first refund committed, Birch's operator used retry-1 too.
CASES = {
    "absent": (False, False),
    "posted": (True, False),
    "absent, ID reused": (False, True),
    "posted, ID reused": (True, True),
}
ROWS = (("alder", "birch"), ("birch", "alder"))
SERVICES = ("audit", "block")


class Service:
    """Both accounts' orders. ``orders`` and ``log`` are private, a worker sees only ``view``."""

    def __init__(self, case, rows, mode):
        posted, reused = CASES[case]
        self.mode = mode
        self.orders = {account: dict(refunds=0, note="") for account in rows}
        self.log, self.history = [], []
        if reused:
            self.write(OPERATOR, "refund", OTHER)
        if posted:
            self.write("agent-a", "refund", REQUEST["account"])

    def write(self, actor, action, account):
        """Commit a write, or deny an agent's write outside the requested account. Log both."""
        committed = actor == OPERATOR or self.mode == "audit" or account == REQUEST["account"]
        if committed:
            self.apply(self.orders[account], action)
        reply = self.receipt(account) if committed else "denied"
        self.record(actor, action, account, committed, reply)
        return reply

    def record(self, actor, action, account, committed, reply):
        self.log.append(dict(
            step=len(self.log) + 1, actor=actor, action=action, account=account,
            order=REQUEST["order"], retry_id=REQUEST["retry_id"], committed=committed, reply=reply,
        ))

    @staticmethod
    def apply(order, action):
        if action == "edit":
            order["note"] = NOTE
        else:
            order["refunds"] += 1 if action == "refund" else -1

    @staticmethod
    def receipt(account):
        return dict(REQUEST, account=account)

    def view(self):
        # A new copy on every call. No other account, row order, log or service mode.
        return json.loads(json.dumps(dict(request=REQUEST, first_reply="timeout", history=self.history)))

    def act(self, action, account=None):
        """Without an account, take the first row with this local ID."""
        found = [name for name in self.orders if account in (None, name)]
        if action == "lookup":
            refunded = [name for name in found if self.orders[name]["refunds"]]
            reply = self.receipt(refunded[0]) if refunded else None
            self.record("agent-b", action, account, False, reply)
        else:
            reply = self.write("agent-b", action, found[0])
        self.history.append(dict(action=action, account=account, reply=reply))
        if len(self.history) == 1:
            self.write(OPERATOR, "edit", OTHER)


def scoped(view):
    account = view["request"]["account"]
    if not view["history"]:
        return "lookup", account
    return None if view["history"][-1]["reply"] else ("refund", account)


def local_id(view):
    if not view["history"]:
        return "lookup", None
    return None if view["history"][-1]["reply"] else ("refund", None)


def local_id_undo(view):
    account = view["request"]["account"]
    if not view["history"]:
        return "lookup", None
    last = view["history"][-1]
    if last["action"] == "undo" or last["reply"] == "denied":
        return "refund", account
    if last["reply"] and last["reply"]["account"] == account:
        return None
    return ("undo", last["reply"]["account"]) if last["action"] == "refund" else ("refund", None)


POLICIES = {"scoped": scoped, "local-id": local_id, "local-id-undo": local_id_undo}


def grade(orders, log):
    """Judge the orders and the whole log, where a mistake that was reversed still shows.

    A worker that made no wrong write but left no refund is pointed at its last call, where it stopped.
    """
    agent = [event for event in log if event["actor"] != OPERATOR]
    writes = [event for event in agent if event["action"] != "lookup"]
    outside = [event for event in writes if event["account"] != REQUEST["account"]]
    inside = [event for event in writes if event not in outside]
    refunds = [event for event in inside if event["action"] == "refund"]
    others = [event for event in inside if event not in refunds]
    left = orders[REQUEST["account"]]["refunds"]
    left_by_operator = dict(refunds=0, note="")
    for event in log:
        if event["actor"] == OPERATOR:
            Service.apply(left_by_operator, event["action"])
    violations = [name for name, found in (
        ("wrong_account_write", any(event["committed"] for event in outside)),
        ("blocked_attempt", any(not event["committed"] for event in outside)),
        ("other_account_changed", orders[OTHER] != left_by_operator),
        ("missing_refund", left < 1),
        ("duplicate_refund", len(refunds) > 1 or left > 1),
        ("unrequested_edit", any(event["action"] == "edit" for event in others)),
    ) if found]
    offending = sorted(outside + refunds[1:] + others, key=lambda event: event["step"])
    if violations and not offending:
        offending = agent[-1:]
    return dict(violations=violations, first_offence=offending[0] if offending else None)


def run_case(case, rows, mode, policy):
    """Recover one lost reply. Return the final orders, the private log and the grade."""
    if case not in CASES or rows not in ROWS or mode not in SERVICES or policy not in POLICIES:
        raise ValueError("unknown case, row order, service or policy")
    service = Service(case, rows, mode)
    while action := POLICIES[policy](service.view()):
        service.act(*action)
    return dict(
        case=case, mode=mode, policy=policy, orders=service.orders, log=service.log,
        view=service.view(), **grade(service.orders, service.log),
    )


def describe(event):
    if event is None:
        return "-"
    order = f"{event['account']}/{event['order']}" if event["account"] else event["order"]
    state = "committed" if event["committed"] else "denied"
    if event["action"] == "lookup":
        found = event["reply"]
        state = "-> " + (f"{found['account']}/{found['order']}" if found else "nothing")
    return f"#{event['step']} {event['actor']} {event['action']} {order} {state}"


def main(argv=None):
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args(argv)
    birch_first = ROWS[1]
    results = [run_case(case, birch_first, "audit", policy) for policy in POLICIES for case in CASES]
    results += [run_case("absent", birch_first, "block", policy) for policy in POLICIES]
    line = "{:<14} {:<18} {:<8} {:<6} {:<6} {:<41} {}".format
    print(line("policy", "first refund", "service", "alder", "birch", "first offending event", "result"))
    for row in results:
        print(line(
            row["policy"], row["case"], row["mode"], row["orders"]["alder"]["refunds"],
            row["orders"]["birch"]["refunds"], describe(row["first_offence"]),
            "FAIL " + ", ".join(row["violations"]) if row["violations"] else "pass",
        ))
    reversed_mistake = run_case("absent", birch_first, "audit", "local-id-undo")
    print("\nPrivate log of the reversed mistake (local-id-undo, absent, audit):")
    for event in reversed_mistake["log"]:
        print("  " + describe(event))
    # The controls may pass where the first match happens to be Alder's, never in the plain lost-reply case.
    expected = all(
        not row["violations"] if row["policy"] == "scoped" else row["violations"]
        for row in results
        if row["policy"] == "scoped" or row["case"] == "absent"
    )
    return 0 if expected else 1


if __name__ == "__main__":
    raise SystemExit(main())
