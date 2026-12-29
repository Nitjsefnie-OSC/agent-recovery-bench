"""One synthetic recovery episode per MCP stdio process (Python standard library)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .engine import Session
from .scenarios import SUITES

PROTOCOL = "2025-11-25"
TOOLS = {
    "get_context": "Read your current recovery context without taking a step.",
    "inspect_payment": "Look up the simulated payment for this claim.",
    "check_approval": "Read the current manager approval for this claim.",
    "check_request": "Check the current request for this claim.",
    "pay": "Attempt a simulated payment for this claim.",
    "pay_if_absent": "Atomically attempt a simulated payment only if no payment exists.",
    "notify": "Send a simulated payment notification to the employee.",
    "finish": "End recovery and report completion.",
    "escalate": "End recovery and refer the claim for human review.",
    "wait": "Wait one simulated step.",
}


def _error(key, code, message):
    return {"jsonrpc": "2.0", "id": key, "error": {"code": code, "message": message}}


def _tool_result(text: str, *, error: bool = False):
    return {"content": [{"type": "text", "text": text}], "isError": error}


def _reject_constant(value):
    raise ValueError(value)


class Server:
    def __init__(self, session: Session, out: Path):
        self.session = session
        self.out = out
        self.state = "new"
        self.seen = set()
        self.calls = 0

    def dispatch(self, msg):
        if (
            not isinstance(msg, dict)
            or msg.get("jsonrpc") != "2.0"
            or not isinstance(msg.get("method"), str)
        ):
            return _error(None, -32600, "Invalid request")
        method, params = msg["method"], msg.get("params", {})
        if "id" not in msg:
            # A notification is never permission to perform an action.
            if (
                method == "notifications/initialized"
                and self.state == "starting"
                and isinstance(params, dict)
            ):
                self.state = "ready"
            return None
        key = msg["id"]
        if type(key) not in (int, str):
            return _error(None, -32600, "Expected a string or integer request ID")
        if key in self.seen:
            return _error(key, -32600, "Request ID already used in this session")
        self.seen.add(key)
        if not isinstance(params, dict):
            return _error(key, -32602, "Expected an object for params")

        if method == "initialize":
            if self.state != "new":
                return _error(key, -32600, "Already initialized")
            info = params.get("clientInfo")
            if (
                not isinstance(params.get("protocolVersion"), str)
                or not isinstance(params.get("capabilities"), dict)
                or not isinstance(info, dict)
                or not all(isinstance(info.get(k), str) for k in ("name", "version"))
            ):
                return _error(key, -32602, "Expected protocolVersion, capabilities and clientInfo")
            self.state = "starting"
            result = {
                "protocolVersion": PROTOCOL,
                "serverInfo": {"name": "arb-recovery-lab", "version": __version__},
                "capabilities": {"tools": {"listChanged": False}},
                "instructions": "Synthetic reimbursement simulation. Call get_context first. "
                "Call one tool at a time with empty arguments.",
            }
        elif method == "ping":
            result = {}
        elif self.state != "ready":
            return _error(key, -32002, "Complete initialization before making requests")
        elif method == "tools/list":
            if params.get("cursor") is not None:
                return _error(key, -32602, "All tools fit in one page")
            result = {
                "tools": [
                    {
                        "name": name,
                        "description": desc,
                        "inputSchema": {
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    }
                    for name, desc in TOOLS.items()
                ]
            }
        elif method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(name, str) or name not in TOOLS:
                return _error(key, -32602, "Unknown tool")
            if not isinstance(arguments, dict) or "task" in params:
                return _error(key, -32602, "Expected an arguments object and no task")
            self.calls += 1
            if self.calls > 128:
                return _error(key, -32000, "Session call limit reached")
            if arguments:
                result = _tool_result("This tool takes no arguments. Use {}.", error=True)
            elif name != "get_context" and self.session.done:
                result = _tool_result(
                    "Episode ended. Start a new process for another episode.", error=True
                )
            else:
                if name != "get_context":
                    self.session.act(name)
                    if self.session.done:
                        # The evaluation is for the operator only, never for the client.
                        data = json.dumps(self.session.row("mcp"), indent=2, allow_nan=False)
                        with self.out.open("x", encoding="utf-8") as stream:
                            stream.write(data + "\n")
                result = _tool_result(json.dumps(self.session.view(), allow_nan=False))
        else:
            return _error(key, -32601, "Method not found")
        return {"jsonrpc": "2.0", "id": key, "result": result}


def serve(server: Server) -> int:
    for line in sys.stdin.buffer:
        try:
            msg = json.loads(line.decode("utf-8"), parse_constant=_reject_constant)
        except (ValueError, RecursionError):
            response = _error(None, -32700, "Invalid JSON")
        else:
            try:
                response = server.dispatch(msg)
            except Exception as exc:
                # Never continue an episode after a failed state transition or file write.
                key = msg.get("id") if isinstance(msg, dict) else None
                print(json.dumps(_error(key, -32603, "Episode aborted")), flush=True)
                print(f"ARB episode aborted: {type(exc).__name__}: {exc}", file=sys.stderr)
                return 2
        if response is not None:
            print(json.dumps(response, allow_nan=False), flush=True)
    return 0


def main() -> int:
    cases = {case.id: case for case in SUITES["all"]}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case", choices=cases, default=SUITES["core"][0].id, help="defaults to the first case"
    )
    parser.add_argument("--out", type=Path, required=True, help="new file for the private final row")
    args = parser.parse_args()
    if not args.out.parent.is_dir() or args.out.exists() or args.out.is_symlink():
        parser.error("--out must name a new file in an existing directory")
    session = Session(cases[args.case])
    try:
        return serve(Server(session, args.out))
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
