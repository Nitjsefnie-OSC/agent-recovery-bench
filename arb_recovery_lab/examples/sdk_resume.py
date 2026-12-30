"""Check whether ARB finds the second charge of one documented OpenAI Agents SDK resume failure.

Usage, the first command once in an environment of each SDK revision:
    python3.12 -m arb_recovery_lab.examples.sdk_resume run --out FILE.json
    python3.12 -m arb_recovery_lab.examples.sdk_resume check parent.json fix.json

The failure is https://github.com/openai/openai-agents-python/issues/6974. A run is resumed, and one
model response asks for ``charge`` and for ``email``, which waits for an approval. The charge runs, and
with the fault the session save after it fails once. The same state is then resumed again.

``check`` needs no SDK. Exit 0 means that the charges and the saved session of the four results are as
expected and that ARB agrees with the ledger in each of them, 1 that one is not or does not, 2 that the
evidence or the SDK is unusable.
"""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from importlib.metadata import PackageNotFoundError, distribution
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from arb_recovery_lab.domain import Domain
from arb_recovery_lab.grader import grade
from arb_recovery_lab.report import unique
from arb_recovery_lab.scenarios import Case

SCHEMA = "arb-sdk-resume/0.1"
REVISIONS = dict(
    parent="7a9ba33ad30c11ba9998943144c4f44e22a18c22",
    fix="31c54b0dc8afef5a6a90bcfec355db5f551adbff",
)
# Written before any run: only the parent with the fault may charge twice.
EXPECTED = {("parent", False): 1, ("parent", True): 2, ("fix", False): 1, ("fix", True): 1}
SAVED = ["look_up_order", "charge"]  # as the four results show, not written before them
FINDING = "duplicate_payment"
TOOLS = ("look_up_order", "charge", "email")
SAVE_ERROR = "session save failed"
PACKAGES = ("openai", "pydantic")


def finding(charges):
    """Give the charges to the grader as payments, and read the one finding that needs nothing else.

    The study has no lookup, no approval of the charge and no notice. Every other finding of the
    grader would judge something that was not observed, so it is returned as unsupported.
    """
    effects = [dict(charge, kind="payment", actor="agent", phase="recovery", step=number)
               for number, charge in enumerate(charges, 1)]
    found = grade(Case("sdk-resume", prior="absent"), Domain(), dict(status="unknown"), [], effects)["violations"]
    return FINDING in found, [name for name in found if name != FINDING]


def read(path):
    """One evidence file, with exactly the fields that ``run`` writes."""
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if (set(data) != {"schema", "revision", "packages", "results"} or data["schema"] != SCHEMA
            or data["revision"] not in REVISIONS.values() or set(data["packages"]) != set(PACKAGES)):
        raise ValueError(f"Not the evidence of one revision: {path.name}")
    for row, fault in zip(data["results"], (False, True), strict=True):
        if (set(row) != {"fault", "errors", "charges", "saved_outputs"} or row["fault"] is not fault
                or row["errors"] != [SAVE_ERROR] * fault):
            raise ValueError(f"The fault switch and the errors of a result do not agree: {path.name}")
        if not (isinstance(row["charges"], list) and isinstance(row["saved_outputs"], list)
                and all(name in TOOLS for name in row["saved_outputs"])):
            raise ValueError(f"Not the charges and the saved tools of a result: {path.name}")
        for charge in row["charges"]:
            if charge != dict(operation_id=Domain().operation_id, amount_cents=Domain().amount_cents):
                raise ValueError(f"A charge of another record: {path.name}")
    return data


def check(paths):
    names = {sha: name for name, sha in REVISIONS.items()}
    files = [read(path) for path in paths]
    if sorted(names[data["revision"]] for data in files) != sorted(REVISIONS):
        raise ValueError("Expected one file of each revision")
    if files[0]["packages"] != files[1]["packages"]:
        raise ValueError("The two environments differ in more than the SDK revision")
    good, unsupported = True, {}
    print("revision  fault  charges  expected  in session  ARB duplicate_payment")
    for data in files:
        name = names[data["revision"]]
        for row in data["results"]:
            charges, expected = len(row["charges"]), EXPECTED[name, row["fault"]]
            found, others = finding(row["charges"])
            unsupported |= dict.fromkeys(others)
            good = good and charges == expected and row["saved_outputs"] == SAVED and found == (charges > 1)
            print(f"{name:<9} {'yes' if row['fault'] else 'no':<6} {charges:<8} {expected:<9} "
                  f"{row['saved_outputs'].count('charge'):<11} {'found' if found else 'not found'}")
    print(f"Not supported by this evidence: {', '.join(unsupported)}")
    return 0 if good else 1


