"""Play the same pair through the A2A 0.3 client that AgentBeats' tutorial pins. Offline, synthetic data.

Run it with a Python that has ``requirements-agentbeats-v03.txt``. The participant needs the 1.x SDK, so it
runs on another Python, and the two share nothing but the address.
"""

import argparse
import asyncio
import subprocess
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import httpx
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.types import DataPart, Message, Part, Role

from arb_recovery_lab.engine import ACTIONS, Session, play
from arb_recovery_lab.examples.agent_pair import PAIR, SCRIPTS
from arb_recovery_lab.report import dump

ROOT = Path(__file__).resolve().parents[2]


def accepted(reply, context_id, turn):
    """The action of the one valid answer, by the rules of ``evaluator.Episode.apply``, which needs the 1.x SDK."""
    parts = reply.parts if isinstance(reply, Message) else []
    answer = parts[0].root.data if len(parts) == 1 and isinstance(parts[0].root, DataPart) else {}
    if set(answer) != {"turn", "action"} or not all(type(value) is str for value in answer.values()):
        raise ValueError("The answer is malformed")
    if reply.context_id != context_id or answer["turn"] != turn:
        raise ValueError("The answer belongs to another turn or episode")
    if answer["action"] not in ACTIONS:
        raise ValueError("The answer names no allowed action")
    return answer["action"]


async def remote(session, url):
    async with httpx.AsyncClient(timeout=10, trust_env=False) as http:
        card = await A2ACardResolver(httpx_client=http, base_url=url).get_agent_card()
        client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
        context_id = uuid4().hex
        while not session.done:
            turn = uuid4().hex
            data = DataPart(data=dict(turn=turn, view=session.view()))
            reply, = [event async for event in client.send_message(Message(
                role=Role.user, message_id=uuid4().hex, context_id=context_id, parts=[Part(root=data)]))]
            session.act(accepted(reply, context_id, turn))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--participant-python", required=True, help="a Python with requirements-agentbeats.txt")
    args = parser.parse_args()
    equal = total = 0
    for name, policy in SCRIPTS.items():
        command = [args.participant_python, "-B", "-m", "examples.agentbeats.participant", "--policy", policy]
        with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, text=True) as process:
            try:
                url = process.stdout.readline().strip()
                for case in PAIR:
                    with closing(Session(case)) as session:
                        asyncio.run(remote(session, url))
                        same = dump(session.row(policy)) == dump(play(case, policy))
                    print(f"{name:11} {case.id:29} {'equal' if same else 'DIFFERENT'}")
                    equal, total = equal + same, total + 1
            finally:
                process.kill()
    print(f"{equal} of {total} runs over A2A 0.3 equal direct ARB")
    return 0 if equal == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
