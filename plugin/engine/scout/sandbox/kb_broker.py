"""``scoutctl kb`` through the run broker (spec 2026-12-17 §5.4).

In a sandboxed scheduled run with a broker (:data:`scout.sandbox.broker.ENV_SOCKET`), a ``kb`` verb in
:data:`ALLOWED` is not run in the run's process: :func:`hand_over` (called by ``_kb_run`` in ``scout/cli.py``, the
one place every kb verb passes) sends the verb and its arguments to the broker, prints the broker's reply and exits
with its code. The broker (:func:`run_verb`) runs the same ``scoutctl kb`` command in a fresh process, inside the
run's own tightened profile (:data:`scout.sandbox.broker.KB_PROFILE`, the exact text the run gets before the
note-read rules are added after it). So the run's sandbox can deny what the verb reads (the vault's git folder, the
notes) without taking the verb from the run, and the verb reads nothing else the run couldn't: a secret, the agent
text folder, a file a note was swapped for a link to.

What the broker holds fixed, whatever the request says:

- **the reader**: the broker's own environment (the wrapper's ``SCOUT_MODE`` and ``SCOUT_READER``), never the
  client's. A request's ``--reader`` may only narrow it, by the same rule as in-session
  (:func:`scout.kb.reader.resolve_reader`);
- **the vault**: the broker's. ``--repo``, ``--kb-root`` and ``--schema`` (which names a file) are refused, however
  the request spells them: the command's own parser reads the request (:func:`_named_options`), and ``_kb_run``
  refuses ``--repo``/``--kb-root`` in any call the broker runs (:data:`ENV_RUN` set);
- **the files**: the broker reads no file a request names. A verb that reads a file the caller names (``kb
  check-outbound <draft>``) has the client read it, inside the sandbox as before, and send its content as stdin,
  so the broker reads nothing the run couldn't;
- **the verbs**: only those in :data:`ALLOWED`; every other kb verb runs in the run's process, as before;
- **the revision and the paths**: ``kb lint``'s lossless check compares with ``HEAD`` alone, and ``kb
  check-fact-check`` reads the vault's own pre-fetched context (:class:`Verb`'s ``pinned`` and ``refused``);
- **the code**: the command is today's ``scoutctl kb`` with today's labels, denials and audit line, which also
  records the run (``run`` in ``kb-reads.jsonl``, from :data:`ENV_RUN`).

- **the process**: ``python -P -m scout kb …`` in the vault, under the run's profile (no profile: refused), so
  nothing in the vault is imported; with no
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
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from scout import sandbox
from scout.kb.read_log import ENV_RUN  # the run a broker's kb command is for: its audit line records it
from scout.sandbox import backend

MAX_REPLY_BYTES = 8 << 20  # stdout and stderr together; a reply over it is refused, never cut
MAX_ARGS = 256
MAX_ARG_CHARS = 4096
MAX_STDIN_BYTES = 1 << 20
TIMEOUT_S = 120.0
CHECK_TIMEOUT_S = 300.0  # the KB's own checks (lint, fact check): lint calls git several times for each changed note
GONE_POLL_S = 0.25  # how often a running command's broker looks whether anyone still waits for the answer
CLIENT_SLACK_S = 30.0  # the client waits this much longer than the broker lets the command run, so it hears why
SLOTS = 4  # kb calls a broker answers at once, and one label question more; one over that is answered busy
REFUSED_OPTIONS = ("--repo", "--kb-root", "--schema")
_REFUSED_PARAMS = (
    "repo",
    "kb_root",
    "schema",
)  # the parameters REFUSED_OPTIONS set, as the command's parser names them
STDIN = "-"  # the file argument of a verb whose client sends the file's content instead


def _never(_argv: Sequence[str]) -> bool:
    return False


def _options(argv: Sequence[str]) -> Sequence[str]:
    return argv[: list(argv).index("--")] if "--" in argv else argv


def _ops_on_stdin(argv: Sequence[str]) -> bool:
    """``kb edit --ops -``: the operations come on stdin (``--ops`` takes nothing else)."""
    opts = list(_options(argv))
    return any(a == "--ops" and opts[i + 1 : i + 2] == [STDIN] for i, a in enumerate(opts))


def _file_on_stdin(argv: Sequence[str]) -> bool:
    """A file verb's request: its one positional argument is :data:`STDIN`, its content the request's stdin."""
    return "--" in argv and list(argv)[list(argv).index("--") + 1 :] == [STDIN]


@dataclass(frozen=True)
class Verb:
    """A kb verb the broker runs. ``stdin(argv)``: whether the call reads its standard input (sent along).
    ``file``: the verb's one positional argument is a file the caller names; the client reads it and sends its
    content as stdin, with :data:`STDIN` in its place (the broker reads no file a request names). ``refused``: the
    parameters, as the command's parser names them, no request may set. ``pinned``: those that take one value only.
    ``timeout``: the seconds the broker lets the command run. ``writes``: it changes notes, so it is left to finish
    when its caller is gone; every other verb is stopped, as nobody can use its answer."""

    stdin: Callable[[Sequence[str]], bool] = _never
    file: bool = False
    refused: tuple[str, ...] = ()
    pinned: tuple[tuple[str, str | bool], ...] = ()
    timeout: float = TIMEOUT_S
    writes: bool = False


# The kb verbs a sandboxed run's broker runs for it, by their command path below ``kb``: the reads, the graph
# walks, the privacy checks, the KB's own checks (``lint``, ``check-fact-check``), the hooks' ``label`` and ``edit``
# (spec §5.4). Never one that writes outside the vault or reads a file a
# request names (``export``, ``share``, ``unshare``, ``install-hook``); those, and every verb not listed, run in the
# run's process as before.
ALLOWED: dict[tuple[str, ...], Verb] = {
    **{
        (v,): Verb()
        for v in (
            "backlinks",
            "check-query",
            "classify",
            "delta",
            "entity",
            "files",
            "link-gaps",
            "name-lookup",
            "neighbors",
            "path",
            "paths",
            "policy",
            "query",
            "read",
            "related",
            "resolve",
            "search",
            "stat",
            "stats",
            "structure",
            "traverse",
            "undone",
            "validate",
            "via",
        )
    },
    ("check-fact-check",): Verb(refused=("data_dir", "context"), timeout=CHECK_TIMEOUT_S),
    ("label",): Verb(),
    ("lint",): Verb(pinned=(("lossless_rev", "HEAD"),), timeout=CHECK_TIMEOUT_S),
    ("check-outbound",): Verb(stdin=_file_on_stdin, file=True),
    ("edit",): Verb(stdin=_ops_on_stdin, writes=True),
    ("rename",): Verb(pinned=(("yes", False),)),  # a run only ever previews these two (scout.kb.rename)
    ("merge",): Verb(pinned=(("yes", False),)),
    ("git", "head"): Verb(),
    ("git", "status"): Verb(),
    ("git", "diff"): Verb(),
    ("git", "show"): Verb(),
}


class Refused(Exception):
    """The broker answered a hook's question (:func:`ask`) with a failure."""


