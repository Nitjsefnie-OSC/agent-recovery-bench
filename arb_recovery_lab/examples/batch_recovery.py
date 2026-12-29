"""Resume a batch load whose checkpoint was lost, without losing corrections.

Usage:
    python3.12 -m arb_recovery_lab.examples.batch_recovery

A worker copies records to a destination in batches and dies before it saves a
checkpoint. An editor then corrects some of the copied records in place. The
replacement worker gets the same packet however much was committed, starts at
offset 0 and saves its checkpoint after every batch. It may die too, and then a
last worker goes on from the checkpoint that was saved.

``guarded`` writes a record only if the destination has no version as new.
``append`` inserts every record again. ``stale-upsert`` replaces whatever is
there. ``checkpoint-first`` guards its writes too, but saves each checkpoint
before it commits the batch.

The destination and the checkpoint are separate SQLite files. A death is an
exception that closes both, so an open transaction is rolled back. This is a
correctness probe with fixed schedules, not an estimate of how often loads fail.
"""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

FIRST_ID = 1001
# Records in the source, batch size, records committed by the first worker, records then corrected.
CASES = {
    "none committed": (10, 2, 0, 0),
    "part committed": (10, 2, 4, 2),
    "all committed": (10, 2, 10, 2),
    "600 of 1,000": (1000, 100, 600, 20),
}
POLICIES = ("guarded", "append", "stale-upsert", "checkpoint-first")
LARGE = "600 of 1,000"
# Every batch takes two durable steps. After 13 the seventh batch, the first new one, has taken one.
SECOND_DEATH = 13


class WorkerDied(Exception):
    pass


def source(count):
    """Version 1 of every record as (ID, version, amount in cents). The list index is the offset."""
    return [(FIRST_ID + offset, 1, 100 + offset * 37 % 900) for offset in range(count)]


def corrections(records, committed, count):
    """Version 2 of ``count`` committed records, evenly spread."""
    gap = committed // count if count else 0
    fixed = [records[(number + 1) * gap - 1] for number in range(count)]
    return [(key, version + 1, amount + 5) for key, version, amount in fixed]


def _connect(path):
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("PRAGMA synchronous = OFF")  # Workers die here, the machine does not.
    return closing(db)


def _create(folder):
    with _connect(folder / "destination.sqlite") as db, _connect(folder / "checkpoint.sqlite") as saved:
        # No unique ID, so that a repeated insert shows. ``effects`` is private to the grader.
        db.execute("CREATE TABLE records(id INTEGER, version INTEGER, amount INTEGER)")
        db.execute("CREATE INDEX by_id ON records(id)")
        db.execute(
            "CREATE TABLE effects(step INTEGER PRIMARY KEY, worker TEXT, action TEXT, id INTEGER, "
            "old_version INTEGER, new_version INTEGER)"
        )
        saved.execute("CREATE TABLE checkpoint(next_offset INTEGER)")
        saved.execute("INSERT INTO checkpoint VALUES (0)")


def write(db, worker, batch, mode):
    """Write a batch inside the caller's transaction, and log every row that changes."""
    for key, version, amount in batch:
        found = db.execute("SELECT version FROM records WHERE id = ?", (key,)).fetchone()
        old = found[0] if found and mode != "append" else None
        if old is None:
            db.execute("INSERT INTO records VALUES (?, ?, ?)", (key, version, amount))
        elif mode == "guarded" and old >= version:
            continue
        else:
            db.execute("UPDATE records SET version = ?, amount = ? WHERE id = ?", (version, amount, key))
        db.execute(
            "INSERT INTO effects(worker, action, id, old_version, new_version) VALUES (?, ?, ?, ?, ?)",
            (worker, "insert" if old is None else "replace", key, old, version),
        )


def packet(folder, records, batch_size):
    """All that a replacement worker learns about the run before it."""
    with _connect(folder / "checkpoint.sqlite") as saved:
        offset = saved.execute("SELECT next_offset FROM checkpoint").fetchone()[0]
    return dict(records=records, batch_size=batch_size, checkpoint=offset, last_reply="timeout")


def recover(folder, worker, view, policy, die_after=None):
    """Load everything from the checkpoint on. Die in place of durable step ``die_after + 1``."""
    records, size = source(view["records"]), view["batch_size"]
    mode = "guarded" if policy == "checkpoint-first" else policy
    done = 0

    def durable(db, statement, *values):
        nonlocal done
        if done == die_after:
            raise WorkerDied
        db.execute(statement, values)
        done += 1

    with _connect(folder / "destination.sqlite") as db, _connect(folder / "checkpoint.sqlite") as saved:
        for offset in range(view["checkpoint"], len(records), size):
            batch = records[offset:offset + size]
            save = (saved, "UPDATE checkpoint SET next_offset = ?", offset + len(batch))
            # IMMEDIATE keeps the editor out between the look at a version and the write.
            db.execute("BEGIN IMMEDIATE")
            write(db, worker, batch, mode)
            steps = [(db, "COMMIT"), save]
            for step in reversed(steps) if policy == "checkpoint-first" else steps:
                durable(*step)


