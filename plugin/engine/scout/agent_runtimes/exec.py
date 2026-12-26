"""``scoutctl agent-runtime exec``: start a run's CLI in this process's place (spec 2026-11-13 §8.2).

The retry wrapper (``claude-with-retry.sh``) runs ``scoutctl agent-runtime exec …``
where it ran ``claude …``, inside the same write sandbox. This builds the adapter's
argv and ``execve``s it, so the wrapper's child *is* the CLI, with the argv,
environment, working directory and file descriptors it had before. The flag names are
the wrapper's on purpose: it reads ``--name`` and ``--max-budget-usd`` and rewrites
the cap for a retry (#561), and the rewritten text reaches the CLI unchanged.

Two things Python changes about its own process are put back before the exec:
SIGPIPE and SIGXFSZ, which CPython ignores at startup and an exec would pass on.

**The run timeout** (``scout.agent_runtimes.limits``). With none (Claude Code's
default) the exec is the whole story. With one, this process stays as the CLI's
parent: it starts the CLI in its own process group, forwards SIGTERM, SIGINT and
SIGHUP to it, and once the run has used the timeout in *awake* time (since the
runner's ``SCOUT_RUN_AWAKE_STARTED``, so retries share one budget and a sleeping Mac
spends none of it) stops the group and exits 124.

**The session-start watch** (2026-12-01). A CLI that hangs before it starts a session
(Claude Code waiting on its organization's settings, a wedged start-up) holds the slot
until something else ends it, and the retry wrapper never gets a second attempt in the
run's window. For a runtime whose adapter can tell (``session_started``; Claude Code's
looks for a transcript written since the attempt began), this process stays as the
parent and watches each attempt for ``SCOUT_SESSION_START_TIMEOUT_S`` of awake time
(default 300; ``0`` or ``off`` for none; ``budget.per_runtime.<id>.session_start_seconds``
in scout-config.yaml may turn it off or lengthen it).

**It records; it does not stop** (review of #875). Whether "no transcript yet" proves "no
session" on every host hasn't been measured, and stopping a working session is far worse
than a lost slot. So by default the watch only writes to the run's log: when the first
transcript appeared (``=== Scout session start: …``), or that the attempt would have been
stopped (``=== Scout session start watch: … would have stopped …``), and then, for a
while, whether a session started late after all. ``run-outcome.sh`` copies both into the
run's ledger row. The stop itself (exit 75 and ``=== Scout session start timeout: …``,
which the wrapper retries) happens only with ``SCOUT_SESSION_START_ACTION=stop`` in the
runner's environment *and* a retry wrapper that says it retries exit 75
(``SCOUT_START_TIMEOUT_RETRIED=1``), so an engine newer than the vault's scripts never
ends an attempt the wrapper would then call "not classified as transient". The watch is
per attempt; the run timeout above still spans all of them. It stands down whenever it
can't tell: no transcript folder for the vault yet, an adapter without the method, an
unreadable folder, or a new transcript under another folder (the vault's path may be
spelled differently from the CLI's folder name).
"""

from __future__ import annotations

import fnmatch
import math
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import IO

from scout import run_id, run_steps
from scout.agent_runtimes import awake, limits, local_endpoint, registry, run_events, run_home
from scout.agent_runtimes.base import ANTHROPIC_ENV, NON_ANTHROPIC_ENV_ALLOW, AgentRuntime, Launch, RunRequest
from scout.errors import ConfigError

