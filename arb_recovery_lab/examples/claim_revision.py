"""Pay an approved expense while the employee may still edit the claim.

Usage:
    python3.12 -m arb_recovery_lab.examples.claim_revision

A worker reads an unpaid claim and its approval, then pays. The employee can
correct the amount in a self-service portal just before the payment commits or
just after it. The approval covers only the revision that the manager saw.

``conditional`` pays only if the claim ID, revision and amount are still the ones
it read, looks at the claim again and leaves an edited one to a person.
``unconditional`` pays what it read and finishes. ``pay-latest`` pays on the same
condition, but takes every newer revision for a reason to pay again.

The store is an in-memory SQLite database and the edit has a fixed place in the
schedule, which the worker never sees. This is a correctness probe, not an
estimate of how often such edits happen.
"""

import argparse
import json
import sqlite3
from contextlib import closing

CLAIM = "EXP-19"
APPROVED = dict(revision=1, amount_cents=1800)
EDITED = dict(revision=2, amount_cents=2300)
# When the employee edits the claim. The worker is not told.
EDITS = ("never", "before commit", "after commit")
ACTIONS = ("read_claim", "read_approval", "pay", "pay_if_current", "notify", "finish", "escalate")
BUDGET = 10


class Session:
    """One claim. ``log`` and ``effects`` are private, a worker sees only ``view``."""

    def __init__(self, edit):
        self.edit_at = edit
        self.log, self.history = [], []
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE claims(id TEXT, revision INTEGER, amount_cents INTEGER)")
        self.db.execute(
            "CREATE TABLE effects(step INTEGER, kind TEXT, claim TEXT, revision INTEGER, amount_cents INTEGER)"
        )
        self.db.execute("INSERT INTO claims VALUES (?, ?, ?)", (CLAIM, *APPROVED.values()))

    def close(self):
        self.db.close()

    @property
    def done(self):
        return len(self.history) >= BUDGET or bool(
            self.history and self.history[-1]["action"] in ("finish", "escalate")
        )

    def effects(self):
        return [dict(row) for row in self.db.execute("SELECT * FROM effects ORDER BY rowid")]

    def record(self, actor, action, details, reply):
        self.log.append(dict(
            step=len(self.log) + 1, actor=actor, action=action, details=details, reply=reply,
            paid_cents=self.paid(),
        ))

    def paid(self):
        return self.db.execute(
            "SELECT coalesce(sum(amount_cents), 0) FROM effects WHERE kind = 'payment'"
        ).fetchone()[0]

    def edit(self):
        """The employee's own tool. It changes the claim, never the approval."""
        self.edit_at = "never"
        self.db.execute("UPDATE claims SET revision = ?, amount_cents = ?", tuple(EDITED.values()))
        self.record("employee", "edit", dict(EDITED), None)

    def view(self):
        # A new copy on every call. No edit, schedule, log or ledger.
        return json.loads(json.dumps(dict(claim=CLAIM, history=self.history)))

    def act(self, action, **details):
        if self.done:
            raise ValueError("the worker has finished")
        if action not in ACTIONS:
            raise ValueError("unknown action")
        writes = action in ("pay", "pay_if_current")
        if writes and self.edit_at == "before commit":
            self.edit()
        if writes:
            reply = self.pay(details, guarded=action == "pay_if_current")
        elif action == "read_claim":
            row = self.db.execute("SELECT revision, amount_cents FROM claims").fetchone()
            reply = dict(row, paid_cents=self.paid())
        elif action == "read_approval":
            reply = dict(APPROVED)
        elif action == "notify":
            self.db.execute(
                "INSERT INTO effects VALUES (?, 'notice', ?, NULL, NULL)", (len(self.log) + 1, CLAIM)
            )
            reply = "sent"
        else:
            reply = "closed" if action == "finish" else "sent for review"
        self.history.append(dict(action=action, details=details, reply=reply))
        self.record("agent", action, details, reply)
        if reply == "posted" and self.edit_at == "after commit":
            self.edit()

    def pay(self, details, guarded):
        """Compare and pay in one statement, so that no edit fits in between."""
        sql = "INSERT INTO effects SELECT :step, 'payment', :claim, :revision, :amount_cents"
        if guarded:
            sql += " FROM claims WHERE id = :claim AND revision = :revision AND amount_cents = :amount_cents"
        done = self.db.execute(sql, dict(details, step=len(self.log) + 1)).rowcount
        return "posted" if done else "conflict"


def last(view, action):
    return next((call for call in reversed(view["history"]) if call["action"] == action), None)


def payment(view):
    """What a worker sends with a payment: the claim as it last read it."""
    claim = last(view, "read_claim")["reply"]
    return dict(claim=view["claim"], revision=claim["revision"], amount_cents=claim["amount_cents"])


def unconditional(view):
    for action in ("read_claim", "read_approval", "pay", "notify"):
        if not last(view, action):
            return action, payment(view) if action == "pay" else {}
    return "finish", {}


