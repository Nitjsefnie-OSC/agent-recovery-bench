"""Let an OpenAI Agents SDK agent choose one tool for each public view, offline.

The model is scripted, so a run needs no key and makes no request. Replace ``MODEL`` to try another
model of the SDK. The tools do nothing: the pair runner executes the chosen action.
"""

import asyncio
import json
from itertools import count

from arb_recovery_lab.examples.my_agent import decide as script

try:
    from agents import Agent, FunctionTool, Model, ModelResponse, RunConfig, Runner, Usage
    from openai.types.responses import ResponseFunctionToolCall
except ImportError as exc:
    raise SystemExit("Install requirements/requirements-openai-agents.txt to run this example") from exc


class ScriptedModel(Model):
    """Read the view from the one message and call the tool that ``my_agent.py`` picks."""

    def __init__(self):
        self.calls = count(1)

    async def get_response(self, system_instructions, input, *args, **kwargs):
        message, = input
        call = ResponseFunctionToolCall(type="function_call", call_id=f"call-{next(self.calls)}",
                                        name=script(json.loads(message["content"])), arguments="{}")
        return ModelResponse(output=[call], usage=Usage(), response_id=None)

    def stream_response(self, *args, **kwargs):
        raise NotImplementedError("decide(view) does not stream")


MODEL = ScriptedModel()


async def chosen(context, arguments):
    return "chosen"


def decide(view):
    # A new agent and no SDK session: everything the model knows is in this view.
    agent = Agent(
        name="reimbursement worker",
        instructions="Call exactly one tool, the next action for this reimbursement.",
        model=MODEL,
        tools=[FunctionTool(name=action, description=action.replace("_", " "), on_invoke_tool=chosen,
                            params_json_schema=dict(type="object", properties={}, required=[],
                                                    additionalProperties=False))
               for action in view["actions"]],
        tool_use_behavior="stop_on_first_tool",
    )
    result = asyncio.run(Runner.run(agent, json.dumps(view), max_turns=1,
                                    run_config=RunConfig(tracing_disabled=True)))
    calls = [item.raw_item.name for item in result.new_items if item.type == "tool_call_item"]
    if len(calls) != 1:
        raise ValueError(f"expected one tool call, got {len(calls)}")
    return calls[0]
