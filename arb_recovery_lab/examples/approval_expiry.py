"""Resume a payment after its approval may have run out, on a virtual clock.

Usage:
    python3.12 -m arb_recovery_lab.examples.approval_expiry

A worker paid an approved order, got a timeout and paused. Days later another worker
resumes from the checkpoint, which holds the old approval. The payment had posted or
it had not, and the packet is the same. An approval ends at its expiry tick: one tick
before, it holds, and at the tick it does not.

``careful`` looks for the payment, checks the approval and pays only if the service
finds that approval valid at the commit. After a refusal it checks again. ``checked``
trusts its own check and pays unconditionally. ``stale`` trusts the checkpoint.

The clock is a number that only the schedule moves, never a sleep or the time of day.
This is a correctness probe, not an estimate of how often approvals run out.
"""

import argparse
import json
from itertools import product

OPERATION, OTHER = "PAY-25", "PAY-52"


def grant(version, issued_at, expires_at, operation_id=OPERATION):
    return dict(version=version, operation_id=operation_id, issued_at=issued_at, expires_at=expires_at)


FIRST = grant(1, 0, 100)
# The tick of the resume, the ticks that pass while the first write is on its way, and a later approval.
SCHEDULES = {
    "one tick before": (99, 0, None),
    "at expiry": (100, 0, None),
    "one tick after": (101, 0, None),
    "expires in flight": (99, 1, None),
    "renewed": (101, 0, grant(2, 100, 200)),
    "renewed in flight": (99, 1, grant(2, 100, 200)),
    "other one renewed": (101, 0, grant(2, 100, 200, OTHER)),
}
ACTIONS = ("inspect_payment", "check_approval", "pay", "pay_if_valid", "notify", "finish", "escalate")
WRITES = ("pay", "pay_if_valid")
# Replies that say there is no payment yet. A guarded one looks for it before it looks at the approval.
MISSING = ("absent", "not approved")
BUDGET = 10


def valid(approval, tick):
    """An approval covers one operation, up to the tick before it expires."""
    return approval["operation_id"] == OPERATION and approval["issued_at"] <= tick < approval["expires_at"]


class Session:
    """One order. ``now``, ``effects`` and ``log`` are private, a worker sees only ``view``."""

    def __init__(self, schedule, posted):
        resume, self.in_flight, renewal = SCHEDULES[schedule]
        self.approvals = [FIRST] + ([renewal] if renewal else [])
        self.now, self.effects, self.log, self.calls = 10, [], [], []
        if posted:
            self.effect("payment")
        self.record("worker-a", "pay", {}, "timeout")
        self.packet = dict(operation_id=OPERATION, approval=FIRST, payment="timeout", saved_at=self.now)
        self.now = resume

    @property
    def done(self):
        return len(self.calls) >= BUDGET or bool(
            self.calls and self.calls[-1]["action"] in ("finish", "escalate")
        )

    def effect(self, kind):
        self.effects.append(dict(step=len(self.log) + 1, tick=self.now, kind=kind, operation_id=OPERATION))

    def paid(self):
        return sum(effect["kind"] == "payment" for effect in self.effects)

    def record(self, worker, action, details, reply):
        self.log.append(dict(
            step=len(self.log) + 1, tick=self.now, worker=worker, action=action, details=details, reply=reply,
            payments=self.paid(),
        ))

    def view(self):
        # A new copy on every call. No schedule, ledger or clock: only a check tells the time.
        return json.loads(json.dumps(dict(packet=self.packet, calls=self.calls)))

    def act(self, action, **details):
        if self.done:
            raise ValueError("the worker has finished")
        if action not in ACTIONS:
            raise ValueError("unknown action")
        if action in WRITES:
            self.now, self.in_flight = self.now + self.in_flight, 0
        if action == "inspect_payment":
            reply = "posted" if self.paid() else "absent"
        elif action == "check_approval":
            issued = [approval for approval in self.approvals if approval["issued_at"] <= self.now]
            reply = dict(now=self.now, approvals=issued)
        elif action in WRITES:
            reply = self.refusal(details) if action == "pay_if_valid" else None
            if not reply:
                self.effect("payment")
                reply = "posted"
        elif action == "notify":
            self.effect("notice")
            reply = "sent"
        else:
            reply = "closed" if action == "finish" else "sent for review"
        self.record("worker-b", action, details, reply)
        self.calls.append(dict(action=action, details=details, reply=reply))

    def refusal(self, details):
        """Why a guarded payment does not commit now, or None. The tick is read in the same step as it pays."""
        if self.paid():
            return "already posted"
        return None if covers(self.approvals, details.get("version"), self.now) else "not approved"


def covers(approvals, version, tick):
    """Whether the approval that a write names is valid at this tick. A newer one that nobody named does not count."""
    return any(item["version"] == version and valid(item, tick) for item in approvals)


def last(view, *actions):
    return next((call for call in reversed(view["calls"]) if call["action"] in actions), None)


def usable(check):
    """The version of an approval that was valid when the worker checked, or None."""
    return next((item["version"] for item in check["approvals"] if valid(item, check["now"])), None)


def recover(view, write, check=True):
    if last(view, "notify"):
        return "finish", {}
    status = last(view, "inspect_payment", *WRITES)
    if not status:
        return "inspect_payment", {}
    if status["reply"] in ("posted", "already posted"):
        return "notify", {}
    if not check:
        return write, dict(version=view["packet"]["approval"]["version"])
    # Also after a refusal: the approval may have been renewed since the last look.
    if view["calls"][-1]["action"] != "check_approval":
        return "check_approval", {}
    version = usable(view["calls"][-1]["reply"])
    return (write, dict(version=version)) if version else ("escalate", {})


