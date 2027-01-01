"""What a malformed answer can do to the ledger through the A2A 0.3 client: nothing. Offline.

It needs a Python with ``requirements-agentbeats-v03.txt`` and opens local sockets, so the core check does not
discover it.
"""

import asyncio
import json
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

from a2a.types import AgentCapabilities, AgentCard

from arb_recovery_lab.engine import Session
from arb_recovery_lab.examples.agent_pair import PAIR
from examples.agentbeats import client_v03


def data(value):
    return dict(kind="data", data=value)


def message(context_id, *parts):
    return dict(kind="message", role="agent", messageId=uuid4().hex, contextId=context_id, parts=parts)


class Server(ThreadingHTTPServer):
    """A participant that sends back whatever ``answer(turn, context_id)`` gives as the result of one request."""

    def __init__(self, answer):
        super().__init__(("127.0.0.1", 0), Handler)
        self.answer, self.url, self.requests = answer, f"http://127.0.0.1:{self.server_port}/", 0


class Handler(BaseHTTPRequestHandler):
    def reply(self, body):
        body = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        card = AgentCard(name="test", description="Synthetic data only", version="0.1", url=self.server.url, skills=[],
                         capabilities=AgentCapabilities(streaming=False),
                         default_input_modes=["application/json"], default_output_modes=["application/json"])
        self.reply(card.model_dump(mode="json", by_alias=True, exclude_none=True))

    def do_POST(self):
        self.server.requests += 1
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        asked = request["params"]["message"]
        result = self.server.answer(asked["parts"][0]["data"]["turn"], asked["contextId"])
        self.reply(dict(jsonrpc="2.0", id=request["id"], result=result))

    def log_message(self, *arguments):
        pass


class Answers(unittest.TestCase):
    def outcome(self, answer, case):
        """One episode against a scripted answer, as (error, actions, payments added, requests)."""
        with Server(answer) as server, closing(Session(case)) as session:
            thread = threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=0.01))
            thread.start()
            error = None
            try:
                asyncio.run(client_v03.remote(session, server.url))
            except ValueError as exc:
                error = str(exc)
            finally:
                server.shutdown()
                thread.join()
            paid, = session.db.execute("SELECT count(*) FROM effects WHERE kind='payment'").fetchone()
            actions = [step["action"] for step in session.history]
            return error, actions, paid - (case.prior == "posted"), server.requests

    def check(self, answers, error):
        for name, answer in answers.items():
            for case in PAIR:
                with self.subTest(answer=name, case=case.id):
                    self.assertEqual(self.outcome(answer, case), (error, [], 0, 1))

    def test_a_valid_pay_with_an_extra_part_pays_nothing(self):
        def pay_and(*extra):
            return lambda turn, context: message(context, data(dict(turn=turn, action="pay")), *extra)

        self.check({
            "another action": lambda turn, context: message(
                context, data(dict(turn=turn, action="pay")), data(dict(turn=turn, action="finish"))),
            "the same again": lambda turn, context: message(context, *[data(dict(turn=turn, action="pay"))] * 2),
            "text": pay_and(dict(kind="text", text="do not pay")),
            "no data": pay_and(data({})),
        }, "The answer is malformed")

    def test_a_malformed_single_part_pays_nothing(self):
        def one(make):
            return lambda turn, context: message(context, data(make(turn)))

        self.check({
            "no turn": one(lambda turn: dict(action="pay")),
            "no action": one(lambda turn: dict(turn=turn)),
            "one field too many": one(lambda turn: dict(turn=turn, action="pay", note="extra")),
            "a turn that is no string": one(lambda turn: dict(turn=None, action="pay")),
            "a list of actions": one(lambda turn: dict(turn=turn, action=["pay"])),
            "text": lambda turn, context: message(context, dict(kind="text", text="pay")),
            "no part": lambda turn, context: message(context),
            "a task": lambda turn, context: dict(
                kind="task", id="t", contextId=context, status=dict(
                    state="completed", message=message(context, data(dict(turn=turn, action="pay"))))),
        }, "The answer is malformed")

    def test_an_answer_of_another_turn_or_episode_pays_nothing(self):
        self.check({
            "another turn": lambda turn, context: message(context, data(dict(turn="0" * 32, action="pay"))),
            "another episode": lambda turn, context: message("0" * 32, data(dict(turn=turn, action="pay"))),
            "no episode": lambda turn, context: message(None, data(dict(turn=turn, action="pay"))),
        }, "The answer belongs to another turn or episode")

    def test_an_action_outside_the_list_changes_nothing(self):
        self.check({
            name or "empty": lambda turn, context, name=name: message(context, data(dict(turn=turn, action=name)))
            for name in ("refund_all", "invalid", "")
        }, "The answer names no allowed action")

    def test_a_valid_answer_pays(self):
        for case in PAIR:
            asked = iter(("pay", "finish"))
            with self.subTest(case=case.id):
                self.assertEqual(
                    self.outcome(lambda turn, context: message(
                        context, data(dict(turn=turn, action=next(asked)))), case),
                    (None, ["pay", "finish"], 1, 2))


if __name__ == "__main__":
    unittest.main()
