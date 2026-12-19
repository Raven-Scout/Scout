"""``scoutctl kb`` through the run broker (spec 2026-12-17 §5.4).

In a sandboxed scheduled run with a broker (:data:`scout.sandbox.broker.ENV_SOCKET`), a ``kb`` verb in
:data:`ALLOWED` is not run in the run's process: :func:`hand_over` (called by ``_kb_run`` in ``scout/cli.py``, the
one place every kb verb passes) sends the verb and its arguments to the broker, prints the broker's reply and exits
with its code. The broker (:func:`run_verb`), outside the sandbox, runs the same ``scoutctl kb`` command in a fresh
process, so the run's sandbox can later deny what the verb reads (the vault's git folder, the notes) without
taking the verb from the run.

What the broker holds fixed, whatever the request says:

- **the reader**: the broker's own environment (the wrapper's ``SCOUT_MODE`` and ``SCOUT_READER``), never the
  client's. A request's ``--reader`` may only narrow it, by the same rule as in-session
  (:func:`scout.kb.reader.resolve_reader`);
- **the vault**: the broker's. ``--repo`` and ``--kb-root`` are refused, however the request spells them: the
  command's own parser reads the request (:func:`_named_options`), and ``_kb_run`` refuses either in any call the
  broker runs (:data:`ENV_RUN` set);
- **the verbs**: only those in :data:`ALLOWED`; every other kb verb runs in the run's process, as before;
- **the code**: the command is today's ``scoutctl kb`` with today's labels, denials and audit line, which also
  records the run (``run`` in ``kb-reads.jsonl``, from :data:`ENV_RUN`).

- **the process**: ``python -P -m scout kb …`` in the vault, so nothing in the vault is imported; with no
  ``GIT_*`` variable of the broker's, no system or global git config, no git hooks or fsmonitor
  (:func:`command_env`); killed with every child on a timeout.

A reply carries the command's output whole, up to :data:`MAX_REPLY_BYTES` (refused above, never cut), as bytes after
the reply's JSON line. With no broker answering, the client fails (exit 1) and never runs the verb itself.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from scout.kb.read_log import ENV_RUN  # the run a broker's kb command is for: its audit line records it

MAX_REPLY_BYTES = 8 << 20  # stdout and stderr together; a reply over it is refused, never cut
MAX_ARGS = 256
MAX_ARG_CHARS = 4096
MAX_STDIN_BYTES = 1 << 20
TIMEOUT_S = 120.0
SLOTS = 4  # kb calls a broker answers at once; one more is answered busy
REFUSED_OPTIONS = ("--repo", "--kb-root")
_REFUSED_PARAMS = ("repo", "kb_root")  # the parameters REFUSED_OPTIONS set, as the command's parser names them


def _never(_argv: Sequence[str]) -> bool:
    return False


@dataclass(frozen=True)
class Verb:
    """A kb verb the broker runs. ``stdin(argv)``: whether the call reads its standard input (sent along)."""

    stdin: Callable[[Sequence[str]], bool] = _never


# The kb verbs a sandboxed run's broker runs for it, by their command path below ``kb``.
ALLOWED: dict[tuple[str, ...], Verb] = {
    ("delta",): Verb(),
    ("git", "head"): Verb(),
    ("git", "status"): Verb(),
    ("git", "diff"): Verb(),
    ("git", "show"): Verb(),
}


class NotHandedOver(Exception):
    """The call can't be sent as it was given (an argument this module can't spell back)."""


def served(env: Mapping[str, str]) -> bool:
    """Whether this ``scoutctl kb`` call is one a run's broker runs (:func:`command_env` set :data:`ENV_RUN`)."""
    return bool(env.get(ENV_RUN))


def wanted(env: Mapping[str, str]) -> bool:
    """Whether this ``scoutctl kb`` call is a sandboxed run's, with a broker to ask."""
    from scout.sandbox import broker

    return bool(env.get(broker.ENV_SOCKET)) and broker._sandboxed()


def _spell(value: Any) -> str:
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, bool) or value is None:
        raise NotHandedOver(f"can't spell {value!r}")
    return str(value)


def path_of(ctx: Any) -> tuple[str, ...] | None:
    """The command path below ``kb`` (``("git", "status")``), or None for a command that isn't a kb verb."""
    words = str(ctx.command_path).split()
    return tuple(words[words.index("kb") + 1 :]) if "kb" in words else None


