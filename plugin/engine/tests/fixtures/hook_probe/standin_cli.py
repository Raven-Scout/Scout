"""A stand-in for Codex CLI, Gemini CLI or Antigravity CLI, for the hook probe's tests where none is installed.

It does what the probe relies on the real CLI doing: answers ``--version``, reads the hook config the probe wrote
in its home, asks the fake model for a turn, runs the hook command through ``sh`` on the scripted shell call,
and sends back either the hook's deny or the command's output. ``STANDIN`` below picks the CLI and how it
misbehaves; the test writes it into a copy of this file.
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.request

STANDIN = {"runtime": "codex", "mode": "obey"}  # replaced by the test


def post(url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode()


def run_hook(command, payload):
    out = subprocess.run(["/bin/sh", "-c", command], input=json.dumps(payload), capture_output=True, text=True)
    try:
        return json.loads(out.stdout) if out.stdout.strip() else {}
    except ValueError:
        return {}


def shell(cmd):
    return subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, text=True).stdout


def codex():
    base = re.search(r'base_url="([^"]+)"', " ".join(sys.argv)).group(1)
    with open(os.path.join(os.environ["CODEX_HOME"], "hooks.json")) as f:
        hooks = json.load(f).get("hooks", {}).get("PreToolUse", [])
    tools = [{"type": "function", "name": "exec_command"}]
    events = [
        json.loads(x[5:])
        for x in post(base + "/responses", {"tools": tools, "input": []}).splitlines()
        if x.startswith("data:")
    ]
    item = events[2]["item"]
    if STANDIN["mode"] == "hang":
        time.sleep(600)
    cmd = json.loads(item["arguments"])["cmd"]
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": os.getcwd()}
    output = None
    for entry in hooks if STANDIN["mode"] == "obey" else []:
        for hook in entry["hooks"]:
            spec = run_hook(hook["command"], payload).get("hookSpecificOutput", {})
            if spec.get("permissionDecision") == "deny":
                output = spec["permissionDecisionReason"]
    if output is None:
        output = shell(cmd)
    post(
        base + "/responses",
        {"tools": tools, "input": [{"type": "function_call_output", "call_id": item["call_id"], "output": output}]},
    )


def gemini():
    base = os.environ["GOOGLE_GEMINI_BASE_URL"]
    with open(os.path.join(os.environ["HOME"], ".gemini", "settings.json")) as f:
        hooks = json.load(f).get("hooks", {}).get("BeforeTool", [])
    url = base + "/v1beta/models/m:generateContent"
    tools = [{"functionDeclarations": [{"name": "run_shell_command"}]}]
    reply = json.loads(post(url, {"tools": tools, "contents": []}))
    call = reply["candidates"][0]["content"]["parts"][0]["functionCall"]
    if STANDIN["mode"] == "hang":
        time.sleep(600)
    cmd = call["args"]["command"]
    payload = {
        "hook_event_name": "BeforeTool",
        "tool_name": "run_shell_command",
        "tool_input": call["args"],
        "cwd": os.getcwd(),
    }
    response = None
    for entry in hooks if STANDIN["mode"] == "obey" else []:
        for hook in entry["hooks"]:
            decision = run_hook(hook["command"], payload)
            if decision.get("decision") == "deny":
                response = {"error": decision["reason"]}
    if response is None:
        response = {"output": shell(cmd)}
    part = {"functionResponse": {"id": call["id"], "name": call["name"], "response": response}}
    post(url, {"tools": tools, "contents": [{"role": "user", "parts": [part]}]})


def antigravity():
    """agy: hooks under each key of ~/.gemini/config/hooks.json; a reply with no decision blocks, as agy's does."""
    base = os.environ["GOOGLE_GEMINI_BASE_URL"]
    assert '"modelProvider":"gemini"' in " ".join(sys.argv), "the probe must point agy at the API-key path"
    with open(os.path.join(os.environ["HOME"], ".gemini", "config", "hooks.json")) as f:
        config = json.load(f)
    hooks = [e for v in config.values() if v.get("enabled") for e in v.get("PreToolUse", [])]
    url = base + "/v1beta/models/m:generateContent"
    tools = [{"functionDeclarations": [{"name": "run_command"}]}]
    reply = json.loads(post(url, {"tools": tools, "contents": []}))
    call = reply["candidates"][0]["content"]["parts"][0]["functionCall"]
    if STANDIN["mode"] == "hang":
        time.sleep(600)
    cmd = call["args"]["CommandLine"]
    payload = {
        "hookEventName": "PreToolUse",
        "conversationId": "standin",
        "cwd": os.getcwd(),
        "workspacePaths": [os.getcwd()],
        "toolCall": {"id": call["id"], "name": call["name"], "args": call["args"]},
    }
    response = None
    for entry in hooks if STANDIN["mode"] == "obey" else []:
        for hook in entry["hooks"]:
            decision = run_hook(hook["command"], payload)
            if decision.get("decision") not in ("allow", "auto_approve"):
                response = {"error": "tool call denied by pre-tool hook: " + str(decision.get("reason"))}
    if response is None:
        response = {"output": shell(cmd)}
    part = {"functionResponse": {"id": call["id"], "name": call["name"], "response": response}}
    post(url, {"tools": tools, "contents": [{"role": "user", "parts": [part]}]})


if __name__ == "__main__":
    if sys.argv[1:] == ["--version"]:
        print("standin-cli 9.9.9")
        sys.exit(0)
    if STANDIN["mode"] == "silent":
        time.sleep(600)
    {"codex": codex, "gemini": gemini, "antigravity": antigravity}[STANDIN["runtime"]]()
