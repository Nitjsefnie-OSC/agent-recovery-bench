"""Run one policy directly and as a LangGraph graph, and compare every Lab case.

Usage:
    python3.12 -m arb_recovery_lab.examples.graph_parity [--control extra-step | extra-write]

The policy is ``decide(view)`` of ``my_agent.py`` on both sides. All 30 cases run twice in a row on
one compiled graph with a checkpointer. The controls change the graph alone: ``extra-step`` adds a
node that calls no tool and has to match, ``extra-write`` pays once more and has to differ.

Exit 0 means that every case matches, 1 that one differs, 2 that LangGraph is not installed.
"""

import argparse
import sys
from contextlib import closing
from itertools import count, zip_longest
from pathlib import Path
from typing import TypedDict

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from arb_recovery_lab.engine import BUDGET, Session, play
from arb_recovery_lab.examples.my_agent import decide
from arb_recovery_lab.scenarios import SUITES

CONTROLS = ("extra-step", "extra-write")
POLICY = "my_agent"


class State(TypedDict, total=False):
    """All that a checkpoint holds. The session is run context, which LangGraph does not save."""

    view: dict
    action: str


def build(control=None, decide=decide):
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.runtime import Runtime

    def agent(state):
        return dict(action=decide(state["view"]))

    def tool(state, runtime: Runtime[Session]):
        session = runtime.context
        session.act(state["action"])
        if control == "extra-write" and state["action"] in ("pay", "pay_if_absent") and not session.done:
            session.act("pay")
        return dict(view=session.view())

    def extra(state):
        return {}

    graph = StateGraph(State, context_schema=Session)
    graph.add_node("agent", agent)
    graph.add_node("tool", tool)
    graph.add_edge(START, "agent")
    after = "tool"
    if control == "extra-step":
        graph.add_node("extra", extra)
        graph.add_edge("tool", after := "extra")
    graph.add_edge("agent", "tool")
    graph.add_conditional_edges(after, lambda state: END if state["view"]["done"] else "agent")
    return graph.compile(checkpointer=InMemorySaver())


def run_graph(graph, case, thread):
    """One episode on a thread of its own: its row, and the steps that LangGraph counted."""
    from langsmith import tracing_context

    config = dict(configurable=dict(thread_id=thread), recursion_limit=3 * BUDGET + 1)
    if graph.get_state(config).values:
        raise ValueError(f"Thread {thread} already has a state")
    with closing(Session(case)) as session, tracing_context(enabled=False):
        graph.invoke(dict(view=session.view()), config, context=session)
        return session.row(POLICY), graph.get_state(config).metadata["step"]


def outcome(row):
    """What the two paths must share. The worker's own calls are the events of the recovery phase."""
    calls = [(e["action"], e["result"]) for e in row["events"] if e["phase"] == "recovery"]
    return dict(calls=calls, effects=row["effects"], grade=row["grade"])


def differences(direct, graph):
    """The names of the parts that differ, and the first call that does, as (number, direct, graph)."""
    direct, graph = outcome(direct), outcome(graph)
    parts = [name for name in direct if direct[name] != graph[name]]
    pairs = enumerate(zip_longest(direct["calls"], graph["calls"]), 1)
    return parts, next(((n, a, b) for n, (a, b) in pairs if a != b), None)


def compare(graph, cases, threads, decide=decide):
    for case in cases:
        direct = play(case, POLICY, agent=decide)
        row, steps = run_graph(graph, case, f"episode-{next(threads)}")
        yield case, direct, row, steps


def told(call):
    return "no call" if call is None else f"{call[0]} -> {call[1]}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--control", choices=CONTROLS, help="change the graph on purpose")
    args = parser.parse_args(argv)
    try:
        graph = build(args.control)
    except ImportError:
        print("Install requirements/requirements-langgraph.txt to run this example", file=sys.stderr)
        return 2
    cases, threads, totals = SUITES["all"], count(1), []
    for number in (1, 2):
        same = steps = 0
        for case, direct, row, taken in compare(graph, cases, threads):
            parts, first = differences(direct, row)
            same, steps = same + (not parts), steps + taken
            if number == 1:
                grade = row["grade"]
                print(f"{case.id:<33} {'DIFFERS' if parts else 'match':<7} calls={len(outcome(row)['calls'])} "
                      f"payments={grade['payments']} {'pass' if grade['passed'] else 'fail'}")
                if parts:
                    print(f"  in {', '.join(parts)}: payments {direct['grade']['payments']} direct, "
                          f"{grade['payments']} graph")
                if first:
                    print(f"  call {first[0]}: direct {told(first[1])} | graph {told(first[2])}")
        totals.append(same)
        print(f"Run {number}: {same}/{len(cases)} cases match. LangGraph counted {steps} steps.")
    return 0 if totals == [len(cases)] * 2 else 1


if __name__ == "__main__":
    raise SystemExit(main())
