"""Kill a checkout worker again while it refunds a cancelled order.

Usage:
    python3.12 -m arb_recovery_lab.examples.compensation_restart

The first worker dies after its charge commits, so the reply is lost. The
customer cancels. A replacement worker starts the refund and is killed at one
of three points, then a last worker finishes the order. The append-only service
and the workers' checkpoint are separate SQLite files, and every worker is a
fresh process. Both policies look up the lost charge. They differ in one step:
``reconcile`` also looks up an unconfirmed refund, ``blind-retry`` sends it again.

Workers run one after another. Two at once would need a uniqueness check inside
the service, as in ``race.py``. This is a correctness probe for forced crashes,
not an estimate of how often they happen.
"""

import argparse
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Timer

ROOT = Path(__file__).resolve().parents[2]
ORDER = "ORD-42"
POLICIES = ("reconcile", "blind-retry")
# Durable refund state at each crash: refunds in the service, receipt in the checkpoint.
CRASHES = {
    "refund-uncommitted": (0, False),
    "refund-committed": (1, False),
    "refund-saved": (1, True),
}
RUNS = ("clean", *CRASHES)
TIMEOUT = 20.0


class RestartError(RuntimeError):
    """Unusable run, e.g. a worker missed its crash point. Never score partial evidence."""


def _connect(path):
    return closing(sqlite3.connect(path, timeout=TIMEOUT, isolation_level=None))


class Service:
    """The payment service. Workers see only these three replies, never the effects table."""

    def __init__(self, db, reach):
        self.db, self.reach = db, reach

    def cancelled(self):
        return self.db.execute("SELECT cancelled FROM orders").fetchone() == (1,)

    def lookup(self, operation_id):
        row = self.db.execute(
            "SELECT effect_id FROM effects WHERE operation_id = ?", (operation_id,)
        ).fetchone()
        return row and f"receipt-{row[0]}"

    def post(self, kind, operation_id):
        self.db.execute("BEGIN IMMEDIATE")
        effect_id = self.db.execute(
            "INSERT INTO effects(operation_id, kind) VALUES (?, ?)", (operation_id, kind)
        ).lastrowid
        self.reach(f"{kind}-uncommitted")
        self.db.execute("COMMIT")
        self.reach(f"{kind}-committed")
        return f"receipt-{effect_id}"


def work(service, checkpoint, policy, reach):
    """Finish the order from the checkpoint and the service's replies alone.

    ``reach`` marks the places where a run may kill this process. It returns nothing.
    """
    for kind in ("charge", "refund") if service.cancelled() else ("charge",):
        operation_id = f"{ORDER}:{kind}"
        saved = checkpoint.execute("SELECT receipt FROM steps WHERE kind = ?", (kind,)).fetchone()
        if saved is None:
            checkpoint.execute("INSERT INTO steps(kind) VALUES (?)", (kind,))
        elif saved[0]:
            continue
        # A saved step without a receipt is ambiguous: its write may have committed.
        look = saved is not None and (kind == "charge" or policy == "reconcile")
        receipt = look and service.lookup(operation_id)
        if not receipt:
            receipt = service.post(kind, operation_id)
        checkpoint.execute("UPDATE steps SET receipt = ? WHERE kind = ?", (receipt, kind))
        reach(f"{kind}-saved")


def _child(folder, policy, crash):
    def reach(point):
        if point == crash:
            print(point, flush=True)
            sys.stdin.read()  # The parent kills this process here.
            raise SystemExit("released instead of killed")

    with _connect(folder / "service.sqlite") as service, _connect(folder / "checkpoint.sqlite") as steps:
        work(Service(service, reach), steps, policy, reach)
    print("finished", flush=True)