class NotHandedOver(Exception):
    """The call can't be sent as it was given (an argument this module can't spell back)."""


def served(env: Mapping[str, str]) -> bool:
    """Whether this ``scoutctl kb`` call is one a run's broker runs (:func:`command_env` set :data:`ENV_RUN`)."""
    return bool(env.get(ENV_RUN))


def wanted(env: Mapping[str, str]) -> bool:
    """Whether this ``scoutctl kb`` call is a sandboxed run's, with a broker to ask."""
    if not env.get(sandbox.ENV_SOCKET):  # every kb call asks: outside a run, the broker's module isn't loaded
        return False
    from scout.sandbox import broker

    return broker._sandboxed()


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


def argv_of(ctx: Any, *, leave_out: Collection[str] = ()) -> tuple[tuple[str, ...], list[str]]:
    """The command path below ``kb`` and an argv that gives the command what ``ctx`` was given on its command line.

    Options come first, then ``--`` and the positional arguments, so a value that starts with ``-`` stays one. A
    parameter that was left at its default isn't spelled, nor is one named in ``leave_out``. ``NotHandedOver`` for a
    form this can't spell."""
    from typer._click.core import ParameterSource  # typer vendors click (pinned below 0.29 in pyproject)
    from typer.core import TyperArgument, TyperOption

    path = path_of(ctx)
    if path is None:
        raise NotHandedOver("not a kb command")
    opts: list[str] = []
    positional: list[str] = []
    for param in ctx.command.params:
        name = param.name
        if name is None or name in leave_out or ctx.get_parameter_source(name) is not ParameterSource.COMMANDLINE:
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
    """The refused parameters the request's argv sets (:data:`_REFUSED_PARAMS` and the verb's own), read by the
    command's own parser (an option may take ``--`` as its value, so a scan for the words alone can be led astray), or
    None when the parser refuses the argv."""
    from typer.main import get_command

    from scout.cli import app

    cmd: Any = get_command(app)
    try:
        for word in ("kb", *path):
            cmd = cmd.commands[word]
        ctx = cmd.make_context("kb", list(argv), resilient_parsing=True)
    except Exception:  # noqa: BLE001 - any parse failure refuses the request
        return None
    verb = ALLOWED[tuple(path)]
    named = [n for n in (*_REFUSED_PARAMS, *verb.refused) if ctx.params.get(n) is not None]
    return named + [n for n, only in verb.pinned if ctx.params.get(n) not in (None, only)]