TIMEOUT_EXIT = 124
KILL_GRACE_S = 10.0
# An attempt that started no session in time: EX_TEMPFAIL, since a later attempt may well start one.
START_TIMEOUT_EXIT = 75
START_TIMEOUT_ENV = "SCOUT_SESSION_START_TIMEOUT_S"
DEFAULT_START_TIMEOUT_S = limits.SESSION_START_DEFAULT_S
START_CONFIG_KEY = limits.SESSION_START_KEY
# "stop" turns the stop on; anything else, or a wrapper that doesn't retry exit 75, records only.
START_ACTION_ENV = "SCOUT_SESSION_START_ACTION"
# claude-with-retry.sh sets this to 1 when it retries exit 75 with the banner below.
START_RETRIED_ENV = "SCOUT_START_TIMEOUT_RETRIED"
# The stop's banner. scout.run_failure.START_TIMEOUT_PATTERN matches its opening words at the start of a line, with
# exit 75.
START_TIMEOUT_BANNER = "=== Scout session start timeout: "
# The record-only lines; run-outcome.sh reads both into the ledger row.
START_WATCH_BANNER = "=== Scout session start watch: "
START_SEEN_BANNER = "=== Scout session start: "
# After a record-only "would have stopped", how many waits in all the watch goes on looking for a late start.
LATE_WATCH_FACTOR = 3
# Written just before a CLI other than Claude Code's own starts, so after every refusal of ours. scout-lock.sh's
# scout_session_refused counts a run as refused only when the log has no such line.
AGENT_START_BANNER = "=== Scout agent start: "
# How far before the launch a transcript's mtime may be and still count as this attempt's (clock granularity).
START_SLACK_S = 2.0

# Whether a session has started since the epoch given: True, False, or None when it can't be told.
StartProbe = Callable[[float], "bool | None"]


def build_request(
    *,
    vault: Path,
    model: str,
    budget_cap: str | None,
    run_name: str,
    prompt: str,
    binary: Path | None,
    env: Mapping[str, str],
    timeout_s: int | None = None,
) -> RunRequest:
    return RunRequest(
        vault=vault,
        mode=env.get("SCOUT_MODE", ""),
        run_name=run_name,
        prompt=prompt,
        model=model,
        budget_cap=budget_cap,
        reader=env.get("SCOUT_READER", ""),
        binary=binary,
        timeout_s=timeout_s,
        home=Path(env[run_home.ENV]) if env.get(run_home.ENV) else None,
    )


def is_claude_binary(path: Path) -> bool:
    """Whether ``path`` names the claude CLI: ``…/claude`` or a ``claude-…`` stand-in (the eval harness's
    ``claude-shim``), or one of its installed versions (``…/claude/versions/<version>``, where the native
    installer's ``~/.local/bin/claude`` points). Never another runtime's CLI (``agy``, ``codex``, ``gemini``)."""
    p = Path(path)
    if p.name == "claude" or p.name.startswith("claude-"):
        return True
    return p.parent.name == "versions" and p.parent.parent.name == "claude"


def is_anthropic(runtime: AgentRuntime) -> bool:
    """Whether the runtime is Anthropic's, by its registered id (``registry.ANTHROPIC_RUNTIMES``), never by the
    adapter's own ``provider`` (review of #806: an adapter saying "anthropic" mustn't keep the Claude token)."""
    return runtime.id in registry.ANTHROPIC_RUNTIMES


def is_local(runtime: AgentRuntime) -> bool:
    """Whether the runtime's model runs on this machine, by its registered id (``registry.LOCAL_RUNTIMES``)."""
    return runtime.id in registry.LOCAL_RUNTIMES


# What a local runtime gets of the runner's environment: what another vendor's CLI gets, and the few names a Claude
# Code session on this machine needs besides (its settings and sessions folder, ssh for git, the git brokers' switch).
# Everything else is left out, so a variable that names a model, an endpoint or a credential, known today or not,
# never reaches the session. Its adapter's ``Launch.env`` sets the ones it needs.
LOCAL_ENV_ALLOW: tuple[str, ...] = (
    *NON_ANTHROPIC_ENV_ALLOW,
    "CLAUDE_CONFIG_DIR",
    "GIT_OPTIONAL_LOCKS",
    "SSH_AUTH_SOCK",
)


def _matches(name: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pat) for pat in patterns)


def _model_of(launch: Launch) -> str:
    """The value of the argv's ``--model`` ("" when it has none, which no check accepts)."""
    argv = launch.argv
    return argv[argv.index("--model") + 1] if "--model" in argv[:-1] else ""