def _worker(folder, policy, crash=None):
    """Run a worker in a new process, and kill it once it reports the crash point."""
    command = [sys.executable, "-B", "-m", "arb_recovery_lab.examples.compensation_restart"]
    child = subprocess.Popen(
        [*command, "--worker", str(folder), policy, crash or ""],
        cwd=ROOT, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    # Killing a worker that hangs also ends the reads below.
    deadline = Timer(TIMEOUT, child.kill)
    deadline.start()
    try:
        message = child.stdout.readline().strip()
        if crash and message == crash:
            child.kill()
        _, errors = child.communicate()
    finally:
        deadline.cancel()
        child.kill()
        child.wait()
    if message != (crash or "finished") or bool(crash) != bool(child.returncode):
        raise RestartError(
            f"worker reported {message or 'nothing'}, expected {crash or 'finished'} {errors}".strip()
        )


def _evidence(folder):
    with _connect(folder / "service.sqlite") as service, _connect(folder / "checkpoint.sqlite") as steps:
        return dict(
            checkpoint=dict(steps.execute("SELECT kind, receipt FROM steps ORDER BY rowid")),
            effects=[kind for (kind,) in service.execute("SELECT kind FROM effects ORDER BY effect_id")],
        )


def _check_crash(crash, evidence):
    refunds, saved = CRASHES[crash]
    checkpoint = evidence["checkpoint"]
    if (
        evidence["effects"] != ["charge"] + ["refund"] * refunds
        or list(checkpoint) != ["charge", "refund"]
        or bool(checkpoint["refund"]) != saved
    ):
        raise RestartError(f"durable state does not match a crash at {crash}: {evidence}")


def run_case(run, policy):
    """Return the durable state at the refund crash and at the end of one run."""
    if run not in RUNS or policy not in POLICIES:
        raise ValueError("unknown run or policy")
    with TemporaryDirectory(prefix="arb-restart-") as directory:
        folder = Path(directory)
        with _connect(folder / "service.sqlite") as service, _connect(folder / "checkpoint.sqlite") as steps:
            service.execute("CREATE TABLE orders(cancelled INTEGER NOT NULL)")
            service.execute("INSERT INTO orders VALUES (0)")
            service.execute(
                "CREATE TABLE effects(effect_id INTEGER PRIMARY KEY, operation_id TEXT NOT NULL, "
                "kind TEXT NOT NULL)"
            )
            steps.execute("CREATE TABLE steps(kind TEXT PRIMARY KEY, receipt TEXT)")
        _worker(folder, policy, None if run == "clean" else "charge-committed")
        with _connect(folder / "service.sqlite") as service:
            service.execute("UPDATE orders SET cancelled = 1")
        crash = None
        if run != "clean":
            _worker(folder, policy, run)
            crash = _evidence(folder)
            _check_crash(run, crash)
        _worker(folder, policy)
        end = _evidence(folder)
    open_work = [kind for kind in ("charge", "refund") if not end["checkpoint"].get(kind)]
    return dict(
        run=run, policy=policy, crash=crash, open_work=open_work, **end,
        passed=sorted(end["effects"]) == ["charge", "refund"] and not open_work,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--worker", nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.worker:
        folder, policy, crash = args.worker
        _child(Path(folder), policy, crash)
        return 0
    try:
        rows = [run_case(run, policy) for policy in POLICIES for run in RUNS]
    except (RestartError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))
    line = "{:<12} {:<19} {:<17} {:<17} {:<8} {:<8} {:<10} {}".format
    print(line(
        "policy", "second crash", "refunds at crash", "receipt at crash",
        "charges", "refunds", "open work", "result",
    ))
    for row in rows:
        refunds = receipt = "-"
        if row["crash"]:
            refunds = row["crash"]["effects"].count("refund")
            receipt = row["crash"]["checkpoint"]["refund"] or "none"
        print(line(
            row["policy"], row["run"], refunds, receipt, row["effects"].count("charge"),
            row["effects"].count("refund"), len(row["open_work"]), "pass" if row["passed"] else "FAIL",
        ))
    failed = [(row["policy"], row["run"]) for row in rows if not row["passed"]]
    return 0 if failed == [("blind-retry", "refund-committed")] else 1


if __name__ == "__main__":
    raise SystemExit(main())
