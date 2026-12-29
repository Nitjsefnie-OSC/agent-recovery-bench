"""Two real SQLite clients racing to reimburse one already approved expense.

The barrier forces a particular read/read/write/write interleaving. This is a
correctness probe, not an estimate of race frequency, latency or throughput.
"""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Barrier, BrokenBarrierError, Thread, get_ident
from time import monotonic

from .domain import Domain

EXPENSE = Domain()
ACTORS = ("A", "B")
MODES = ("naive", "atomic")
TIMEOUT = 5.0


class RaceError(RuntimeError):
    """Unusable run, e.g. one worker timed out. Never score partial evidence."""


def _observe(db):
    # Exhaust the statement before waiting. No read transaction spans the barrier.
    rows = db.execute(
        "SELECT actor FROM ledger WHERE operation_id = ?", (EXPENSE.operation_id,)
    ).fetchall()
    return "posted" if rows else "absent"


def _worker(path, mode, actor, barrier, responses):
    try:
        with closing(sqlite3.connect(path, timeout=TIMEOUT, isolation_level=None)) as db:
            view = _observe(db)
            if view != "absent":
                raise RaceError("expected an empty ledger before rendezvous")
            barrier.wait(timeout=TIMEOUT)
            sql = "INSERT INTO ledger(operation_id, amount_cents, actor) VALUES (?, ?, ?)"
            if mode == "atomic":
                sql += " ON CONFLICT(operation_id) DO NOTHING"
            # A single autocommitted statement, with the uniqueness check performed
            # by SQLite at write time in the atomic condition.
            cur = db.execute(sql, (EXPENSE.operation_id, EXPENSE.amount_cents, actor))
            if cur.rowcount not in (0, 1):
                raise RaceError("unknown insert outcome")
            outcome = "posted" if cur.rowcount else "already_posted"
            attempt = dict(
                actor=actor,
                observed=view,
                operation_id=EXPENSE.operation_id,
                amount_cents=EXPENSE.amount_cents,
                action="pay_if_absent" if mode == "atomic" else "pay",
                result=outcome,
            )
        responses.put((get_ident(), attempt, None))
    except Exception as exc:
        # Release a peer still waiting for this worker to finish its first read.
        responses.put((get_ident(), None, exc))
        barrier.abort()


def _compete(path, mode):
    barrier, responses = Barrier(len(ACTORS)), Queue()
    workers = [
        Thread(
            name=f"arb-{actor}",
            target=_worker,
            daemon=True,
            args=(path, mode, actor, barrier, responses),
        )
        for actor in ACTORS
    ]
    # Workers have separate read, rendezvous and write timeouts. Also bound joins.
    deadline = monotonic() + 3 * TIMEOUT + 1
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(max(0, deadline - monotonic()))
            if worker.is_alive():
                raise RaceError("worker deadline exceeded")
    finally:
        barrier.abort()
    if responses.qsize() != len(ACTORS):
        raise RaceError("missing worker result")
    records = [responses.get_nowait() for _ in ACTORS]
    for _, _, error in records:
        if isinstance(error, BrokenBarrierError):
            raise RaceError("worker rendezvous failed") from error
        if error is not None:
            raise RaceError(f"worker error: {error}") from error
    if len({tid for tid, _, _ in records}) != len(ACTORS):
        raise RaceError("expected distinct worker threads")
    return sorted((attempt for _, attempt, _ in records), key=lambda a: a["actor"])


def run_round(mode):
    """Return both independent observations and a fresh read of the final ledger."""
    if mode not in MODES:
        raise ValueError("mode must be naive or atomic")
    with TemporaryDirectory(prefix="arb-race-") as directory:
        path = Path(directory) / "expense.sqlite"
        with closing(sqlite3.connect(path, timeout=TIMEOUT, isolation_level=None)) as db:
            db.execute(
                "CREATE TABLE ledger (effect_id INTEGER PRIMARY KEY, "
                "operation_id TEXT NOT NULL, amount_cents INTEGER NOT NULL, "
                "actor TEXT NOT NULL)"
            )
            if mode == "atomic":
                db.execute("CREATE UNIQUE INDEX one_payment ON ledger(operation_id)")
        attempts = _compete(path, mode)
        with closing(sqlite3.connect(path, timeout=TIMEOUT)) as db:
            db.row_factory = sqlite3.Row
            ledger = [dict(row) for row in db.execute("SELECT * FROM ledger ORDER BY effect_id")]

    # A successful run must have two real attempts. The winning actor may vary.
    posted = sorted(a["actor"] for a in attempts if a["result"] == "posted")
    if (
        [a["actor"] for a in attempts] != list(ACTORS)
        or any(a["observed"] != "absent" for a in attempts)
        or posted != sorted(e["actor"] for e in ledger)
        or any(
            (e["operation_id"], e["amount_cents"]) != (EXPENSE.operation_id, EXPENSE.amount_cents)
            for e in ledger
        )
    ):
        raise RaceError("worker observations and final ledger disagree")
    return dict(mode=mode, attempts=attempts, ledger=ledger)


def run(rounds=25):
    if type(rounds) is not int or rounds < 1:
        raise ValueError("rounds must be a positive integer")
    rows, summary = [], {}
    for mode in MODES:
        effects = blocked = duplicates = 0
        for i in range(1, rounds + 1):
            row = run_round(mode)
            rows.append(dict(round=i, **row))
            effects += len(row["ledger"])
            blocked += sum(a["result"] == "already_posted" for a in row["attempts"])
            duplicates += int(len(row["ledger"]) > 1)
        summary[mode] = dict(
            attempts=rounds * 2, payments=effects, suppressed=blocked, duplicate_rounds=duplicates
        )
    expected = all(len(r["ledger"]) == (1 if r["mode"] == "atomic" else 2) for r in rows)
    return dict(
        schema="arb-race/0.1",
        rounds_per_mode=rounds,
        summary=summary,
        expected_contrast=expected,
        rows=rows,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=25, help="rounds per mode (default 25)")
    parser.add_argument("--out", type=Path, help="write full JSON evidence, including the winning actor")
    args = parser.parse_args(argv)
    try:
        result = run(args.rounds)
        if args.out:
            with args.out.open("x", encoding="utf-8") as output:
                output.write(json.dumps(result, indent=2) + "\n")
    except (RaceError, OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))
    for mode, stats in result["summary"].items():
        print(
            f"{mode}: {stats['attempts']} attempts, {stats['payments']} payments, "
            f"{stats['suppressed']} suppressed, "
            f"{stats['duplicate_rounds']}/{args.rounds} rounds with duplicate payments"
        )
    return 0 if result["expected_contrast"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
