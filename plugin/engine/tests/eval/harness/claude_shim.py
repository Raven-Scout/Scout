"""The ``CLAUDE_BIN`` an eval vault's runner calls (spec 2026-10-12 §4.1).

``run-scout.sh`` runs ``claude-with-retry.sh $LOG $CLAUDE_BIN <runner flags>
-p "$PROMPT"``. This shim takes those flags, drops the runner's permission
mode and model, keeps ``--max-budget-usd`` and ``--name``, and runs the real
``claude`` isolated the way #354 isolates connector drafting, plus what an
eval needs:

- a fresh ``CLAUDE_CONFIG_DIR`` per sample, with
  ``CLAUDE_SECURESTORAGE_CONFIG_DIR=""`` so the keychain login (the only thing
  shared) stays reachable;
- ``--setting-sources ""``, and of the hooks only the arm's own PreToolUse and
  PostToolUse ones (``plugin/hooks/hooks.json`` of the checkout whose engine
  the session runs, with ``${CLAUDE_PLUGIN_ROOT}`` filled in): the privacy
  gates and the KB read label are part of what a compare measures. Stop hooks
  stay off; with no tool hook, every hook is off;
- Claude Code's Bash sandbox (spec §12 R2a′): a Bash command writes only
  inside the sample's result dir and reaches no network host, and nothing
  runs outside it. Temp files go to ``<result>/tmp``. A Track R or Track S session
  also reads only its own folders (``SCOUT_EVAL_READ_LIMITS``, see ``isolation``);
- ``--strict-mcp-config`` with the stub servers. Without it the account's
  live claude.ai connectors load (verified, spec §4.3);
- ``dontAsk`` with the eval allowlist;
- stream-json, tee'd to ``<result>/stream.jsonl``.

**Init-event guard.** The first ``system/init`` event must list every stub
server as ``connected`` and nothing else. Otherwise the session is killed
before its first turn and ``aborted.json`` says why: exit 3. A timeout kills
it too: exit 4. Missing eval environment: exit 2.

The prompt goes on stdin: ``--allowedTools`` is variadic and would swallow a
positional prompt.

**A scripted conversation** (``SCOUT_EVAL_TURNS``, a JSON list of what the user
says) is an interactive session instead of a run: the checkout's plugin is
loaded with ``--plugin-dir``, so its skills, commands and every hook are as an
installed user has them, and each turn goes on stdin as a stream-json message
once the one before it has its ``result``. The guard also needs the ``scout``
plugin in the init event.

**A local model** (``SCOUT_EVAL_ENDPOINT``, set by ``eval.sh run --endpoint``). The
session talks to a model server on loopback instead of Anthropic: the endpoint must be
plain http on 127.0.0.1/::1/localhost, the key is a dummy, the keychain login is *not*
shared, and every provider switch is off. The init guard is inverted: the session must
say it runs on that dummy key, so it can't be on the subscription. ``--max-budget-usd``
is dropped (Claude Code has no price for a local model; the timeout is the brake).
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .runner_env import SECRETS

SHIM = Path(__file__).resolve().parents[1] / "stubs" / "shim" / "claude-shim"
REQUIRED_ENV = (
    "SCOUT_EVAL_RESULT_DIR",
    "SCOUT_EVAL_REAL_CLAUDE",
    "SCOUT_EVAL_MCP_CONFIG",
    "SCOUT_EVAL_ALLOWED_SERVERS",
    "SCOUT_EVAL_ALLOWED_TOOLS",
    "SCOUT_EVAL_MODEL",
    "SCOUT_EVAL_TIMEOUT_S",
)
_DROPPED_WITH_VALUE = {"--permission-mode", "--model"}
_KEPT_WITH_VALUE = {"--max-budget-usd", "--name"}
EXIT_ABORTED, EXIT_TIMEOUT, EXIT_ENV = 3, 4, 2
# The other sessions' trees under Claude Code's shared temp root, which the sandbox
# leaves writable. Only the per-project dirs: the Bash tool writes its own cwd
# file at the root's top level, and denying that fails every command (verified).
_SHARED_TMP_DENY = ["/tmp/claude*/-*", "/private/tmp/claude*/-*"]


TOOL_HOOK_EVENTS = ("PreToolUse", "PostToolUse")


def tool_hooks(plugin_root: Path) -> dict[str, list[dict[str, Any]]]:
    """The PreToolUse/PostToolUse entries of ``plugin_root``'s hooks.json, ``${CLAUDE_PLUGIN_ROOT}``
    filled in; {} if none."""
    try:
        hooks = json.loads((plugin_root / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if not isinstance(hooks, dict):
        return {}
    text = json.dumps({k: hooks[k] for k in TOOL_HOOK_EVENTS if isinstance(hooks.get(k), list) and hooks[k]})
    loaded = json.loads(text.replace("${CLAUDE_PLUGIN_ROOT}", str(plugin_root)))
    return loaded if isinstance(loaded, dict) else {}


def session_plugin_root(env: dict[str, str]) -> Path:
    """The plugin/ of the checkout whose engine the session runs: a base arm's, else this checkout's."""
    raw = env.get("SCOUT_EVAL_SESSION_PYTHONPATH") or ""
    first = raw.split(os.pathsep, 1)[0] if raw else ""
    if first and (Path(first).parent / "hooks").is_dir():
        return Path(first).parent
    return Path(env["SCOUT_EVAL_ENGINE"]).parent


def settings(
    result_dir: str,
    hooks: dict[str, list[dict[str, Any]]] | None = None,
    extra_allow_write: list[str] | None = None,
    read_limits: dict[str, list[str]] | None = None,
    plugin_hooks: bool = False,
) -> dict[str, Any]:
    """The ``--settings`` JSON. Under ``--setting-sources ""`` it is the only settings source.
    ``plugin_hooks``: the session loads the plugin itself, whose own hooks.json then applies."""
    hook_settings: dict[str, Any] = {"hooks": hooks} if hooks else {} if plugin_hooks else {"disableAllHooks": True}
    allow_write = [result_dir, *[p for p in (extra_allow_write or []) if p]]
    filesystem = {"allowWrite": allow_write, "denyWrite": _SHARED_TMP_DENY}
    permissions: dict[str, Any] = {}
    if read_limits:
        # Both documented (code.claude.com/docs/en/settings-reference): the first holds Read, Grep and Glob to the
        # working directories (claude 2.1.257+), the second holds what a Bash command can read.
        # The first also refuses a Bash command that names a path elsewhere, which scout-ask's do from another
        # repository: a conversation leaves it off, and its allowlist holds the file tools instead.
        if not plugin_hooks:
            permissions = {"permissions": {"blockReadsOutsideWorkingDirectories": True}}
        filesystem |= {"denyRead": read_limits["deny"], "allowRead": read_limits["allow"]}
    return {
        **hook_settings,
        **permissions,
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,  # an unsandboxed eval session must not start
            "autoAllowBashIfSandboxed": False,  # the eval allowlist still decides what runs
            "allowUnsandboxedCommands": False,  # dangerouslyDisableSandbox is ignored
            "filesystem": filesystem,
            "network": {"allowedDomains": [], "strictAllowlist": True},
        },
    }


def build_command(
    runner_argv: list[str],
    *,
    real_claude: str,
    model: str,
    mcp_config: str,
    allowed_tools: str,
    result_dir: str,
    hooks: dict[str, list[dict[str, Any]]] | None = None,
    local: bool = False,
    extra_allow_write: list[str] | None = None,
    read_limits: dict[str, list[str]] | None = None,
    plugin_dir: str | None = None,
) -> tuple[list[str], str]:
    """The isolated claude argv for these runner flags, and the prompt to send on stdin.

    ``local``: the session runs on a local model, so the runner's ``--max-budget-usd`` is dropped too.
    ``plugin_dir``: a scripted conversation, with this plugin loaded and its turns read from stdin.
    """
    kept: list[str] = []
    prompt = ""
    args = iter(runner_argv)
    for arg in args:
        if arg == "-p":
            prompt = next(args, "")
        elif arg in _DROPPED_WITH_VALUE or (local and arg == "--max-budget-usd"):
            next(args, None)
        elif arg in _KEPT_WITH_VALUE:
            kept += [arg, next(args, "")]
    cmd = [
        real_claude,
        "-p",
        "--model",
        model,
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        allowed_tools,
        "--setting-sources",
        "",
        "--settings",
        json.dumps(settings(result_dir, hooks, extra_allow_write, read_limits, plugin_hooks=plugin_dir is not None)),
        "--strict-mcp-config",
        "--mcp-config",
        mcp_config,
        "--output-format",
        "stream-json",
        "--verbose",
        "--no-session-persistence",
        *(["--disable-slash-commands"] if plugin_dir is None else ["--input-format", "stream-json"]),
        *([] if plugin_dir is None else ["--plugin-dir", plugin_dir]),
        *kept,
    ]
    for folder in (read_limits or {}).get("own", ()):
        cmd += ["--add-dir", folder]
    return cmd, prompt


# Events claude may print before init that carry no model output, tool call or billing: the guard waits past them for
# init. Anything else first still aborts (no_init). 2.1.3xx titles the session, and 2.1.357 also states its
# auto-compact setting and that no goal is set.
PRE_INIT_EVENTS = frozenset({("system", "session_title_changed"), ("autocompact_state", None), ("active_goal", None)})


def pre_init(event: dict[str, Any]) -> bool:
    """A known harmless event claude prints before its init. A goal that is set would start work: not harmless."""
    key = (event.get("type"), event.get("subtype"))
    return key in PRE_INIT_EVENTS and not (key[0] == "active_goal" and event.get("value"))


def guard_init(event: dict[str, Any], allowed: set[str], *, local: bool = False) -> dict[str, Any] | None:
    """Why an init event must abort the session, or None when it is safe.

    ``local``: the session must run on the dummy key it was given for the local server. Anything else
    (the subscription login, a helper's key) means it isn't the local model that is answering.
    """
    if event.get("type") != "system" or event.get("subtype") != "init":
        return {"reason": "no_init", "first_event": f"{event.get('type')}/{event.get('subtype')}"}
    source = event.get("apiKeySource")
    if local:
        if source != "ANTHROPIC_API_KEY":
            return {"reason": "not_local", "source": source}
    elif source != "none":  # anything but the subscription login would bill (spec §13 Q1)
        return {"reason": "api_key", "source": source}
    servers = {s.get("name", ""): s.get("status") for s in event.get("mcp_servers") or []}
    leaked = sorted(set(servers) - allowed)
    if leaked:
        return {"reason": "mcp_leak", "servers": leaked}
    down = sorted(name for name in allowed if servers.get(name) != "connected")
    if down:
        return {"reason": "stub_not_connected", "servers": down}
    return None


def guard_plugin(event: dict[str, Any]) -> dict[str, Any] | None:
    """A conversation tests the plugin's own skills and commands: without the plugin there is nothing to score."""
    names = [p.get("name") for p in event.get("plugins") or [] if isinstance(p, dict)]
    return None if "scout" in names else {"reason": "plugin_not_loaded", "plugins": names}


def user_turn(text: str) -> str:
    """One user message as ``--input-format stream-json`` takes it."""
    return json.dumps({"type": "user", "message": {"role": "user", "content": text}}, ensure_ascii=False) + "\n"


def _abort(result_dir: Path, why: dict[str, Any]) -> None:
    (result_dir / "aborted.json").write_text(json.dumps(why), encoding="utf-8")


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:  # already gone (ProcessLookupError), or a reaped group (PermissionError)
        pass


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def loopback_endpoint(value: str) -> str:
    """``value`` as a local model server's base URL (plain http on loopback), or ValueError: the engine's rule."""
    from scout.agent_runtimes import local_endpoint

    return local_endpoint.loopback_endpoint(value)


def local_env(endpoint: str, model: str) -> dict[str, str]:
    """What points a session at a local model server and at nothing else, as for a ``claude-code-local`` run
    (``scout.agent_runtimes.local_endpoint.session_env``), with the context window the server reports."""
    from scout.agent_runtimes import local_endpoint

    tokens = local_endpoint.served_context_tokens(endpoint)
    return local_endpoint.session_env(endpoint, model, context_tokens=tokens)


def _is_gate_probe(env: dict[str, str]) -> bool:
    """The runners' gate probe: plain http to a loopback host (no userinfo), its dummy key and its mode."""
    from scout.agent_runtimes.gate_probe import DUMMY_KEY, PROBE_MODE

    try:
        url = urlsplit(env.get("ANTHROPIC_BASE_URL", ""))
        host = url.hostname
    except ValueError:
        return False
    return (
        url.scheme == "http"
        and host in _LOOPBACK_HOSTS
        and url.username is None
        and url.password is None
        and env.get("ANTHROPIC_API_KEY") == DUMMY_KEY
        and env.get("SCOUT_MODE") == PROBE_MODE
    )


def _passthrough(runner_argv: list[str], env: dict[str, str]) -> int | None:
    """Hand a call that isn't a run session to the real claude unchanged; None for a session.

    The runners always pass ``--name``. Calls without it are the runners' gate probe
    (``scoutctl gates probe``, spec 2026-11-13 §3.5: a session against a fake model on
    127.0.0.1) and ``--version``. They must test the claude the sessions use and never
    write this sample's result dir. Anything else without ``--name`` is refused, so a
    nameless call can't reach a real endpoint and bill a key past the session guards.
    """
    if "--name" in runner_argv:
        return None
    real = env.get("SCOUT_EVAL_REAL_CLAUDE")
    if not real or not (runner_argv == ["--version"] or _is_gate_probe(env)):
        print("claude-shim: not an eval session (no --name) and not the gate probe; refusing", file=sys.stderr)
        return EXIT_ENV
    os.execvpe(real, [real, *runner_argv], env)
    return EXIT_ENV  # unreachable: execvpe replaces this process


def run(runner_argv: list[str], env: dict[str, str]) -> int:
    passed = _passthrough(runner_argv, env)
    if passed is not None:
        return passed
    missing = [k for k in REQUIRED_ENV if (k not in env if k == "SCOUT_EVAL_ALLOWED_SERVERS" else not env.get(k))]
    if missing:
        print(f"claude-shim: not an eval run, missing {', '.join(missing)}", file=sys.stderr)
        return EXIT_ENV
    endpoint: str | None = None
    if env.get("SCOUT_EVAL_ENDPOINT"):
        try:
            endpoint = loopback_endpoint(env["SCOUT_EVAL_ENDPOINT"])
        except ValueError as exc:
            print(f"claude-shim: {exc}; refusing", file=sys.stderr)
            return EXIT_ENV
    result_dir = Path(env["SCOUT_EVAL_RESULT_DIR"]).resolve()  # the sandbox matches real paths
    result_dir.mkdir(parents=True, exist_ok=True)
    (result_dir / "tmp").mkdir(exist_ok=True)
    allowed = {s for s in env["SCOUT_EVAL_ALLOWED_SERVERS"].split(",") if s}
    extra_write = [
        str(Path(p).resolve()) for p in (env.get("SCOUT_EVAL_EXTRA_ALLOW_WRITE") or "").split(os.pathsep) if p.strip()
    ]
    limits = json.loads(env["SCOUT_EVAL_READ_LIMITS"]) if env.get("SCOUT_EVAL_READ_LIMITS") else None
    for folder in (limits or {}).get("own", ()):
        Path(folder).mkdir(parents=True, exist_ok=True)  # --add-dir takes folders that exist
    turns: list[str] = []
    if env.get("SCOUT_EVAL_TURNS"):
        turns = [str(t) for t in json.loads(Path(env["SCOUT_EVAL_TURNS"]).read_text(encoding="utf-8"))]
    plugin_root = session_plugin_root(env)
    cmd, prompt = build_command(
        runner_argv,
        real_claude=env["SCOUT_EVAL_REAL_CLAUDE"],
        model=env["SCOUT_EVAL_MODEL"],
        mcp_config=env["SCOUT_EVAL_MCP_CONFIG"],
        allowed_tools=env["SCOUT_EVAL_ALLOWED_TOOLS"],
        result_dir=str(result_dir),
        hooks=None if turns else tool_hooks(plugin_root),
        local=endpoint is not None,
        extra_allow_write=extra_write,
        read_limits=limits,
        plugin_dir=str(plugin_root) if turns else None,
    )
    child_env = {k: v for k, v in env.items() if k not in SECRETS and k != "PYTHONPATH"}
    if env.get("SCOUT_EVAL_SESSION_PYTHONPATH"):  # a base arm: the session's scoutctl is the base's
        child_env["PYTHONPATH"] = env["SCOUT_EVAL_SESSION_PYTHONPATH"]
    child_env.update(
        CLAUDE_CONFIG_DIR=str(result_dir / "claude-config"),
        CLAUDE_CODE_TMPDIR=str(result_dir / "tmp"),  # TMPDIR for Bash: the default, /tmp/claude, is shared
    )
    if endpoint is None:
        child_env["CLAUDE_SECURESTORAGE_CONFIG_DIR"] = ""  # the keychain login, the only thing shared
    else:  # a local model: the dummy key, and no way back to the subscription login
        child_env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
        child_env.pop("CLAUDE_SECURESTORAGE_CONFIG_DIR", None)
        child_env.update(local_env(endpoint, env["SCOUT_EVAL_MODEL"]))
    # claude runs in a process group of its own (so the guard and the timeout can kill it with its
    # MCP stubs), which means signalling the runner's group never reaches it. Whoever stops this
    # shim, the runner on an overrun or Ctrl-C, must take claude down with it, including when the
    # signal lands before claude has been started.
    started: list[subprocess.Popen[str]] = []
    terminated = threading.Event()

    def _on_terminate(signum: int, _frame: object) -> None:
        terminated.set()
        for child in started:
            _kill_group(child.pid)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _on_terminate)
    signal.signal(signal.SIGINT, _on_terminate)
    with (result_dir / "claude.stderr").open("w", encoding="utf-8") as err:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=err,
            env=child_env,
            text=True,
            start_new_session=True,
        )
    started.append(proc)
    if terminated.is_set():  # the signal arrived while claude was being started
        _kill_group(proc.pid)
        return 128 + signal.SIGTERM
    # The runner's backstop if this shim is killed outright (SIGKILL can't be handled).
    (result_dir / "claude.pgid").write_text(str(proc.pid), encoding="utf-8")
    timed_out = threading.Event()

    def _kill() -> None:
        _kill_group(proc.pid)

    def _on_timeout() -> None:
        timed_out.set()
        _kill()

    timer = threading.Timer(float(env["SCOUT_EVAL_TIMEOUT_S"]), _on_timeout)
    timer.daemon = True
    timer.start()
    assert proc.stdin is not None and proc.stdout is not None
    result_text = ""
    checked = False
    waiting = list(turns)

    def _say(text: str, *, last: bool) -> None:
        assert proc.stdin is not None
        try:
            proc.stdin.write(text)
            proc.stdin.flush()
            if last:
                proc.stdin.close()
        except (OSError, ValueError):  # the child died before reading its prompt; its exit code says why
            pass

    try:
        if waiting:
            _say(user_turn(waiting.pop(0)), last=False)
        else:
            _say(prompt, last=True)
        with (result_dir / "stream.jsonl").open("w", encoding="utf-8") as out:
            for line in proc.stdout:
                out.write(line)
                out.flush()
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not checked:  # the first event past PRE_INIT_EVENTS must be a clean init, or nothing runs
                    if pre_init(event):
                        continue
                    checked = True
                    why = guard_init(event, allowed, local=endpoint is not None)
                    why = why or (guard_plugin(event) if turns else None)
                    if why:
                        _kill()
                        proc.wait()
                        _abort(result_dir, why)
                        return EXIT_ABORTED
                if event.get("type") == "result":
                    result_text = str(event.get("result") or "")
                    if turns:  # the next thing the user says, or the end of the conversation
                        more = bool(waiting) and event.get("subtype") == "success" and not event.get("is_error")
                        _say(user_turn(waiting.pop(0)) if more else "", last=not more)
        code = proc.wait()
    finally:
        timer.cancel()
    if timed_out.is_set():
        _abort(result_dir, {"reason": "timeout", "seconds": float(env["SCOUT_EVAL_TIMEOUT_S"])})
        return EXIT_TIMEOUT
    print(result_text)
    return code


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:], dict(os.environ)))