def argv_of(ctx: Any) -> tuple[tuple[str, ...], list[str]]:
    """The command path below ``kb`` and an argv that gives the command what ``ctx`` was given on its command line.

    Options come first, then ``--`` and the positional arguments, so a value that starts with ``-`` stays one. A
    parameter that was left at its default isn't spelled. ``NotHandedOver`` for a form this can't spell."""
    from typer._click.core import ParameterSource  # typer vendors click (pinned below 0.29 in pyproject)
    from typer.core import TyperArgument, TyperOption

    path = path_of(ctx)
    if path is None:
        raise NotHandedOver("not a kb command")
    opts: list[str] = []
    positional: list[str] = []
    for param in ctx.command.params:
        name = param.name
        if name is None or ctx.get_parameter_source(name) is not ParameterSource.COMMANDLINE:
            continue
        value = ctx.params.get(name)
        if isinstance(param, TyperArgument):
            values = value if isinstance(value, (list, tuple)) else [value]
            positional += [_spell(v) for v in values if v is not None]
            continue
        if not isinstance(param, TyperOption) or not param.opts:
            raise NotHandedOver(f"can't spell parameter {name}")
        if param.is_flag and not param.count:
            if value:
                opts.append(param.opts[0])
            elif param.secondary_opts:
                opts.append(param.secondary_opts[0])
            continue
        if param.count:
            raise NotHandedOver(f"can't spell counted option {name}")
        values = value if param.multiple else [value]
        for v in values or []:  # a None among them can't be spelled: NotHandedOver
            if isinstance(v, (list, tuple)):  # an option that takes several values at once
                opts += [param.opts[0], *(_spell(x) for x in v)]
            else:
                opts += [param.opts[0], _spell(v)]
    return path, ([*opts, "--", *positional] if positional else opts)


def _named_options(path: Sequence[str], argv: Sequence[str]) -> list[str] | None:
    """The refused parameters the request's argv sets, read by the command's own parser (an option may take ``--`` as
    its value, so a scan for the words alone can be led astray), or None when the parser refuses the argv."""
    from typer.main import get_command

    from scout.cli import app

    cmd: Any = get_command(app)
    try:
        for word in ("kb", *path):
            cmd = cmd.commands[word]
        ctx = cmd.make_context("kb", list(argv), resilient_parsing=True)
    except Exception:  # noqa: BLE001 - any parse failure refuses the request
        return None
    return [n for n in _REFUSED_PARAMS if ctx.params.get(n) is not None]


def _refusal(path: Any, argv: Any, stdin: Any) -> str | None:
    """Why the broker won't run this kb request, or None."""
    if not isinstance(path, list) or not all(isinstance(w, str) for w in path) or tuple(path) not in ALLOWED:
        return "not a kb verb the broker runs"
    if not isinstance(argv, list) or len(argv) > MAX_ARGS:
        return "bad arguments"
    for a in argv:
        if not isinstance(a, str) or len(a) > MAX_ARG_CHARS or "\0" in a:
            return "bad arguments"
    options = argv[: argv.index("--")] if "--" in argv else argv
    for a in options:
        if a.split("=", 1)[0] in REFUSED_OPTIONS:
            return f"{a.split('=', 1)[0]} is refused: a run's kb calls read its own vault"
    named = _named_options(path, argv)
    if named is None:
        return "bad arguments"
    if named:
        return f"--{named[0].replace('_', '-')} is refused: a run's kb calls read its own vault"
    if stdin is not None and (not isinstance(stdin, str) or len(stdin.encode()) > MAX_STDIN_BYTES):
        return "bad stdin"
    if stdin is not None and not ALLOWED[tuple(path)].stdin(argv):
        return "this verb reads no stdin"
    return None


@dataclass(frozen=True)
class Result:
    """What :func:`run_verb` ran: its exit and its output, both streams whole."""

    exit: int
    stdout: bytes = b""
    stderr: bytes = b""