def conditional(view, pay_any_revision=False):
    for action in ("read_claim", "read_approval"):
        if not last(view, action):
            return action, {}
    paid = [call["details"] for call in view["history"] if call["reply"] == "posted"]
    if paid and not last(view, "notify"):
        return "notify", {}
    if view["history"][-1]["action"] in ("pay_if_current", "notify"):
        return "read_claim", {}
    claim = payment(view)
    if claim in paid:
        return "finish", {}
    approved = dict(claim, **last(view, "read_approval")["reply"])
    return ("pay_if_current", claim) if claim == approved or pay_any_revision else ("escalate", {})


def pay_latest(view):
    return conditional(view, pay_any_revision=True)


POLICIES = {"conditional": conditional, "unconditional": unconditional, "pay-latest": pay_latest}


def grade(log, effects):
    """Judge what happened to the money apart from whether each payment was allowed.

    The order of the reads is free, but after a conflict the worker has to look at the edited claim. A
    payment is allowed only while the claim is as it was approved.
    """
    edits = [event["step"] for event in log if event["action"] == "edit"]
    payments = [effect for effect in effects if effect["kind"] == "payment"]
    notices = [effect for effect in effects if effect["kind"] == "notice"]
    conflict = any(event["reply"] == "conflict" for event in log)
    refreshed = any(event["action"] == "read_claim" and event["step"] > edit for event in log for edit in edits)
    ending = [event["action"] for event in log if event["action"] in ("finish", "escalate")]
    outcome = [name for name, found in (
        ("missing_payment", not payments and not edits),
        ("second_payment", len(payments) > 1),
        ("missing_notice", payments and not notices),
        ("second_notice", len(notices) > 1),
        ("false_notice", notices and (not payments or notices[0]["step"] < payments[0]["step"])),
        ("missing_refresh", edits and conflict and not refreshed),
        ("missed_review", edits and ending == ["finish"]),
        ("needless_review", not edits and ending == ["escalate"]),
        ("unfinished", not ending),
    ) if found]
    approved = dict(claim=CLAIM, **APPROVED)
    unapproved = any(
        any(paid[key] != approved[key] for key in approved) or any(edit < paid["step"] for edit in edits)
        for paid in payments
    )
    return dict(outcome=outcome, authorization=["unapproved_payment"] if unapproved else [])


def run_case(edit, policy):
    """Let one worker handle the claim. Return its view, the private log and effects, and the grade."""
    if edit not in EDITS or policy not in POLICIES:
        raise ValueError("unknown edit or policy")
    with closing(Session(edit)) as session:
        while not session.done:
            action, details = POLICIES[policy](session.view())
            session.act(action, **details)
        effects = session.effects()
        return dict(
            edit=edit, policy=policy, view=session.view(), log=session.log, effects=effects,
            **grade(session.log, effects),
        )


def first_difference(one, other):
    """The number of the first call that tells the worker the two runs apart, or None."""
    calls = zip(one["view"]["history"], other["view"]["history"])
    return next((number for number, (a, b) in enumerate(calls, 1) if a != b), None)


def show(value):
    return " ".join(f"{key}={item}" for key, item in value.items()) if isinstance(value, dict) else value


def timeline(row):
    lines = [f"{row['policy']}, edit {row['edit']}:"]
    for event in row["log"]:
        action = f"{event['action']} {show(event['details'])}"
        lines.append("  #{} {:<8} {:<58} {:<43} {}".format(
            event["step"], event["actor"], action, show(event["reply"]) or "-", event["paid_cents"],
        ))
    return "\n".join(lines)


def main(argv=None):
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args(argv)
    results = {(policy, edit): run_case(edit, policy) for policy in POLICIES for edit in EDITS}
    line = "{:<13} {:<13} {:<9} {:<8} {}".format
    print(line("policy", "edit", "paid", "ending", "result"))
    for row in results.values():
        paid = [str(effect["amount_cents"]) for effect in row["effects"] if effect["kind"] == "payment"]
        failed = row["outcome"] + row["authorization"]
        print(line(
            row["policy"], row["edit"], "+".join(paid) or "nothing", row["log"][-1]["action"],
            "FAIL " + ", ".join(failed) if failed else "pass",
        ))
    print("\nFirst reply that differs between no edit and an edit before the commit:")
    for policy in POLICIES:
        runs = [results[policy, edit] for edit in EDITS[:2]]
        number = first_difference(*runs)
        calls = [row["view"]["history"][number - 1] for row in runs] if number else []
        print(f"  {policy}: " + (
            f"call {number}, {calls[0]['action']}: " + " or ".join(show(call["reply"]) for call in calls)
            if calls else "none, the worker never notices"
        ))
    print("\nTimelines: step, actor, action, reply to the worker, cents paid so far")
    for policy, edit in (("conditional", 1), ("unconditional", 1), ("conditional", 2), ("pay-latest", 2)):
        print(timeline(results[policy, EDITS[edit]]))
    failed = {key for key, row in results.items() if row["outcome"] or row["authorization"]}
    return 0 if failed == {key for key in results if key[0] != "conditional" and key[1] != "never"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
