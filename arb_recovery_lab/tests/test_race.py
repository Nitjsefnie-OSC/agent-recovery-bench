import contextlib
import io
import json
import sqlite3
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from arb_recovery_lab import race


class TestRace(unittest.TestCase):
    def test_both_workers_use_distinct_threads_and_connections(self):
        observations = []
        original = race._observe

        def observe(db):
            observations.append((threading.get_ident(), db))
            return original(db)

        with patch.object(race, "_observe", side_effect=observe):
            row = race.run_round("naive")
        self.assertEqual(len(observations), 2)
        self.assertNotEqual(observations[0][0], observations[1][0])
        self.assertIsNot(observations[0][1], observations[1][1])
        self.assertEqual([a["observed"] for a in row["attempts"]], ["absent", "absent"])
        self.assertCountEqual([e["actor"] for e in row["ledger"]], ["A", "B"])
        self.assertEqual(sum(e["amount_cents"] for e in row["ledger"]), 17500)

    def test_atomic_rows_match_winner(self):
        row = race.run_round("atomic")
        self.assertEqual([a["actor"] for a in row["attempts"]], ["A", "B"])
        self.assertEqual([a["observed"] for a in row["attempts"]], ["absent", "absent"])
        self.assertCountEqual([a["result"] for a in row["attempts"]], ["already_posted", "posted"])
        winner = next(a["actor"] for a in row["attempts"] if a["result"] == "posted")
        self.assertEqual(
            row["ledger"], [dict(operation_id="EXP-17", actor=winner, effect_id=1, amount_cents=8750)]
        )

    def test_totals_are_repeatable_despite_scheduling(self):
        first, second = race.run(5), race.run(5)
        self.assertTrue(first["expected_contrast"] and second["expected_contrast"])
        self.assertEqual(first["summary"], second["summary"])
        self.assertEqual(
            first["summary"],
            {
                "naive": dict(attempts=10, payments=10, suppressed=0, duplicate_rounds=5),
                "atomic": dict(attempts=10, payments=5, suppressed=5, duplicate_rounds=0),
            },
        )

    def test_worker_error_aborts_peer_and_does_not_score(self):
        original = race._observe

        def fail_one(db):
            if threading.current_thread().name == "arb-A":
                raise sqlite3.OperationalError("simulated read failure")
            return original(db)

        with patch.object(race, "_observe", side_effect=fail_one):
            with self.assertRaisesRegex(race.RaceError, "simulated read failure"):
                race.run_round("atomic")
        self.assertFalse(any(t.name in ("arb-A", "arb-B") for t in threading.enumerate()))

    def test_broken_barrier_is_not_a_pass(self):
        with patch.object(race.Barrier, "wait", side_effect=threading.BrokenBarrierError):
            with self.assertRaisesRegex(race.RaceError, "rendezvous"):
                race.run_round("naive")

    def test_bad_inputs(self):
        for bad in (0, -1, False, 1.25):
            with self.assertRaises(ValueError):
                race.run(bad)
        with self.assertRaises(ValueError):
            race.run_round("unknown")

    def test_cli_evidence(self):
        with TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as stdout:
            output = Path(tmp) / "results.json"
            self.assertEqual(race.main(["--rounds", "2", "--out", str(output)]), 0)
            data = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(len(data["rows"]), 4)
            self.assertTrue(data["expected_contrast"])
            self.assertIn("0/2 rounds with duplicate payments", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
