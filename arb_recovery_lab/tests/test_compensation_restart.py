import contextlib
import io
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from arb_recovery_lab.examples import compensation_restart as restart


@contextlib.contextmanager
def children():
    """Collect every worker process that a run starts."""
    started = []
    popen = subprocess.Popen

    def record(*args, **kwargs):
        started.append(popen(*args, **kwargs))
        return started[-1]

    with patch.object(restart.subprocess, "Popen", side_effect=record):
        yield started


class CompensationRestartTests(unittest.TestCase):
    def test_same_checkpoint_hides_different_effects(self):
        before = restart.run_case("refund-uncommitted", "reconcile")["crash"]
        after = restart.run_case("refund-committed", "reconcile")["crash"]
        self.assertEqual(before["checkpoint"], after["checkpoint"])
        self.assertEqual(before["checkpoint"], {"charge": "receipt-1", "refund": None})
        self.assertEqual(before["effects"], ["charge"])
        self.assertEqual(after["effects"], ["charge", "refund"])

    def test_reconciler_settles_every_run(self):
        for run in restart.RUNS:
            with self.subTest(run=run):
                row = restart.run_case(run, "reconcile")
                self.assertEqual(row["effects"], ["charge", "refund"])
                self.assertEqual(row["checkpoint"], {"charge": "receipt-1", "refund": "receipt-2"})
                self.assertEqual(row["open_work"], [])
                self.assertTrue(row["passed"])

    def test_blind_retry_refunds_twice_only_after_a_lost_receipt(self):
        for run in restart.RUNS:
            with self.subTest(run=run):
                row = restart.run_case(run, "blind-retry")
                refunds = 2 if run == "refund-committed" else 1
                self.assertEqual(row["effects"], ["charge"] + ["refund"] * refunds)
                self.assertEqual(row["open_work"], [])
                self.assertEqual(row["passed"], refunds == 1)

    def test_each_worker_is_a_new_process_and_is_reaped(self):
        for run, killed in (("clean", [False, False]), ("refund-committed", [True, True, False])):
            with self.subTest(run=run), children() as started:
                restart.run_case(run, "reconcile")
                codes = [child.returncode for child in started]
                self.assertNotIn(None, codes)
                self.assertEqual([code != 0 for code in codes], killed)

    def test_missed_crash_is_not_a_pass(self):
        original = restart._worker

        def finish_early(folder, policy, crash=None):
            if crash == "refund-committed":
                original(folder, policy)  # Leaves nothing for the next worker to crash in.
            original(folder, policy, crash)

        with patch.object(restart, "_worker", side_effect=finish_early), children() as started:
            with self.assertRaisesRegex(restart.RestartError, "reported finished, expected refund-committed"):
                restart.run_case("refund-committed", "reconcile")
        self.assertTrue(all(child.returncode is not None for child in started))

    def test_worker_that_hangs_is_killed_and_reaped(self):
        with patch.object(restart, "TIMEOUT", 0), children() as started:
            with self.assertRaisesRegex(restart.RestartError, "reported nothing"):
                with TemporaryDirectory() as folder:
                    restart._worker(Path(folder), "reconcile")
        self.assertTrue(started[0].returncode)

    def test_missing_evidence_is_rejected(self):
        saved = {"charge": "receipt-1", "refund": None}
        restart._check_crash("refund-committed", dict(checkpoint=saved, effects=["charge", "refund"]))
        for checkpoint, effects in (
            (saved, ["charge"]),
            (saved, []),
            ({"charge": "receipt-1"}, ["charge", "refund"]),
            ({"charge": "receipt-1", "refund": "receipt-2"}, ["charge", "refund"]),
        ):
            with self.subTest(checkpoint=checkpoint, effects=effects):
                with self.assertRaisesRegex(restart.RestartError, "refund-committed"):
                    restart._check_crash("refund-committed", dict(checkpoint=checkpoint, effects=effects))

    def test_checkpoint_changed_after_the_crash_is_rejected(self):
        original = restart._evidence
        for run, kind, receipt in (
            ("refund-committed", "charge", None),
            ("refund-committed", "charge", "receipt-999"),
            ("refund-uncommitted", "refund", ""),
            ("refund-saved", "refund", "receipt-999"),
        ):
            def change(folder):
                with restart._connect(folder / "checkpoint.sqlite") as steps:
                    steps.execute("UPDATE steps SET receipt = ? WHERE kind = ?", (receipt, kind))
                return original(folder)

            with self.subTest(run=run, kind=kind, receipt=receipt):
                with patch.object(restart, "_evidence", side_effect=change):
                    with self.assertRaisesRegex(restart.RestartError, f"a crash at {run}"):
                        restart.run_case(run, "reconcile")

    def test_unknown_run_or_policy(self):
        for run, policy in (("unknown", "reconcile"), ("clean", "unknown")):
            with self.assertRaises(ValueError):
                restart.run_case(run, policy)

    def test_cli_prints_the_contrast(self):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(restart.main([]), 0)
        rows = [line.split() for line in stdout.getvalue().splitlines()[1:]]
        self.assertEqual(len(rows), 8)
        self.assertEqual(
            [row[:2] for row in rows if row[-1] == "FAIL"], [["blind-retry", "refund-committed"]]
        )


if __name__ == "__main__":
    unittest.main()
