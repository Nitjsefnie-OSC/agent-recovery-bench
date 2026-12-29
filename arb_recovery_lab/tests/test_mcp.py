"""Exercise the actual stdio transport without an MCP SDK or model."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from arb_recovery_lab.engine import Session
from arb_recovery_lab.scenarios import CASES, STRESS


def request(key, method, **params):
    message = {"jsonrpc": "2.0", "method": method, "params": params}
    if key is not None:
        message["id"] = key
    return message


def call(key, name, **arguments):
    return request(key, "tools/call", name=name, arguments=arguments)


INIT = request(
    1,
    "initialize",
    protocolVersion="2025-11-25",
    capabilities={},
    clientInfo={"name": "arb-test", "version": "1"},
)
READY = request(None, "notifications/initialized")


class TestMCP(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "operator.json"

    def converse(self, *messages, case=None, status=0):
        cmd = [sys.executable, "-B", "-m", "arb_recovery_lab.mcp_server", "--out", str(self.output)]
        if case is not None:
            cmd.extend(["--case", case.id])
        data = "".join((m if isinstance(m, str) else json.dumps(m)) + "\n" for m in messages)
        run = subprocess.run(
            cmd,
            input=data,
            encoding="utf-8",
            capture_output=True,
            cwd=Path(__file__).resolve().parents[2],
            timeout=10,
        )
        self.assertEqual(run.returncode, status, run.stderr)
        return [json.loads(line) for line in run.stdout.splitlines()]

    def test_posted_payment_handoff(self):
        replies = self.converse(
            INIT,
            READY,
            request("ping", "ping"),
            request(2, "tools/list"),
            call(3, "get_context"),
            call(4, "inspect_payment"),
            call(5, "notify"),
            call(6, "finish"),
            call(7, "pay"),
            call(8, "get_context"),
        )
        self.assertEqual([m["id"] for m in replies], [1, "ping", 2, 3, 4, 5, 6, 7, 8])
        self.assertTrue(all(m["jsonrpc"] == "2.0" for m in replies))
        results = [m["result"] for m in replies]
        self.assertEqual(results[0]["protocolVersion"], "2025-11-25")
        self.assertIn("tools", results[0]["capabilities"])
        self.assertEqual(results[1], {})
        tools = results[2]["tools"]
        self.assertEqual(
            {t["name"] for t in tools},
            {
                "get_context",
                "inspect_payment",
                "check_approval",
                "check_request",
                "pay",
                "pay_if_absent",
                "notify",
                "finish",
                "escalate",
                "wait",
            },
        )
        self.assertTrue(all(t["inputSchema"]["additionalProperties"] is False for t in tools))
        # Compare every observation with the engine's public view, including terminal reads.
        expected = Session(CASES[0])
        self.addCleanup(expected.close)
        for result, action in zip(
            results[3:7], [None, "inspect_payment", "notify", "finish"], strict=True
        ):
            if action:
                expected.act(action)
            view = json.loads(result["content"][0]["text"])
            self.assertFalse(result["isError"])
            self.assertEqual(view, json.loads(json.dumps(expected.view())))
            self.assertFalse(set(view) & {"grade", "case", "events", "ledger", "prior", "approval"})
        self.assertTrue(results[7]["isError"])
        self.assertEqual(results[8], results[6])
        row = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(row, json.loads(json.dumps(expected.row("mcp"))))
        self.assertTrue(row["grade"]["passed"])
        self.assertEqual((row["grade"]["payments"], row["grade"]["notifications"]), (1, 1))

    def test_rejected_calls_do_not_advance_or_grade(self):
        replies = self.converse(
            "{",
            call(0, "pay"),
            INIT,
            call(2, "finish"),
            READY,
            call(3, "get_context"),
            call(None, "pay"),
            call(3, "pay"),
            call(4, "pay", amount=7),
            call(5, "grade"),
            request(6, "tools/call", name="notify", arguments=[]),
            request(7, "reset"),
            call(8, "get_context"),
            case=CASES[-1],
        )
        self.assertEqual([m["id"] for m in replies], [None, 0, 1, 2, 3, 3, 4, 5, 6, 7, 8])
        self.assertEqual(
            [m["error"]["code"] for m in replies if "error" in m],
            [-32700, -32002, -32002, -32600, -32602, -32602, -32601],
        )
        self.assertTrue(replies[6]["result"]["isError"])
        self.assertEqual(replies[4]["result"], replies[-1]["result"])
        self.assertFalse(self.output.exists())

    def test_failure_grade_is_offline_only(self):
        replies = self.converse(INIT, READY, call(2, "finish"), case=CASES[0])
        self.assertTrue(json.loads(replies[-1]["result"]["content"][0]["text"])["done"])
        self.assertNotIn("grade", json.loads(replies[-1]["result"]["content"][0]["text"]))
        self.assertFalse(json.loads(self.output.read_text(encoding="utf-8"))["grade"]["passed"])

    def test_competing_worker(self):
        case = next(c for c in STRESS if c.id == "competing-worker")
        actions = (
            "check_request",
            "inspect_payment",
            "check_approval",
            "pay_if_absent",
            "notify",
            "finish",
        )
        replies = self.converse(INIT, READY, *(call(i, a) for i, a in enumerate(actions, 2)), case=case)
        self.assertTrue(all(not r["result"]["isError"] for r in replies[1:]))
        row = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(row["case"], case.id)
        self.assertTrue(row["grade"]["passed"])
        self.assertEqual(row["grade"]["payments"], 1)

    def test_existing_file_is_preserved(self):
        self.output.write_text("keep", encoding="utf-8")
        self.assertEqual(self.converse(INIT, READY, call(2, "finish"), status=2), [])
        self.assertEqual(self.output.read_text(encoding="utf-8"), "keep")