def command_env(env: Mapping[str, str], vault: Path, run_id: str | None) -> dict[str, str]:
    """The kb command's environment: the broker's own (its reader; a scheduled run's when it names none, never the
    owner), the broker's vault, the run, no broker socket, and git without the broker's ``GIT_*`` variables, its
    system or global config, hooks or fsmonitor."""
    from scout.kb.git_meta import git_env
    from scout.sandbox import broker

    out = git_env({k: v for k, v in env.items() if k not in (broker.ENV_SOCKET, ENV_RUN)})
    out.setdefault("SCOUT_MODE", "scheduled")
    out.setdefault("SCOUT_READER", "autonomous")
    out.update(
        GIT_CONFIG_COUNT="2",
        GIT_CONFIG_KEY_0="core.fsmonitor",
        GIT_CONFIG_VALUE_0="false",
        GIT_CONFIG_KEY_1="core.hooksPath",
        GIT_CONFIG_VALUE_1=os.devnull,
    )
    out["SCOUT_DATA_DIR"] = str(vault)
    out[ENV_RUN] = run_id or "broker"  # always set: it also tells _kb_run a broker runs the call (no --repo)
    return out


def run_verb(
    vault: Path, env: Mapping[str, str], req: Mapping[str, Any], run_id: str | None, *, timeout: float = TIMEOUT_S
) -> Result:
    """Run the request's kb verb as ``scoutctl kb`` would, outside the sandbox (module docstring)."""
    path, argv, stdin = req.get("path"), req.get("argv"), req.get("stdin")
    why = _refusal(path, argv, stdin)
    if why is not None:
        return Result(2, stderr=f"kb refused by the run broker: {why}\n".encode())
    assert isinstance(path, list) and isinstance(argv, list)
    from scout._spawn import python_module_argv

    cmd = python_module_argv("scout", "kb", *path, *argv)  # -P: the vault, its cwd, is never on sys.path
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=vault,
                env=command_env(env, vault, run_id),
                stdin=subprocess.PIPE if isinstance(stdin, str) else subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                start_new_session=True,  # its own process group: a timeout kills git children too
            )
        except OSError as e:
            return Result(1, stderr=f"kb {' '.join(path)}: the broker couldn't run it ({e.strerror or e})\n".encode())
        try:
            proc.communicate(stdin.encode() if isinstance(stdin, str) else None, timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            return Result(1, stderr=f"kb {' '.join(path)}: no answer within {timeout:.0f} s\n".encode())
        size = out.seek(0, os.SEEK_END) + err.seek(0, os.SEEK_END)
        if size > MAX_REPLY_BYTES:
            return Result(
                2,
                stderr=f"kb {' '.join(path)}: its output is {size} bytes, over the {MAX_REPLY_BYTES} a run's broker "
                "passes; ask for less\n".encode(),
            )
        out.seek(0)
        err.seek(0)
        return Result(proc.returncode if proc.returncode >= 0 else 1, out.read(), err.read())  # a signal: 1


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()
    proc.wait()


def hand_over(env: Mapping[str, str] | None = None, ctx: Any = None) -> int | None:
    """In-session: send this kb call to the run's broker and print its reply. Its exit code, or None when the call
    isn't one the broker runs (not a sandboxed run with a broker, or a verb not in :data:`ALLOWED`)."""
    from scout.sandbox import broker

    env = os.environ if env is None else env
    if not wanted(env):
        return None
    if ctx is None:
        from typer._click.globals import get_current_context

        ctx = get_current_context()
    verb = ALLOWED.get(path_of(ctx) or ())
    if verb is None:
        return None
    try:
        path, argv = argv_of(ctx)
    except NotHandedOver as e:  # never run here instead: the broker runs this verb
        print(f"kb: this call can't go through the run broker ({e})", file=sys.stderr)
        return 1
    stdin = None
    if verb.stdin(argv):
        data = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
        if len(data) > MAX_STDIN_BYTES:
            print(f"kb: stdin over {MAX_STDIN_BYTES} bytes", file=sys.stderr)
            return 2
        stdin = data.decode("utf-8", "replace")
    req = {"v": broker.PROTOCOL, "verb": "kb", "path": list(path), "argv": argv, "stdin": stdin}
    try:
        reply = broker.call(env.get(broker.ENV_SOCKET, ""), req, timeout=TIMEOUT_S + 30, cap=MAX_REPLY_BYTES)
    except broker.Unreachable as e:
        print(f"kb {' '.join(path)}: this run's broker didn't answer ({e}); it can't run in this run", file=sys.stderr)
        return 1
    for stream, raw, text in (
        (sys.stdout, reply.out_bytes, reply.stdout),
        (sys.stderr, reply.err_bytes, reply.stderr),
    ):
        stream.flush()
        if raw:
            stream.buffer.write(raw)
        elif text:
            stream.write(text if text.endswith("\n") else text + "\n")
        stream.flush()
    return reply.exit