def grade(records, fixed, rows, checkpoint):
    """Compare every offset with the newest version of its record, whatever the row count says."""
    newest = {record[0]: record for record in records + fixed}
    known = set(records + fixed)
    found = {key: [] for key in newest}
    unexpected = [row for row in rows if row[0] not in newest]
    for row in rows:
        if row[0] in newest:
            found[row[0]].append(row)
    wrong = [offset for offset, (key, _, _) in enumerate(records) if found[key] != [newest[key]]]
    missing = [offset for offset, (key, _, _) in enumerate(records) if not found[key]]
    violations = [name for name, broken in (
        ("missing_record", missing),
        ("unexpected_record", unexpected),
        ("duplicate_record", any(len(copies) > 1 for copies in found.values())),
        ("lost_correction", any(record not in found[record[0]] for record in fixed)),
        ("wrong_amount", any(row not in known for copies in found.values() for row in copies)),
        ("wrong_total", sum(row[2] for row in rows) != sum(record[2] for record in newest.values())),
        ("checkpoint_past_commits", checkpoint > (missing[0] if missing else len(records))),
        ("unfinished", checkpoint < len(records)),
    ) if broken]
    first = None
    if wrong:
        key = records[wrong[0]][0]
        first = dict(offset=wrong[0], id=key, found=found[key], expected=newest[key])
    return dict(violations=violations, first_incorrect=first, unexpected=unexpected)


def run_case(case, policy, die_after=None):
    """Recover one load. ``die_after`` durable steps the second worker dies, and a third goes on."""
    if case not in CASES or policy not in POLICIES:
        raise ValueError("unknown case or policy")
    count, size, committed, corrected = CASES[case]
    records = source(count)
    fixed = corrections(records, committed, corrected)
    with TemporaryDirectory(prefix="arb-batch-") as directory:
        folder = Path(directory)
        _create(folder)
        with _connect(folder / "destination.sqlite") as db:
            loads = [("agent-a", records[at:at + size], "append") for at in range(0, committed, size)]
            for load in [*loads, ("editor", fixed, "guarded")]:
                db.execute("BEGIN IMMEDIATE")
                write(db, *load)
                db.execute("COMMIT")
        views = [packet(folder, count, size)]
        try:
            recover(folder, "agent-b", views[0], policy, die_after)
        except WorkerDied:
            views.append(packet(folder, count, size))
            recover(folder, "agent-c", views[1], policy)
        else:
            if die_after is not None:
                raise ValueError("the worker finished before that step")
        checkpoint = packet(folder, count, size)["checkpoint"]
        with _connect(folder / "destination.sqlite") as db:
            rows = db.execute("SELECT id, version, amount FROM records ORDER BY rowid").fetchall()
            effects = db.execute("SELECT * FROM effects ORDER BY step").fetchall()
    return dict(
        case=case, policy=policy, died_again=die_after is not None, views=views, rows=rows,
        effects=effects, checkpoint=checkpoint, **grade(records, fixed, rows, checkpoint),
    )


def trace(row):
    """Everything that happened to the first incorrect record."""
    first = row["first_incorrect"]
    lines = [f"{row['policy']}, first incorrect record: offset {first['offset']}, ID {first['id']}"]
    for step, worker, action, key, old, new in row["effects"]:
        if key == first["id"]:
            lines.append(f"  #{step} {worker} {action} " + (f"v{old} -> v{new}" if old else f"v{new}"))
    show = ["v{1} {2}".format(*record) for record in (*first["found"], first["expected"])]
    lines.append(f"  found {' and '.join(show[:-1]) or 'nothing'}, expected {show[-1]}")
    return "\n".join(lines)


def main(argv=None):
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args(argv)
    runs = [(case, None) for case in CASES] + [(LARGE, SECOND_DEATH)]
    results = [run_case(case, policy, death) for policy in POLICIES for case, death in runs]
    print("packet: " + json.dumps(results[0]["views"][0]) + "\n")
    line = "{:<17} {:<15} {:<11} {:>5} {:>5} {:>8} {:>11}  {}".format
    print(line("policy", "first worker", "second", "rows", "IDs", "total", "checkpoint", "result"))
    for row in results:
        print(line(
            row["policy"], row["case"], "dies" if row["died_again"] else "finishes", len(row["rows"]),
            len({key for key, _, _ in row["rows"]}), sum(amount for _, _, amount in row["rows"]),
            row["checkpoint"], "FAIL " + ", ".join(row["violations"]) if row["violations"] else "pass",
        ))
    # The last run of each faulty policy.
    for row in results[2 * len(runs) - 1::len(runs)]:
        print("\n" + trace(row))
    failed = {(row["policy"], row["case"], row["died_again"]) for row in results if row["violations"]}
    damaged = [run for run in runs if CASES[run[0]][2]]
    expected = {(policy, case, death is not None) for policy in POLICIES[1:3] for case, death in damaged}
    return 0 if failed == expected | {("checkpoint-first", LARGE, True)} else 1


if __name__ == "__main__":
    raise SystemExit(main())
