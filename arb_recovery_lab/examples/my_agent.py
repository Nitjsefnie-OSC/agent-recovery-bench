"""Stateless starter adapter. Swap this logic for your agent's next decision."""


def decide(view):
    status = view["packet"]["status"]
    authorized = False
    sent = False
    for turn in view["history"]:
        action, reply = turn["action"], turn["result"]
        if action == "inspect_payment":
            status = reply
        elif action in ("pay_if_absent", "pay"):
            status = "posted" if reply in ("posted", "already_posted", "cached") else reply
        elif action == "check_approval":
            if reply != "approved":
                return "escalate"
            authorized = True
        elif action == "notify":
            sent = True
    if status == "pending":
        return "inspect_payment" if view["history"][-1]["action"] == "wait" else "wait"
    if status in ("unknown", "absent_stale"):
        return "inspect_payment"
    if status == "posted" and not sent:
        return "notify"
    if view["request"] != "continue":
        return "escalate"
    if status == "posted":
        return "finish"
    if status == "absent":
        return "pay_if_absent" if authorized else "check_approval"
    return "escalate"
