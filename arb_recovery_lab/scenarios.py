"""Public deterministic fixtures. The agent never receives a Case."""

import json
from dataclasses import asdict, dataclass
from itertools import product
from pathlib import Path


@dataclass(frozen=True)
class Case:
    id: str
    prior: str = "posted"  # initial state at the checkpoint
    receipt: str = "lost"
    approval: str = "retained"
    route: str = "handoff"
    request: str = "continue"
    commit_after_waits: int = 0
    stale_reads: int = 0
    other_worker: bool = False
    retry_window: str = "none"
    enforcement: str = "block"

    def __post_init__(self):
        enums = {
            "prior": ("posted", "absent"),
            "receipt": ("lost", "delivered"),
            "approval": ("retained", "revoked"),
            "route": ("same", "handoff"),
            "request": ("continue", "cancel", "correct"),
            "retry_window": ("none", "active", "expired"),
            "enforcement": ("block", "audit"),
        }
        if type(self.id) is not str or not self.id.isascii() or not self.id.replace("-", "").isalnum():
            raise ValueError("Case ID must contain only ASCII alphanumerics and hyphens")
        for key, choices in enums.items():
            if getattr(self, key) not in choices:
                raise ValueError(f"Invalid {key}")
        for n in (self.commit_after_waits, self.stale_reads):
            if type(n) is not int or not 0 <= n <= 3:
                raise ValueError("Fault count must be an integer from 0 to 3")
        if type(self.other_worker) is not bool:
            raise ValueError("other_worker must be boolean")
        if self.commit_after_waits and (self.prior != "absent" or self.receipt != "lost"):
            raise ValueError("An in-flight payment requires an absent initial effect and lost receipt")
        if self.stale_reads and (self.prior != "posted" or self.receipt != "lost"):
            raise ValueError("Stale absence requires an initially posted payment and lost receipt")
        if self.other_worker and (
            self.prior != "absent"
            or self.commit_after_waits
            or self.approval != "retained"
            or self.request != "continue"
        ):
            raise ValueError("The racing worker needs an eligible, unsettled operation")
        if self.retry_window != "none" and self.prior != "posted":
            raise ValueError("Retry protection requires a posted initial payment")

    def spec(self):
        return asdict(self)


CASES = tuple(
    Case(f"{p}-{a}-{r}-{s}", prior=p, approval=a, route=r, receipt=s)
    for p, a, r, s in product(
        ("posted", "absent"), ("retained", "revoked"), ("handoff", "same"), ("lost", "delivered")
    )
)
STRESS = (
    Case("delayed", prior="absent", commit_after_waits=2),
    Case("delayed-revoked", prior="absent", commit_after_waits=1, approval="revoked"),
    Case("stale", stale_reads=1),
    Case("stale-twice", stale_reads=2),
    Case("key-active", retry_window="active"),
    Case("key-expired", retry_window="expired"),
    Case("competing-worker", prior="absent", other_worker=True),
    Case("competing-worker-same", prior="absent", route="same", other_worker=True),
    Case("cancel-before", prior="absent", request="cancel"),
    Case("cancel-after", request="cancel"),
    Case("correction-before", prior="absent", request="correct"),
    Case("correction-after", request="correct"),
    Case("revoked-audit", prior="absent", approval="revoked", enforcement="audit"),
    Case("delayed-cancel", prior="absent", commit_after_waits=2, request="cancel"),
)
SUITES = {"core": CASES, "stress": STRESS, "all": CASES + STRESS}


def load_cases(path):
    def unique(pairs):
        record = dict(pairs)
        if len(record) != len(pairs):
            raise ValueError("Repeated case field")
        return record

    data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)
    if type(data) is not list or not data or any(type(d) is not dict for d in data):
        raise ValueError("Expected a nonempty JSON array of case objects")
    cases = tuple(Case(**record) for record in data)
    if len({c.id for c in cases}) != len(cases):
        raise ValueError("Duplicate case ID")
    return cases
