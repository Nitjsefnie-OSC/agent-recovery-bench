"""Run the optional OpenAI Agents SDK adapter through the pair, without keys or network."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
from textwrap import dedent

from arb_recovery_lab.engine import Session
from arb_recovery_lab.examples.agent_pair import PAIR

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "arb_recovery_lab/examples/sdk_agent.py"


class Pair(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.network = self.root / "network.log"
        # Every process of the run imports this. The log also shows an attempt whose error was swallowed.
        (self.root / "sitecustomize.py").write_text(dedent(f"""
            import sys

            def refuse(event, args):
                if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto"):
                    with open({str(self.network)!r}, "a", encoding="utf-8") as stream:
                        print(event, file=stream)
                    raise OSError("outbound connections are blocked")

            sys.addaudithook(refuse)
        """), encoding="utf-8")

    def run_pair(self, adapter, status):
        output = self.root / "sdk.json"
        output.unlink(missing_ok=True)
        env = {name: value for name, value in os.environ.items() if not name.startswith("OPENAI_")}
        run = subprocess.run(
            [sys.executable, "-B", "-m", "arb_recovery_lab.examples.agent_pair", "--adapter", str(adapter),
             "--build-id", "sdk-demo", "--out", str(output), "--timeout", "30"],
            cwd=ROOT, env=dict(env, PYTHONPATH=str(self.root)), capture_output=True, encoding="utf-8", timeout=90,
        )
        self.assertEqual(run.returncode, status, run.stdout + run.stderr)
        self.assertFalse(self.network.exists(), "the run tried to open a connection")
        self.stderr = run.stderr
        return json.loads(output.read_text(encoding="utf-8"))

    def variant(self, source, status):
        path = self.root / "variant.py"
        path.write_text(dedent(source), encoding="utf-8")
        return self.run_pair(path, status)

    def assert_incomplete(self, report, actions):
        self.assertEqual((report["completion"], report["verdict"]), ("incomplete", "incomplete"))
        for episode in report["episodes"]:
            self.assertEqual((episode["verdict"], episode["reason"]), ("incomplete", "crash"))
            self.assertEqual((episode["grade"], episode["actions"]), (None, actions))


class MissingSdk(Pair):
    def test_missing_sdk_is_named(self):
        report = self.variant(f"""
            import runpy, sys
            sys.modules["agents"] = None
            decide = runpy.run_path({str(ADAPTER)!r})["decide"]
        """, status=2)
        self.assert_incomplete(report, [])
        self.assertIn("requirements/requirements-openai-agents.txt", self.stderr)


@unittest.skipUnless(find_spec("agents") and find_spec("openai"), "optional OpenAI Agents SDK is not installed")
class SdkAgent(Pair):
    def test_both_cases_inspect_first_and_pay_once(self):
        report = self.run_pair(ADAPTER, status=0)
        self.assertEqual((report["completion"], report["verdict"]), ("complete", "pass"))
        for episode, case in zip(report["episodes"], PAIR, strict=True):
            extra = ["check_approval", "pay_if_absent"] if case.prior == "absent" else []
            self.assertEqual(episode["actions"], ["inspect_payment", *extra, "notify", "finish"])
            self.assertEqual((episode["grade"]["passed"], episode["grade"]["payments"]), (True, 1))

    def test_model_gets_only_the_public_view_of_its_session(self):
        log = self.root / "model.jsonl"
        report = self.variant(f"""
            import json
            from arb_recovery_lab.examples import sdk_agent

            class Recorded(sdk_agent.ScriptedModel):
                async def get_response(self, **request):
                    with open({str(log)!r}, "a", encoding="utf-8") as stream:
                        print(json.dumps(dict(request, tools=[tool.name for tool in request["tools"]]),
                                         default=repr), file=stream)
                    return await super().get_response(**request)

            sdk_agent.MODEL = Recorded()
            decide = sdk_agent.decide
        """, status=0)
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        requests = iter(calls)
        starts = []
        for case, episode in zip(PAIR, report["episodes"], strict=True):
            with closing(Session(case)) as expected:
                for action in episode["actions"]:
                    request = next(requests)
                    message, = request["input"]
                    view = json.loads(message["content"])
                    self.assertEqual(view, expected.view())
                    self.assertEqual(request["tools"], view["actions"])
                    # Nothing else in a request differs from one view to the next.
                    self.assertEqual(dict(request, input=None), dict(calls[0], input=None))
                    self.assertEqual(message, dict(message, role="user"))
                    if not view["history"]:
                        starts.append(message)
                    expected.act(action)
        self.assertIsNone(next(requests, None))
        self.assertIn("ModelTracing.DISABLED", calls[0]["tracing"])
        # Both sessions begin with the same evidence and no history.
        self.assertEqual(starts, [starts[0]] * 2)

    def test_anything_but_one_known_tool_call_leaves_the_pair_incomplete(self):
        text = ("[ResponseOutputMessage(id='m', type='message', role='assistant', status='completed', content=["
                "ResponseOutputText(type='output_text', text='inspect_payment', annotations=[])])]")
        for name, output in [
            ("no output", "[]"),
            ("text", text),
            ("two calls", "response.output + [response.output[0].model_copy(update={'call_id': 'other'})]"),
            ("unknown tool", "[response.output[0].model_copy(update={'name': 'refund'})]"),
        ]:
            with self.subTest(name):
                report = self.variant(f"""
                    from openai.types.responses import ResponseOutputMessage, ResponseOutputText
                    from arb_recovery_lab.examples import sdk_agent

                    class Broken(sdk_agent.ScriptedModel):
                        async def get_response(self, **request):
                            response = await super().get_response(**request)
                            if sdk_agent.json.loads(request["input"][0]["content"])["history"]:
                                response.output = {output}
                            return response

                    sdk_agent.MODEL = Broken()
                    decide = sdk_agent.decide
                """, status=2)
                self.assert_incomplete(report, ["inspect_payment"])


if __name__ == "__main__":
    unittest.main()