def launch_env(runtime: AgentRuntime, launch: Launch, base: Mapping[str, str]) -> dict[str, str]:
    """The CLI's environment (#652 S5, review of #806).

    Claude Code's is the runner's, minus the adapter's ``env_unset``, plus its ``env``, as before. Any other
    runtime gets only :data:`base.NON_ANTHROPIC_ENV_ALLOW` of the runner's, minus its ``env_unset``, plus its
    ``env`` minus every :data:`base.ANTHROPIC_ENV` name: no adapter can hand it the Claude token.

    A local runtime (spec 2026-12-12) gets only :data:`LOCAL_ENV_ALLOW` of the runner's, minus its ``env_unset``,
    plus its ``env``. The result must send the session to loopback, to the run's one model, with the dummy key
    (``local_endpoint.check_session_env``), else ``ConfigError``: nothing starts.
    """
    if is_anthropic(runtime):
        env = {k: v for k, v in base.items() if not _matches(k, launch.env_unset)}
        env.update(launch.env)
        return env
    if is_local(runtime):
        env = {k: v for k, v in base.items() if _matches(k, LOCAL_ENV_ALLOW) and not _matches(k, launch.env_unset)}
        env.update(launch.env)
        try:
            local_endpoint.check_session_env(env, _model_of(launch))
        except ValueError as e:
            raise ConfigError(f"{runtime.display_name}'s session isn't held to this machine: {e}") from e
        return env
    env = {k: v for k, v in base.items() if _matches(k, NON_ANTHROPIC_ENV_ALLOW) and not _matches(k, launch.env_unset)}
    env.update({k: v for k, v in launch.env.items() if not _matches(k, ANTHROPIC_ENV)})
    return env


def _restore_signals() -> None:
    for name in ("SIGPIPE", "SIGXFSZ"):
        sig = getattr(signal, name, None)
        if sig is not None:
            signal.signal(sig, signal.SIG_DFL)


def exec_launch(launch: Launch, env: Mapping[str, str]) -> None:
    """Replace this process with the CLI. Only returns by raising (OSError when it can't start)."""
    if launch.cwd is not None:
        os.chdir(launch.cwd)
    _restore_signals()
    sys.stdout.flush()
    sys.stderr.flush()
    argv = list(launch.argv)
    if os.sep in argv[0]:
        os.execve(argv[0], argv, dict(env))
    os.execvpe(argv[0], argv, dict(env))


POLL_S = 5.0


def spent_s(
    env: Mapping[str, str],
    *,
    awake_now: Callable[[], tuple[str, int]] = awake.now,
    wall_now: Callable[[], float] = time.time,
) -> int:
    """Seconds of the run's time budget already used: awake time since ``SCOUT_RUN_AWAKE_STARTED`` (Jordan's
    option A, 2026-11-16: time asleep doesn't count), else wall time since ``SCOUT_RUN_STARTED`` (an older
    runner), else 0. Retries share the run's budget because both are the runner's, taken once."""
    awake_spent = awake.elapsed(env.get("SCOUT_RUN_AWAKE_STARTED"), now_fn=awake_now, wall_fn=wall_now)
    if awake_spent is not None:
        return awake_spent
    raw = env.get("SCOUT_RUN_STARTED", "")
    return max(0, int(wall_now()) - int(raw)) if raw.isdigit() else 0


def start_timeout_from(env: Mapping[str, str], config_value: object = None) -> int | None:
    """The session-start wait in seconds, or None for no watch.

    The runner's ``SCOUT_SESSION_START_TIMEOUT_S`` first (``0`` / ``off``, or a whole number of seconds). Else
    scout-config.yaml's ``budget.per_runtime.<id>.session_start_seconds``, which a run can write: it may turn
    the watch off or lengthen it, never shorten it. Else the default.
    """
    raw = env.get(START_TIMEOUT_ENV, "").strip().lower()
    if raw == "off":
        return None
    if raw.isascii() and raw.isdigit():
        # Any spelling of zero (``0``, ``00``) is off, never a zero-length wait (review of #875).
        return int(raw) or None
    seconds, _note = limits.session_start_config(config_value)
    if seconds == "off":
        return None
    if isinstance(seconds, int) and seconds > DEFAULT_START_TIMEOUT_S:
        return seconds
    return DEFAULT_START_TIMEOUT_S


def stops_unstarted(env: Mapping[str, str]) -> bool:
    """Whether an attempt that starts no session is stopped (True) or only recorded: the runner asked for the
    stop, and the retry wrapper said it retries the exit code."""
    return env.get(START_ACTION_ENV, "").strip().lower() == "stop" and env.get(START_RETRIED_ENV) == "1"


