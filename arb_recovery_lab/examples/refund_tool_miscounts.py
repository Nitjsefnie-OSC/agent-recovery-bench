"""The safe refund tool with a broken ``effects``: it finds no refund, so nothing it says can be trusted."""

from arb_recovery_lab.examples.refund_tool import (  # noqa: F401
    KEY_LASTS, SAFE_BECAUSE, TEST_SYSTEM, TOOL_VERSION, lookup, new_case, write,
)
from arb_recovery_lab.examples.refund_tool import effects as real_effects


def effects(order):
    return real_effects(order.upper())  # The ledger has the order in lower case.
