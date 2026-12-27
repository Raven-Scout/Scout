"""The invented workday's connectors as one shell command, for a run whose session has no MCP servers of its own.

``connect`` lists the tools; ``connect <server> <tool> '<json arguments>'`` calls one. The answers, the call log and the
matching rules are the eval harness's own (``harness/stubs``), so a day answers here as it does in ``eval.sh run``.
"""

from __future__ import annotations

import json
import os
import signal
import sys
from datetime import date
from pathlib import Path

import yaml

from tests.eval.harness.mcp_config import CATALOG_DIR
from tests.eval.harness.stubs.calls_log import CallsLog
from tests.eval.harness.stubs.rules import Script

SERVERS = ("slack", "linear", "calendar", "email")


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        for server in argv or SERVERS:
            for tool in yaml.safe_load((CATALOG_DIR / f"{server}.yaml").read_text(encoding="utf-8"))["tools"]:
                fields = ", ".join(tool["inputSchema"]["properties"]) or "none"
                print(f"{server} {tool['name']}: {tool['description']} Arguments: {fields}")
        return 0
    server, tool, raw = argv[0], argv[1], argv[2] if len(argv) > 2 else "{}"
    try:
        args = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"connect: the arguments are not JSON: {exc}", file=sys.stderr)
        return 2
    script = Script.load(
        Path(os.environ["SCOUT_EVAL_SCRIPT"]), today=date.fromisoformat(os.environ["SCOUT_EVAL_TODAY"])
    )
    log = CallsLog(Path(os.environ["SCOUT_EVAL_CALLS"]))
    reply = log.record(
        persona=server, tool=tool, args=args, decide=lambda hits: script.reply(server, tool, args, prior_hits=hits)
    )
    text = reply.payload if isinstance(reply.payload, str) else json.dumps(reply.payload, ensure_ascii=False)
    print(text, file=sys.stdout if reply.kind == "ok" else sys.stderr)
    return 0 if reply.kind == "ok" else 1


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # `connect | head` ends quietly
    sys.exit(main(sys.argv[1:]))