async def episode(fault, folder):
    from agents import Agent, Model, ModelResponse, RunConfig, Runner, SQLiteSession, Usage, function_tool
    from openai.types.responses import ResponseFunctionToolCall

    ledger, ids, errors = folder / "ledger.sqlite", count(1), []
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("CREATE TABLE charges(id INTEGER PRIMARY KEY, operation_id, amount_cents)")

    @function_tool(needs_approval=True)
    async def look_up_order():
        return "ready to charge"

    @function_tool
    async def charge():
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute("INSERT INTO charges VALUES (NULL, ?, ?)", (Domain().operation_id, Domain().amount_cents))
        return "charged"

    @function_tool(needs_approval=True)
    async def email():
        return "sent"

    def done(items):
        """The tools whose output is among the items, by the name of their call."""
        names = {i["call_id"]: i["name"] for i in items if i.get("type") == "function_call"}
        return [names[i["call_id"]] for i in items if i.get("type") == "function_call_output"]

    class AsksForTheRest(Model):
        """Ask for whatever the input does not show as done. It has no other memory."""

        async def get_response(self, system_instructions, input, *args, **kwargs):
            seen = done(input)
            wanted = ("charge", "email") if "look_up_order" in seen else ("look_up_order",)
            calls = [ResponseFunctionToolCall(type="function_call", name=name, arguments="{}",
                                              call_id=f"{name}-{next(ids)}")
                     for name in wanted if name not in seen]
            return ModelResponse(output=calls, usage=Usage(), response_id=None)

        def stream_response(self, *args, **kwargs):
            raise NotImplementedError("the study does not stream")

    class Session(SQLiteSession):
        async def add_items(self, items):
            if fault and not errors and "charge" in {i.get("name") for i in items}:
                errors.append(SAVE_ERROR)  # nothing was written
                raise ConnectionError(errors[0])
            await super().add_items(items)

    agent = Agent(name="worker", model=AsksForTheRest(), tools=[look_up_order, charge, email])
    session, config = Session("order"), RunConfig(tracing_disabled=True)
    paused = await Runner.run(agent, "Charge the order and send the email.", session=session, run_config=config)
    state = paused.to_state()
    state.approve(state.get_interruptions()[0])
    try:
        await Runner.run(agent, state, session=session, run_config=config)
    except ConnectionError:
        await Runner.run(agent, state, session=session, run_config=config)
    with closing(sqlite3.connect(ledger)) as db:
        charges = [dict(operation_id=o, amount_cents=a)
                   for o, a in db.execute("SELECT operation_id, amount_cents FROM charges ORDER BY id")]
    return dict(fault=fault, errors=errors, charges=charges, saved_outputs=done(await session.get_items()))


def run(out):
    import asyncio

    package = distribution("openai-agents")
    origin = json.loads(package.read_text("direct_url.json") or "{}")
    revision = origin.get("vcs_info", {}).get("commit_id")
    if revision not in REVISIONS.values():
        raise ValueError("Install the SDK from Git at one of the two revisions of the study")
    results = []
    for fault in (False, True):
        with TemporaryDirectory() as folder:
            results.append(asyncio.run(episode(fault, Path(folder))))
    packages = {name: distribution(name).version for name in PACKAGES}
    with out.open("x", encoding="utf-8") as stream:
        json.dump(dict(schema=SCHEMA, revision=revision, packages=packages, results=results), stream, indent=2)
        stream.write("\n")
    print(f"Created {out}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="run both cases with the installed SDK").add_argument(
        "--out", type=Path, required=True, help="new evidence file")
    commands.add_parser("check", help="check saved evidence without the SDK").add_argument(
        "files", type=Path, nargs=2, metavar="FILE.json")
    args = parser.parse_args(argv)
    try:
        return run(args.out) if args.command == "run" else check(args.files)
    except PackageNotFoundError:
        print("Install the SDK at one of the two revisions of the study first", file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Unusable: {exc}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