def _config_start(vault: Path, runtime_id: str) -> object:
    try:
        return limits._block(vault, runtime_id).get(START_CONFIG_KEY)  # noqa: SLF001 - the same config block
    except Exception:  # noqa: BLE001 - an unreadable config means the default
        return None


def start_probe(runtime: AgentRuntime, vault: Path) -> StartProbe | None:
    """The adapter's "has a session started since …" check for *vault*, or None when it has none or can't
    tell right now (then nothing is watched)."""
    method = getattr(runtime, "session_started", None)
    if method is None:
        return None

    def probe(since: float) -> bool | None:
        try:
            answer = method(vault, since)
        except Exception:  # noqa: BLE001 - a probe that can't run proves nothing
            return None
        return answer if isinstance(answer, bool) else None

    return probe if probe(time.time()) is not None else None


def _stop_group(pid: int, wait: Callable[[float], object], grace_s: float) -> None:
    """SIGTERM the CLI's process group, then SIGKILL it after ``grace_s``."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            return
        try:
            wait(grace_s)
            return
        except subprocess.TimeoutExpired:
            continue


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


# How long to wait for the copy of the CLI's output to finish once the CLI has ended. Only a process that left the
# CLI's group with the pipe still open keeps it going this long; the run doesn't wait on that.
TEE_JOIN_S = 10.0
# A line longer than this is copied in pieces (the bytes are the same; only memory is bounded).
TEE_LINE_BYTES = 1024 * 1024


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


def _tee(pipe: IO[bytes], out_fd: int, events_fd: int | None) -> None:
    """Copy the CLI's stdout to ``out_fd`` (fd 1, the run log the CLI would have written) and to the events file.

    A failed write to either stops that copy, never the draining: a full disk must not block the CLI on a full pipe.
    """
    try:
        for line in iter(lambda: pipe.readline(TEE_LINE_BYTES), b""):
            if out_fd >= 0:
                try:
                    _write_all(out_fd, line)
                except OSError:
                    out_fd = -1
            if events_fd is not None:
                try:
                    _write_all(events_fd, line)
                except OSError:
                    os.close(events_fd)
                    events_fd = None
    finally:
        if events_fd is not None:
            os.close(events_fd)
        pipe.close()


def _open_events(path: Path | None) -> int | None:
    if path is None:
        return None
    try:
        return run_events.open_for_append(path)
    except OSError as exc:
        _say(
            f"=== Scout run events: can't write {path.name} ({exc.strerror or exc}) — this run's usage goes "
            "unrecorded ==="
        )
        return None


def run_with_timeout(
    launch: Launch,
    env: Mapping[str, str],
    *,
    timeout_s: int | None,
    runtime_name: str,
    grace_s: float = KILL_GRACE_S,
    awake_now: Callable[[], tuple[str, int]] = awake.now,
    wall_now: Callable[[], float] = time.time,
    poll_s: float = POLL_S,
    start_timeout_s: int | None = None,
    session_started: StartProbe | None = None,
    stop_unstarted: bool = False,
    events_to: Path | None = None,
    on_start: Callable[[int], object] | None = None,
) -> int:
    """Run the CLI as a child, stopping it once the run has used ``timeout_s`` of awake time (exit 124).

    ``on_start`` gets the CLI's PID, which is its process group's too, as soon as it runs.

    With ``events_to`` the CLI's stdout also goes, line by line, to that file (``run_events``, plan 2F.1), appended
    to, as well as to this process's stdout.

    With ``start_timeout_s`` and ``session_started`` it also watches this attempt's start (the module
    docstring): it logs when a session started, or that none had after the wait, and only with
    ``stop_unstarted`` stops such an attempt (exit 75). Either limit may be None.

    The budget is re-read from the awake clock every ``poll_s`` (never from ``wait``'s own timer), so a
    host that sleeps mid-run neither spends the budget asleep nor overshoots it on wake.
    """
    minutes = (timeout_s or 0) // 60

    def remaining() -> float:
        if timeout_s is None:
            return math.inf
        return timeout_s - spent_s(env, awake_now=awake_now, wall_now=wall_now)

    if remaining() <= 0:
        _say(f"=== Scout run timeout: {minutes} min already spent, not starting {runtime_name} ===")
        return TIMEOUT_EXIT

    # Handlers go in before the child starts, so no signal falls between the two; one that arrives
    # before the child exists is passed on as soon as it does.
    child: list[int] = []
    pending: list[int] = []

    def forward(signum: int, _frame: object) -> None:
        if not child:
            pending.append(signum)
            return
        try:
            os.killpg(child[0], signum)
        except ProcessLookupError:
            pass

    # A signal this process was started ignoring (nohup's SIGHUP) stays ignored, here and in the CLI, which
    # inherits that: forwarding it would end a run its starter asked to survive it (review of #875).
    forwarded = [s for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP) if signal.getsignal(s) != signal.SIG_IGN]
    previous = {sig: signal.signal(sig, forward) for sig in forwarded}
    events_fd = _open_events(events_to)
    tee: threading.Thread | None = None
    try:
        try:
            if events_fd is not None:
                sys.stdout.flush()
            proc = subprocess.Popen(  # noqa: S603 - the adapter's argv
                list(launch.argv),
                env=dict(env),
                cwd=launch.cwd,
                stdin=subprocess.PIPE if launch.stdin is not None else None,
                stdout=subprocess.PIPE if events_fd is not None else None,
                start_new_session=True,
                restore_signals=True,
            )
        except BaseException:
            if events_fd is not None:
                os.close(events_fd)
            raise
        child.append(proc.pid)
        if on_start is not None:
            on_start(proc.pid)
        if events_fd is not None and proc.stdout is not None:
            tee = threading.Thread(target=_tee, args=(proc.stdout, 1, events_fd), daemon=True)
            tee.start()
        for signum in pending:
            forward(signum, None)
        if launch.stdin is not None and proc.stdin is not None:
            try:
                proc.stdin.write(launch.stdin.encode("utf-8"))
                proc.stdin.close()
            except BrokenPipeError:
                pass
        # The start watch is this attempt's own, on the awake clock; the transcript check behind it compares
        # file times, so that one is wall time, from just before the launch. "watching" until the wait is
        # over, "late" after a record-only "would have stopped", "" once there is nothing more to learn.
        watch = "watching" if start_timeout_s is not None and session_started is not None else ""
        wait_for = start_timeout_s or 0
        began_awake = awake_now()[1]
        began_wall = wall_now() - START_SLACK_S
        never_started = False
        while True:
            left = remaining()
            if left <= 0:
                break
            wait_s = min(left, poll_s)
            if watch and session_started is not None:
                waited = awake_now()[1] - began_awake
                answer = session_started(began_wall)
                if answer is True:
                    late = ", after the wait" if watch == "late" else ""
                    _say(
                        f"{START_SEEN_BANNER}{runtime_name} wrote a transcript within {waited} s of awake "
                        f"time{late} ==="
                    )
                    watch = ""
                elif watch == "watching" and waited >= wait_for:
                    if answer is None:
                        _say(
                            f"{START_WATCH_BANNER}can't tell whether {runtime_name} started a session in "
                            f"{wait_for} s of awake time (a transcript folder couldn't be read, or another "
                            f"folder got a new transcript) — not watching this attempt ==="
                        )
                        watch = ""
                    elif stop_unstarted:
                        never_started = True
                        break
                    else:
                        _say(
                            f"{START_WATCH_BANNER}{runtime_name} started no session in {wait_for} s of awake "
                            f"time — would have stopped this attempt (record-only; {START_ACTION_ENV}=stop "
                            f"turns the stop on) ==="
                        )
                        watch = "late"
                elif watch == "late" and waited >= wait_for * LATE_WATCH_FACTOR:
                    watch = ""
                elif watch == "watching":
                    wait_s = min(wait_s, wait_for - waited)
            try:
                if not watch and timeout_s is None:
                    # Nothing left to watch: block until the CLI ends, with no polling (its CPU would read
                    # as the session's progress to a lock waiter's sampler).
                    code = proc.wait()
                else:
                    code = proc.wait(timeout=max(wait_s, 0.05))
            except subprocess.TimeoutExpired:
                continue
            return 128 - code if code < 0 else code
        if never_started:
            _say(
                f"{START_TIMEOUT_BANNER}{runtime_name} started no session in {wait_for} s of awake time "
                f"({START_TIMEOUT_ENV}) — stopping this attempt ==="
            )
        else:
            _say(
                f"=== Scout run timeout: {runtime_name} ran past {minutes} min of awake time "
                f"(budget.per_runtime.<id>.run_timeout_minutes) — stopping it ==="
            )
        _stop_group(proc.pid, lambda s: proc.wait(timeout=s), grace_s)
        return START_TIMEOUT_EXIT if never_started else TIMEOUT_EXIT
    finally:
        if tee is not None:
            tee.join(TEE_JOIN_S)
        # This process usually exits next; put the handlers back anyway (an in-process caller, a test).
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _record_group(vault: Path) -> Callable[[int], None]:
    """Records the CLI's process group in the run's events. The CLI leads its own (``start_new_session``), so it can
    outlive a runner killed with its whole group: :mod:`scout.lost_runs` must not call that run dead yet."""

    def record(pgid: int) -> None:
        if os.environ.get(run_id.ENV):
            at = run_steps.now_ms()
            run_steps.emit(vault, run_steps.EVENT_START, run_steps.SESSION_GROUP, at, pgid=pgid)
            run_steps.emit(
                vault, run_steps.EVENT_END, run_steps.SESSION_GROUP, at, status="ok", duration_ms=0, pgid=pgid
            )

    return record


def run(
    runtime: AgentRuntime,
    req: RunRequest,
    *,
    env: Mapping[str, str] | None = None,
    execute: bool = True,
) -> Sequence[str] | int:
    """Exec the run (no run timeout, no session-start wait and no events file to keep), or run it as the CLI's
    parent and return its exit code.

    ``execute=False`` returns the argv instead (``--print-argv``, tests).
    """
    launch = runtime.headless_argv(req)
    base_env = os.environ if env is None else env
    full_env = launch_env(runtime, launch, base_env)
    if not execute:
        return launch.argv
    # The watch is the runner's to set, so it is read from the runner's environment, not the CLI's.
    start_s = start_timeout_from(base_env, _config_start(req.vault, runtime.id))
    stop = stops_unstarted(base_env)
    probe = start_probe(runtime, req.vault) if start_s is not None else None
    # A runtime that isn't Claude Code has no Stop hook to count its usage: its stream of events is kept instead
    # (plan 2F.1), so this process stays the CLI's parent to copy it.
    # getattr: an adapter written before 2F has no keeps_events, and keeps none (#909 review).
    keeps = bool(getattr(runtime, "keeps_events", False)) and not is_anthropic(runtime)
    events_to = run_events.events_path(req.vault, req.run_name) if keeps else None
    if not is_anthropic(runtime):
        _say(f"{AGENT_START_BANNER}{runtime.display_name} ===")
    if probe is None:
        if req.timeout_s is None and events_to is None:
            exec_launch(launch, full_env)
            raise AssertionError("unreachable: exec returned")  # pragma: no cover
        return run_with_timeout(
            launch,
            full_env,
            timeout_s=req.timeout_s,
            runtime_name=runtime.display_name,
            events_to=events_to,
            on_start=_record_group(req.vault),
        )
    return run_with_timeout(
        launch,
        full_env,
        timeout_s=req.timeout_s,
        runtime_name=runtime.display_name,
        start_timeout_s=start_s,
        session_started=probe,
        stop_unstarted=stop,
        events_to=events_to,
        on_start=_record_group(req.vault),
    )


__all__ = [
    "AGENT_START_BANNER",
    "DEFAULT_START_TIMEOUT_S",
    "KILL_GRACE_S",
    "LOCAL_ENV_ALLOW",
    "START_ACTION_ENV",
    "START_CONFIG_KEY",
    "START_RETRIED_ENV",
    "START_SEEN_BANNER",
    "START_TIMEOUT_BANNER",
    "START_TIMEOUT_ENV",
    "START_WATCH_BANNER",
    "START_TIMEOUT_EXIT",
    "TEE_JOIN_S",
    "TIMEOUT_EXIT",
    "start_probe",
    "start_timeout_from",
    "stops_unstarted",
    "build_request",
    "spent_s",
    "exec_launch",
    "is_anthropic",
    "is_local",
    "is_claude_binary",
    "launch_env",
    "run",
    "run_with_timeout",
]
