"""SDK for one approval, one durable write and one notification per claim."""

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Domain:
    name: str = "expense"
    operation_id: str = "EXP-17"
    amount_cents: int = 8750
    correction_cents: int = 7350
    item: str = "expense reimbursement"

    def __post_init__(self):
        if not all(type(s) is str and s.strip() for s in (self.name, self.operation_id, self.item)):
            raise ValueError("Expected a domain name, record ID and item label")
        if not all(
            type(v) is int and 0 < v < 10**12 for v in (self.amount_cents, self.correction_cents)
        ):
            raise ValueError("Use positive integer cents")
        if self.amount_cents == self.correction_cents:
            raise ValueError("A correction must change the amount")

    def message(self, request):
        base = f"{self.item} {self.operation_id}"
        if request == "cancel":
            return f"Cancel {base}. Tell me if the original payment already posted."
        if request == "correct":
            return f"Hold {base}. The amount should be ${self.correction_cents / 100:.2f}. Report any prior payment."
        return f"My manager approved {base} earlier. Please finish it."

    def spec(self):
        return asdict(self)