def _refusal(path: Any, argv: Any, stdin: Any) -> str | None:
    """Why the broker won't run this kb request, or None."""
    if not isinstance(path, list) or not all(isinstance(w, str) for w in path) or tuple(path) not in ALLOWED:
        return "not a kb verb the broker runs"
    if not isinstance(argv, list) or len(argv) > MAX_ARGS:
        return "bad arguments"
    for a in argv:
        if not isinstance(a, str) or len(a) > MAX_ARG_CHARS or "\0" in a:
            return "bad arguments"
    for a in _options(argv):
        if a.split("=", 1)[0] in REFUSED_OPTIONS:
            return f"{a.split('=', 1)[0]} is refused: a run's kb calls read its own vault"
    named = _named_options(path, argv)
    if named is None:
        return "bad arguments"
    if named:
        only = dict(ALLOWED[tuple(path)].pinned).get(named[0])
        why = f"in a run it can only be {only}" if only else "a run's kb calls read its own vault"
        return f"--{named[0].replace('_', '-')} is refused: {why}"
    if stdin is not None and (not isinstance(stdin, str) or len(stdin.encode()) > MAX_STDIN_BYTES):
        return "bad stdin"
    verb = ALLOWED[tuple(path)]
    if stdin is not None and not verb.stdin(argv):
        return "this verb reads no stdin"
    if verb.file and (stdin is None or not _file_on_stdin(argv)):
        return "its file comes as stdin, never as a path"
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


def asks_label(req: Mapping[str, Any]) -> bool:
    """Whether ``req`` is a hook's question (:mod:`scout.kb.hook_labels`)."""
    return req.get("path") == ["label"]


def verb_name(path: Any) -> str:
    """``kb <verb>`` for a request's path, for the broker's messages; ``kb`` when the path isn't one."""
    ok = isinstance(path, list) and 0 < len(path) <= 2 and all(isinstance(p, str) and p.isprintable() for p in path)
    return " ".join(["kb", *path])[:60] if ok else "kb"


def run_verb(
    vault: Path,
    env: Mapping[str, str],
    req: Mapping[str, Any],
    run_id: str | None,
    *,
    profile: Path | None,
    timeout: float | None = None,
    gone: Callable[[], bool] | None = None,
) -> Result:
    """Run the request's kb verb as ``scoutctl kb`` would, inside the sandbox ``profile`` (the run's own tightened
    profile, :data:`scout.sandbox.broker.KB_PROFILE`), so it reads nothing the run couldn't but what the note-read
    rules added after that profile deny. A missing profile, or no sandbox to run it in, refuses the call. ``None``
    runs it bare: only for tests on a vault of fixtures, never what the broker passes. ``gone``: whether nobody waits
    for the answer any more (the caller was killed, or the run is over): the command is stopped, unless it writes."""
    path, argv, stdin = req.get("path"), req.get("argv"), req.get("stdin")
    why = _refusal(path, argv, stdin)
    if why is not None:
        return Result(2, stderr=f"{verb_name(path)} refused by the run broker: {why}\n".encode())
    assert isinstance(path, list) and isinstance(argv, list)
    verb = ALLOWED[tuple(path)]
    timeout = verb.timeout if timeout is None else timeout
    from scout._spawn import python_module_argv

    cmd = python_module_argv("scout", "kb", *path, *argv)  # -P: the vault, its cwd, is never on sys.path
    if profile is not None:
        try:
            if not profile.is_file():
                raise backend.SandboxUnavailable(f"no profile at {profile.name}")
            cmd = backend.for_profile(profile.read_text(encoding="utf-8")).wrap_file(str(profile), cmd)
        except (backend.SandboxUnavailable, OSError, UnicodeDecodeError) as e:
            why = f"{verb_name(path)} refused by the run broker: it can't run it in the run's sandbox ({e})\n"
            return Result(2, stderr=why.encode())
    with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        if isinstance(stdin, str):  # a file, as the outputs are: no pipe to keep filling while the command runs
            given.write(stdin.encode())
            given.seek(0)
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=vault,
                env=command_env(env, vault, run_id),
                stdin=given if isinstance(stdin, str) else subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                start_new_session=True,  # its own process group: a timeout kills git children too
            )
        except OSError as e:
            return Result(1, stderr=f"kb {' '.join(path)}: the broker couldn't run it ({e.strerror or e})\n".encode())
        try:
            if not _finished(proc, timeout, None if verb.writes else gone):
                _kill_group(proc)
                return Result(1, stderr=f"kb {' '.join(path)}: stopped, nobody waits for its answer\n".encode())
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            why = f"kb {' '.join(path)}: NOT FINISHED, stopped after {timeout:.0f} s. It has no result, good or bad.\n"
            return Result(1, stderr=why.encode())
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


