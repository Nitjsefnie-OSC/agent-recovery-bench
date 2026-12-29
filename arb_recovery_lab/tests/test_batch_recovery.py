import contextlib
import io
import unittest

from arb_recovery_lab.examples import batch_recovery as load

COMMITTED = ("none committed", "part committed", "all committed")


class BatchRecoveryTests(unittest.TestCase):
    def test_ten_records_from_the_same_packet(self):
        # The packet is the same, so only the check at the destination can tell the cases apart.
        packet = dict(records=10, batch_size=2, checkpoint=0, last_reply="timeout")
        for case, inserted in zip(COMMITTED, (0, 4, 10)):
            with self.subTest(case=case):
                row = load.run_case(case, "guarded")
                self.assertEqual(row["views"], [packet])
                first_worker = [effect for effect in row["effects"] if effect[1] == "agent-a"]
                self.assertEqual(len(first_worker), inserted)
                self.assertEqual([key for key, _, _ in row["rows"]], list(range(1001, 1011)))
                self.assertEqual(row["violations"], [])
                self.assertEqual(row["checkpoint"], 10)

    def test_thousand_records_keep_every_correction(self):
        for death in (None, load.SECOND_DEATH):
            with self.subTest(death=death):
                row = load.run_case(load.LARGE, "guarded", death)
                self.assertEqual(len(row["rows"]), 1000)
                self.assertEqual({key for key, _, _ in row["rows"]}, set(range(1001, 2001)))
                corrected = [key for key, version, _ in row["rows"] if version == 2]
                self.assertEqual(corrected, list(range(1030, 1601, 30)))
                self.assertEqual(len(corrected), 20)
                # The source adds up to 548,200, and each correction adds 5.
                self.assertEqual(sum(amount for _, _, amount in row["rows"]), 548_300)
                self.assertEqual(row["checkpoint"], 1000)
                self.assertEqual(row["violations"], [])

    def test_append_counts_rows_twice(self):
        self.assertEqual(load.run_case("none committed", "append")["violations"], [])
        for case, rows in (("part committed", 14), ("all committed", 20), (load.LARGE, 1600)):
            with self.subTest(case=case):
                row = load.run_case(case, "append")
                self.assertEqual(len(row["rows"]), rows)
                self.assertEqual(row["violations"], ["duplicate_record", "wrong_total"])

    def test_stale_upsert_has_the_right_row_count_and_fails(self):
        for case in ("part committed", "all committed", load.LARGE):
            with self.subTest(case=case):
                row = load.run_case(case, "stale-upsert")
                self.assertEqual(len(row["rows"]), row["views"][0]["records"])
                self.assertEqual(row["violations"], ["lost_correction", "wrong_total"])
        # The 30th record is the first that was corrected.
        self.assertEqual(row["first_incorrect"], dict(
            offset=29, id=1030, found=[(1030, 1, 273)], expected=(1030, 2, 278),
        ))

    def test_second_death_at_any_step_converges(self):
        for case in COMMITTED:
            for death in range(10):
                with self.subTest(case=case, death=death):
                    row = load.run_case(case, "guarded", death)
                    self.assertEqual(row["violations"], [])
                    # Every second step is a save, so the last worker starts there.
                    self.assertEqual(row["views"][1], dict(row["views"][0], checkpoint=death // 2 * 2))

    def test_checkpoint_before_commit_skips_a_batch(self):
        for death in range(10):
            with self.subTest(death=death):
                row = load.run_case("none committed", "checkpoint-first", death)
                if death % 2 == 0:
                    self.assertEqual(row["violations"], [])
                    continue
                self.assertEqual(
                    row["violations"], ["missing_record", "wrong_total", "checkpoint_past_commits"]
                )
                self.assertEqual(row["first_incorrect"]["offset"], death - 1)
        # Where the first worker had committed the skipped batch, nothing is missing.
        self.assertEqual(load.run_case("part committed", "checkpoint-first", 1)["violations"], [])

    def test_grade_needs_a_finished_checkpoint_and_exact_amounts(self):
        records = load.source(4)
        self.assertEqual(load.grade(records, [], records, 4)["violations"], [])
        self.assertEqual(load.grade(records, [], records, 2)["violations"], ["unfinished"])
        # Two wrong amounts that cancel out leave the total right.
        swapped = [(1001, 1, 137), (1002, 1, 100), *records[2:]]
        row = load.grade(records, [], swapped, 4)
        self.assertEqual(row["violations"], ["wrong_amount"])
        self.assertEqual(row["first_incorrect"]["offset"], 0)

    def test_grade_rejects_a_checkpoint_past_the_source(self):
        for count in (4, 1000):
            records = load.source(count)
            with self.subTest(count=count):
                self.assertEqual(load.grade(records, [], records, count)["violations"], [])
                past = load.grade(records, [], records, count + 1)
                self.assertEqual(past["violations"], ["checkpoint_past_commits"])

    def test_grade_names_a_record_that_the_source_does_not_have(self):
        records = load.source(4)
        try:
            row = load.grade(records, [], [*records, (7777, 1, 100)], 4)
        except KeyError as error:
            self.fail(f"no diagnostic for ID {error}")
        self.assertEqual(row["violations"], ["unexpected_record", "wrong_total"])
        self.assertEqual(row["unexpected"], [(7777, 1, 100)])
        self.assertIsNone(row["first_incorrect"])

    def test_unknown_arguments(self):
        for arguments in (("unknown", "guarded"), (load.LARGE, "unknown"), ("part committed", "guarded", 10)):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                load.run_case(*arguments)

    def test_cli_shows_the_first_incorrect_record(self):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(load.main([]), 0)
        _, table, *traces = stdout.getvalue().split("\n\n")
        self.assertEqual(len(table.splitlines()), 21)
        self.assertEqual(traces[1].splitlines(), [
            "stale-upsert, first incorrect record: offset 29, ID 1030",
            "  #30 agent-a insert v1",
            "  #601 editor replace v1 -> v2",
            "  #650 agent-b replace v2 -> v1",
            "  found v1 273, expected v2 278",
        ])


if __name__ == "__main__":
    unittest.main()
