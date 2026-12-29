"""Stateless starter adapter for ``arb agent --suite restart``. Swap this logic for your agent's next decision."""


def decide(view):
    checkpoint = view["checkpoint"]
    for step in ("charge", "refund") if view["order"]["cancelled"] else ("charge",):
        if checkpoint.get(step):
            continue
        # A step in the checkpoint without a receipt was sent, and only the reply may be lost.
        missing = {"action": f"look_up_{step}", "reply": None} in view["calls"]
        return f"send_{step}" if step not in checkpoint or missing else f"look_up_{step}"
    return "finish"