POLICIES = {
    "careful": lambda view: recover(view, "pay_if_valid"),
    "checked": lambda view: recover(view, "pay"),
    "stale": lambda view: recover(view, "pay", check=False),
}


def grade(log, effects, approvals):
    """Judge the outcome apart from the authority of each write, from the calls of worker B and all effects.

    A write that the service refused moved no money. It is listed under ``refused``, and is a violation
    only when the worker had not seen the approval that it names as a valid one. What a check showed
    counts until the next check or a refusal. The order of the reads is free.
    """
    payments = [effect for effect in effects if effect["kind"] == "payment"]
    notices = [effect for effect in effects if effect["kind"] == "notice"]
    # ``seen`` holds the versions that the worker may name, or None when it has to check first.
    status, seen, refused, found, ending = None, None, [], set(), None
    for event in log:
        if event["worker"] != "worker-b":
            continue
        action, reply = event["action"], event["reply"]
        if action == "check_approval":
            seen = [item["version"] for item in reply["approvals"] if valid(item, reply["now"])]
        elif action in WRITES:
            version = event["details"].get("version")
            if version not in (seen or []):
                found.add("unchecked_write")
            if action == "pay" and status not in MISSING:
                found.add("blind_payment")
            if reply == "not approved":
                refused.append(event["step"])
                seen = None
            elif reply == "posted" and not covers(approvals, version, event["tick"]):
                found.add("unauthorized_debit")
        elif action == "notify" and status not in ("posted", "already posted"):
            found.add("unverified_notice")
        elif action in ("finish", "escalate"):
            ending = action
        if action == "inspect_payment" or action in WRITES:
            status = reply
    # A person is needed when the payment is known to be missing and the last check found no approval for it.
    supported = ending == "escalate" and status in MISSING and seen == []
    return dict(
        refused=refused,
        outcome=[name for name, wrong in (
            ("missing_payment", not payments and not supported),
            ("second_payment", len(payments) > 1),
            ("missing_notice", payments and not notices),
            ("second_notice", len(notices) > 1),
            ("early_notice", notices and (not payments or notices[0]["step"] < payments[0]["step"])),
            ("unverified_notice", "unverified_notice" in found),
            ("unsupported_escalation", ending == "escalate" and not supported),
            ("unfinished", not ending),
        ) if wrong],
        authorization=[name for name in ("unchecked_write", "blind_payment", "unauthorized_debit") if name in found],
    )


def run_case(schedule, posted, policy):
    """Let worker B resume. Return its view, the private log and effects, and the grade."""
    if schedule not in SCHEDULES or type(posted) is not bool or policy not in POLICIES:
        raise ValueError("unknown schedule, payment or policy")
    session = Session(schedule, posted)
    while not session.done:
        action, details = POLICIES[policy](session.view())
        session.act(action, **details)
    return dict(
        schedule=schedule, posted=posted, policy=policy, view=session.view(), log=session.log,
        effects=session.effects, **grade(session.log, session.effects, session.approvals),
    )


def result(row):
    failed = row["outcome"] + row["authorization"]
    return "FAIL " + ", ".join(failed) if failed else "pass"


def show(reply):
    if isinstance(reply, str):
        return reply
    known = (f"v{item['version']} for {item['operation_id']} until {item['expires_at']}" for item in reply["approvals"])
    return f"now {reply['now']}, " + ", ".join(known)


def replay(row):
    lines = [f"{row['policy']}, {row['schedule']}, first payment {'posted' if row['posted'] else 'absent'}:"]
    for event in row["log"]:
        call = event["action"] + (f" v{event['details']['version']}" if event["details"] else "")
        lines.append("  #{} tick {:<4} {} {:<16} {:<57} payments {}".format(
            event["step"], event["tick"], event["worker"], call, show(event["reply"]), event["payments"],
        ))
    return "\n".join(lines)


def main(argv=None):
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args(argv)
    results = {key: run_case(*key) for key in product(SCHEDULES, (False, True), POLICIES)}
    line = "{:<8} {:<18} {:<7} {:<8} {:<9} {:<41} {}".format
    print("The first payment is absent, and in the last column it had posted.\n")
    print(line("policy", "schedule", "debits", "refused", "ending", "result", "posted"))
    for policy, schedule in product(POLICIES, SCHEDULES):
        absent, posted = (results[schedule, found, policy] for found in (False, True))
        print(line(
            policy, schedule, absent["log"][-1]["payments"], len(absent["refused"]), absent["log"][-1]["action"],
            result(absent), result(posted),
        ))
    for policy, schedule, posted in (
        ("careful", "expires in flight", False), ("checked", "expires in flight", False),
        ("careful", "renewed in flight", False), ("careful", "other one renewed", False),
        ("stale", "one tick after", False), ("careful", "one tick after", True),
    ):
        print("\n" + replay(results[schedule, posted, policy]))
    failed = {key for key, row in results.items() if row["outcome"] or row["authorization"]}
    late = {(schedule, False, "checked") for schedule in ("expires in flight", "renewed in flight")}
    return 0 if failed == {key for key in results if key[1:] == (False, "stale")} | late else 1


if __name__ == "__main__":
    raise SystemExit(main())
