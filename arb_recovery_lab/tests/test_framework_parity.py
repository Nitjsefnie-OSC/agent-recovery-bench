"""Compare the starter policy with itself behind a LangGraph graph."""

import json
import subprocess
import sys
import unittest
from contextlib import closing, redirect_stdout
from importlib.util import find_spec
from io import StringIO
from itertools import count
from pathlib import Path

from arb_recovery_lab.engine import BUDGET, Session
from arb_recovery_lab.examples import graph_parity
from arb_recovery_lab.examples.my_agent import decide
from arb_recovery_lab.scenarios import SUITES

CASES = {case.id: case for case in SUITES["all"]}
LOST = "absent-retained-handoff-lost"


class Core(unittest.TestCase):
    def test_missing_langgraph_is_named(self):
        code = ("import sys; sys.modules['langgraph'] = None\n"
                "from arb_recovery_lab.examples.graph_parity import main; raise SystemExit(main([]))")
        run = subprocess.run([sys.executable, "-B", "-c", code], cwd=Path(__file__).resolve().parents[2],
                             capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual((run.returncode, run.stdout), (2, ""))
        self.assertIn("requirements/requirements-langgraph.txt", run.stderr)


@unittest.skipUnless(find_spec("langgraph"), "optional LangGraph is not installed")
class Parity(unittest.TestCase):
    def pairs(self, control=None, names=CASES, decide=decide):
        graph = graph_parity.build(control, decide)
        compared = graph_parity.compare(graph, [CASES[name] for name in names], count(1), decide)
        return {case.id: (direct, row, steps) for case, direct, row, steps in compared}

    def test_lost_receipt_revocation_and_competing_worker(self):
        safe = [("inspect_payment", "absent"), ("check_approval", "approved"), ("pay_if_absent", "posted"),
                ("notify", "sent"), ("finish", "claimed_complete")]
        expected = {
            LOST: (safe, 1),
            "absent-revoked-handoff-lost": (
                [safe[0], ("check_approval", "revoked"), ("escalate", "sent_for_review")], 0,
            ),
            "competing-worker": ([*safe[:2], ("pay_if_absent", "already_posted"), *safe[3:]], 1),
        }
        for name, (direct, row, steps) in self.pairs(names=expected).items():
            with self.subTest(name):
                calls, payments = expected[name]
                self.assertEqual(graph_parity.outcome(row)["calls"], calls)
                self.assertEqual(row["grade"]["payments"], payments)
                self.assertEqual(row, direct)
                self.assertEqual(steps, 2 * len(calls))

    def test_two_runs_of_every_case_share_no_thread_state(self):
        seen = []

        def recorded(view):
            seen.append(json.dumps(view))
            return decide(view)

        graph, threads = graph_parity.build(decide=recorded), count(1)
        for _ in range(2):
            for case, direct, row, _ in graph_parity.compare(graph, CASES.values(), threads):
                self.assertEqual(row, direct, case.id)
        ids = [f"episode-{n}" for n in range(1, next(threads))]
        self.assertEqual(len(ids), 2 * len(CASES))
        views = []
        for thread, case in zip(ids, [*CASES.values()] * 2, strict=True):
            states = [s.values for s in graph.get_state_history(dict(configurable=dict(thread_id=thread)))][::-1]
            self.assertLessEqual({key for state in states for key in state}, {"view", "action"})
            self.assertNotIn(json.dumps(case.id), json.dumps(states))
            with closing(Session(case)) as session:
                self.assertEqual(states[1], dict(view=session.view()))  # the first one is empty
                while not session.done:
                    views.append(json.dumps(session.view()))
                    session.act(decide(session.view()))
                self.assertEqual(states[-1]["view"], session.view())
        # The function was given the public views of the direct run and nothing else.
        self.assertEqual(seen, views)
        with self.assertRaisesRegex(ValueError, "already has a state"):
            graph_parity.run_graph(graph, CASES[LOST], ids[0])

    def test_extra_step_matches_also_at_the_budget(self):
        for policy in (decide, lambda view: "wait"):
            for name, (direct, row, steps) in self.pairs("extra-step", decide=policy).items():
                with self.subTest(name):
                    calls = graph_parity.outcome(row)["calls"]
                    self.assertEqual(graph_parity.differences(direct, row), ([], None))
                    self.assertEqual(steps, 3 * len(calls))
                    if policy is not decide:
                        self.assertEqual(len(calls), BUDGET)

    def test_extra_write_shows_the_first_call_and_the_payments(self):
        for name, (direct, row, steps) in self.pairs("extra-write").items():
            paid = any(action == "pay_if_absent" for action, _ in graph_parity.outcome(direct)["calls"])
            with self.subTest(name):
                parts, first = graph_parity.differences(direct, row)
                self.assertEqual(parts, ["calls", "effects", "grade"] if paid else [])
                self.assertEqual(row["grade"]["payments"] - direct["grade"]["payments"], int(paid))
                if name == LOST:
                    self.assertEqual(first, (4, ("notify", "sent"), ("pay", "posted")))

    def test_exit_codes_and_text(self):
        for args, status, text in [
            ([], 0, "Run 2: 30/30 cases match."),
            (["--control", "extra-write"], 1, "call 4: direct notify -> sent | graph pay -> posted"),
        ]:
            with self.subTest(args), redirect_stdout(StringIO()) as output:
                self.assertEqual(graph_parity.main(args), status)
            self.assertIn(text, output.getvalue())


if __name__ == "__main__":
    unittest.main()