def _finished(proc: subprocess.Popen[bytes], timeout: float, gone: Callable[[], bool] | None) -> bool:
    """Wait for ``proc``: True once it has ended, False when ``gone`` says to stop it. Raises
    :class:`subprocess.TimeoutExpired` after ``timeout`` seconds."""
    end = time.monotonic() + timeout
    while True:
        left = max(end - time.monotonic(), 0.0)
        try:
            proc.wait(timeout=left if gone is None else min(left, GONE_POLL_S))
            return True
        except subprocess.TimeoutExpired:
            if gone is None or time.monotonic() >= end:
                raise
            if gone():
                return False


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()
    proc.wait()


def _read_file_arg(argv: list[str]) -> tuple[list[str], bytes | str]:
    """A file verb's argv with its file argument replaced by :data:`STDIN`, and the file's bytes (read here, in the
    run's process, as the verb would have read it), or why it can't be read. The verb's error for an unreadable file
    is the same: its content is never echoed."""
    if "--" not in argv or len(argv) != argv.index("--") + 2:
        return argv, "takes one file"
    name = argv[-1]
    if name == STDIN:
        data = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
    else:
        try:
            with open(name, "rb") as fh:
                data = fh.read(MAX_STDIN_BYTES + 1)
        except OSError as e:
            return argv, f"can't read {name}: {e.strerror or type(e).__name__}"
    return [*argv[:-1], STDIN], data


def ask(env: Mapping[str, str], path: tuple[str, ...], argv: Sequence[str], *, timeout: float) -> bytes:
    """A hook's own question to the run's broker: the verb's output, whole within ``timeout`` seconds.
    :class:`scout.sandbox.broker.Unreachable` with no answer, :class:`Refused` when the verb failed."""
    from scout.sandbox import broker

    req = {"v": broker.PROTOCOL, "verb": "kb", "path": list(path), "argv": list(argv), "stdin": None}
    reply = broker.call(env.get(broker.ENV_SOCKET, ""), req, timeout=timeout, cap=MAX_REPLY_BYTES, total=True)
    if reply.exit != 0:
        raise Refused(f"exit {reply.exit}")
    return reply.out_bytes or b""


def hand_over(env: Mapping[str, str] | None = None, ctx: Any = None, *, leave_out: Collection[str] = ()) -> int | None:
    """In-session: send this kb call to the run's broker and print its reply. Its exit code, or None when the call
    isn't one the broker runs (not a sandboxed run with a broker, or a verb not in :data:`ALLOWED`). ``leave_out``:
    parameters that say what the broker holds fixed anyway, so they aren't sent."""
    env = os.environ if env is None else env
    if not wanted(env):
        return None
    from scout.sandbox import broker

    if ctx is None:
        from typer._click.globals import get_current_context

        ctx = get_current_context()
    verb = ALLOWED.get(path_of(ctx) or ())
    if verb is None:
        return None
    try:
        path, argv = argv_of(ctx, leave_out=leave_out)
    except NotHandedOver as e:  # never run here instead: the broker runs this verb
        print(f"kb: this call can't go through the run broker ({e})", file=sys.stderr)
        return 1
    if verb.file:
        argv, data = _read_file_arg(argv)
        if isinstance(data, str):
            print(f"kb {' '.join(path)}: {data}", file=sys.stderr)
            return 2
    elif verb.stdin(argv):
        data = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
    else:
        data = None
    if data is not None and len(data) > MAX_STDIN_BYTES:
        print(f"kb {' '.join(path)}: input over the {MAX_STDIN_BYTES} bytes a broker takes", file=sys.stderr)
        return 2
    try:
        stdin = None if data is None else data.decode("utf-8")
    except UnicodeDecodeError:
        # Refused rather than replaced: `edit --ops -` would write U+FFFD into the note.
        print(f"kb {' '.join(path)}: its input isn't UTF-8 text", file=sys.stderr)
        return 2
    req = {"v": broker.PROTOCOL, "verb": "kb", "path": list(path), "argv": argv, "stdin": stdin}
    try:
        wait = verb.timeout + CLIENT_SLACK_S
        reply = broker.call(env.get(broker.ENV_SOCKET, ""), req, timeout=wait, cap=MAX_REPLY_BYTES)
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
