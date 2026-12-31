"""Refresh the interactive Claude login before a scheduled run, outside the write sandbox.

A scheduled run that signs in with the owner's interactive Claude login runs inside Scout's
write sandbox, which can't write Claude Code's refresh lock or the Keychain. When the login's
short-lived access token is due, the run can't refresh it and dies within seconds on "couldn't
verify your sign-in with Anthropic yet … still being refreshed" (failure_class ``auth_race``).

This is the stopgap the run-login design calls R3 (spec 2026-12-08-run-login-connectors §6.2):
``claude-with-retry.sh`` calls ``scoutctl auth refresh-login`` unsandboxed, just before the run,
and that makes one minimal ``claude -p`` call (the cheapest model, no tools, no MCP servers, no
user settings, no session saved) with the account's own HOME and config folder. Claude Code
refreshes the access token if it needs to and saves it, so the run starts with a fresh one.
``scoutctl auth prepare-run`` (same spec, §6.1) is meant to absorb this once Phase 0 has measured
whether a non-model command (R1) or a narrow sandbox carve-out (R2) can do it instead.

It never blocks a run: every outcome is one line for the run log, and the wrapper starts the run
whatever it says. It never reads, prints or logs a credential: the CLI's output is only matched
against known patterns, and nothing of it is passed on. It touches neither the refresh lock nor
the Keychain itself; only the CLI does.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import IO, Any

from scout import claude_auth

SCHEMA_VERSION = 1
DEFAULT_TIMEOUT_SECONDS = 60.0
DISABLE_VAR = "SCOUT_PRERUN_REFRESH"  # "0" turns the refresh off (read by the wrapper too)
_KILL_GRACE_SECONDS = 3.0

# How long a refresh waits for one that is already running, out of its own timeout.
LOCK_WAIT_SECONDS = 20.0
_LOCK_POLL_SECONDS = 0.2
# How long the lock may be held with no live refresh's mark in it before a refresh goes ahead without it.
_UNMARKED_WAIT_SECONDS = 1.0
# How far ahead a mark can end. A longer refresh (its timeout is the owner's to set) is covered up to here only.
_LONGEST_MARK_SECONDS = 600.0


@dataclass(frozen=True)
class RefreshResult:
    """``outcome``: ok | rejected | failed | timed_out | skipped. ``reason`` is a short code, never CLI output.

    ``rejected`` means the CLI said the login itself is gone or expired (its auth-failure line, or
    a 401): the signal for choosing a token instead. ``failed`` is everything else (network, the race, any 403, a
    missing CLI, another refresh still running, another error), which a later run may well not meet.
    """

    outcome: str
    reason: str | None
    message: str
    seconds: float | None = None

    @property
    def exit_code(self) -> int:
        return {"ok": 0, "timed_out": 3, "skipped": 4, "rejected": 5}.get(self.outcome, 1)

    def to_dict(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "outcome": self.outcome,
            "reason": self.reason,
            "message": self.message,
            "seconds": None if self.seconds is None else round(self.seconds, 1),
        }


def refresh_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    """The call's environment: the account's own HOME and config folder, no credential or rerouting.

    The same variables ``claude_sign_in``'s check drops (tokens, API keys, providers, base URLs,
    trust settings), so the call can only use the stored login. Scout's own variables go too, and
    the CLI mustn't update itself: the install is what the run is about to start.
    """
    from scout.claude_sign_in import _rerouting

    src = os.environ if environ is None else environ
    env = {k: v for k, v in src.items() if not _rerouting(k) and not k.startswith("SCOUT_")}
    env["DISABLE_AUTOUPDATER"] = "1"
    return env


def refresh_argv(claude_bin: str) -> list[str]:
    """The minimal call: ``claude_sign_in.verify_argv``, the same one-word question to the cheapest model."""
    from scout.claude_sign_in import verify_argv

    return verify_argv(claude_bin)


def _classify(returncode: int, output: str) -> tuple[str, str]:
    from scout.claude_sign_in import _NETWORK_RE, strip_ansi
    from scout.run_failure import AUTH_RACE_PATTERN, rejected_login_rule

    text = strip_ansi(output)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if any(re.search(AUTH_RACE_PATTERN, ln) for ln in lines):
        return "race", "another Claude Code process was refreshing the login at the same moment"
    if rejected_login_rule(any_403=False).find(lines, returncode):
        return "rejected", "Claude didn't accept the login: sign in to Claude again"
    if any(_NETWORK_RE.search(ln) for ln in lines):
        return "network", "Claude couldn't be reached"
    return "failed", f"claude -p exited {returncode}"


class _Stopped(Exception):
    """SIGTERM arrived (the wrapper's watchdog): stop the call's process group before exiting."""


@contextlib.contextmanager
def _stop_on_sigterm() -> Iterator[None]:
    fired = False

    def _raise(_sig: int, _frame: object) -> None:
        # Once: a second TERM while the call's group is being stopped (_kill_group) must not skip its KILL.
        nonlocal fired
        if fired:
            return
        fired = True
        raise _Stopped

    try:
        previous = signal.signal(signal.SIGTERM, _raise)
    except ValueError:  # not the main thread: no handler, the timeout still holds
        yield
        return
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


@contextlib.contextmanager
def stop_signals_deferred() -> Iterator[None]:
    """Hold the stop signals while the block starts a child; their own handlers get them right after it.

    ``Popen`` returns a moment after its child is running. A handler that raises in between (a stopped run, Ctrl-C)
    ends the ``Popen`` call itself, so the caller never learns the child's pid and leaves it running, in a session or
    group of its own that nothing else stops. Start the child in this block, inside the ``try`` that stops it: a stop
    in that moment is raised once the caller holds the process.

    Handlers, not a signal mask: a child inherits the mask, and would then ignore the TERM meant for it. A signal at
    its default or ignored is left alone, as is everything off the main thread, where no handler runs.
    """
    handlers: dict[int, Callable[[int, Any], Any]] = {}
    held: list[int] = []
    holding = True

    def hold(sig: int, frame: object) -> None:
        if holding:
            held.append(sig)
        else:  # a stop among the lines that put the handlers back
            handlers[sig](sig, frame)

    with contextlib.suppress(ValueError):  # not the main thread
        for sig in STOP_SIGNALS:
            handler = signal.getsignal(sig)
            if callable(handler):
                handlers[sig] = handler
                signal.signal(sig, hold)
    try:
        yield
    finally:
        holding = False
        for signum, handler in handlers.items():
            signal.signal(signum, handler)
        for signum in held:
            signal.raise_signal(signum)


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    """SIGTERM, then SIGKILL, to the call's process group.

    The KILL is in a finally: a stop the caller's own handler raises during the grace (``run_start.Stopped``,
    when the call had timed out already) goes on up only after the group got it.
    """
    try:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=_KILL_GRACE_SECONDS)
    finally:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=_KILL_GRACE_SECONDS)


def _take(fh: IO[bytes]) -> bool:
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _read_mark(fh: IO[bytes]) -> bytes:
    fh.seek(0)
    return fh.read(200) or b""


def _write_mark(fh: IO[bytes], mark: bytes) -> None:
    with contextlib.suppress(OSError):
        fh.seek(0)
        fh.truncate()
        fh.write(mark)


def _live(mark: bytes) -> bool:
    """Whether ``mark`` (``<pid> <until> <nonce>``) is that of a refresh that is still running.

    ``until`` is in :func:`time.monotonic` seconds, which every process on the machine shares and no clock change
    moves. They start again when the machine does, so a mark that ends further ahead than one can is an old one.
    """
    now = time.monotonic()
    try:
        pid, until, _nonce = mark.split()
        if not (0 < int(pid) < 1 << 31 and now < int(until) <= now + _LONGEST_MARK_SECONDS + 1):
            return False
        os.kill(int(pid), 0)
    except (ValueError, ProcessLookupError):
        return False
    except PermissionError:  # some other user's process now has that pid
        return False
    return True


@contextlib.contextmanager
def _only_refresh(
    deadline: float, clock: Callable[[], float], *, lasts: float = DEFAULT_TIMEOUT_SECONDS
) -> Iterator[str | None]:
    """None when this refresh may go ahead, or ``busy``: another one was still running at ``deadline``. Two at once
    would race for one login.

    A refresh holds the lock file and writes its mark in it (its pid, and when it is over at the latest: ``lasts``
    seconds from now). Only a live mark keeps another refresh out. The lock held with no live mark is no refresh, so it
    only delays this one, by :data:`_UNMARKED_WAIT_SECONDS`; and a lock file that can't be made or opened doesn't stop
    it at all: a run must not lose its refresh over the lock. So two can still overlap when the lock file can't be made
    or the mark can't be written, as on a full disk.
    """
    from scout import safe_write
    from scout.kb import hook_paths

    path = hook_paths.login_refresh_lock_path(os.environ)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fh = safe_write.open_lock(path)  # refuses a planted link, dangling or not
    except OSError:
        yield None
        return
    mark = (
        f"{os.getpid()} {int(time.monotonic() + min(lasts, _LONGEST_MARK_SECONDS)) + 1} {os.urandom(8).hex()}".encode()
    )
    with fh:
        held, unmarked_since = False, None
        while True:
            held = held or _take(fh)
            now = clock()
            if _live(_read_mark(fh)):
                unmarked_since = None
                if now >= deadline:
                    yield "busy"
                    return
            elif held:
                _write_mark(fh, mark)
                break
            elif unmarked_since is None:
                unmarked_since = now
            elif now - unmarked_since >= _UNMARKED_WAIT_SECONDS:
                _write_mark(fh, mark)
                time.sleep(_LOCK_POLL_SECONDS)
                if not _live(left := _read_mark(fh)) or left == mark:  # else another one did the same, and goes first
                    break
            time.sleep(_LOCK_POLL_SECONDS)
        try:
            yield None
        finally:
            with contextlib.suppress(OSError):
                if _read_mark(fh) == mark:
                    _write_mark(fh, b"")


def refresh_login(
    *,
    claude_bin: str,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    environ: dict[str, str] | None = None,
    clock: Callable[[], float] = time.monotonic,
    handle_sigterm: bool = True,
    argv: list[str] | None = None,
) -> RefreshResult:
    """Make the one minimal call with the interactive login, within ``timeout`` seconds.

    Skipped when the environment carries CLAUDE_CODE_OAUTH_TOKEN: the run uses that token, not
    the login, so there is nothing to refresh. On timeout the call's whole process group is
    stopped, so nothing it started outlives it; so it is on any exception that ends the wait (the
    caller's own signal handler, Ctrl-C), which then goes on up. With ``handle_sigterm`` (the
    default, for ``scoutctl auth refresh-login``) a SIGTERM stops the call and says ``timed_out``;
    a caller with a handler of its own (``scout.run_start``) passes False to keep it.

    One refresh at a time (:func:`_only_refresh`): while another is running this one waits, at most
    :data:`LOCK_WAIT_SECONDS` and within ``timeout``, and then gives up as ``failed`` with the reason ``busy``. A lock
    that no running refresh holds, or that can't be made, never stops it.

    ``argv`` is another command to refresh the login with (:mod:`scout.run_login_keep`), instead of the model call.
    """
    src = dict(os.environ if environ is None else environ)
    if src.get(claude_auth.ENV_VAR):
        return RefreshResult("skipped", "token", "the run uses a token, not your login: nothing to refresh")
    started = clock()
    proc: subprocess.Popen[bytes] | None = None
    # The handler goes in before the call starts: a TERM between Popen and the wait would otherwise
    # end this process and leave the call, in a session of its own, running with no timeout. A stop
    # while Popen is still returning waits until `proc` is set (stop_signals_deferred).
    stop = _stop_on_sigterm() if handle_sigterm else contextlib.nullcontext()
    with tempfile.TemporaryDirectory(prefix="scout-login-refresh-") as cwd, stop, contextlib.ExitStack() as held:
        try:
            # The wait for the lock is outside the block that holds stop signals: a stop ends it at once.
            patience = started + min(LOCK_WAIT_SECONDS, timeout / 2)
            blocked = held.enter_context(_only_refresh(patience, clock, lasts=timeout + 2 * _KILL_GRACE_SECONDS))
            if blocked is not None:
                return RefreshResult("failed", blocked, "another login refresh was still running")
            with stop_signals_deferred():
                proc = subprocess.Popen(
                    argv or refresh_argv(claude_bin),
                    cwd=cwd,
                    env=refresh_env(src),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            out, _ = proc.communicate(timeout=max(1.0, timeout - (clock() - started)))
        except OSError as e:
            return RefreshResult("failed", "no_claude", f"couldn't start {claude_bin}: {e.strerror or e}")
        except (subprocess.TimeoutExpired, _Stopped) as e:
            if proc is not None:
                _kill_group(proc)
                with contextlib.suppress(subprocess.TimeoutExpired, ValueError, OSError):
                    proc.communicate(timeout=_KILL_GRACE_SECONDS)
            why = "it was stopped" if isinstance(e, _Stopped) else f"Claude didn't answer within {int(timeout)} s"
            return RefreshResult("timed_out", "timeout", why, clock() - started)
        except BaseException:
            # The call is in a session of its own: nothing else would stop it.
            if proc is not None:
                _kill_group(proc)
            raise
    seconds = clock() - started
    assert proc is not None  # every path that leaves it None has returned
    if proc.returncode == 0:
        return RefreshResult("ok", None, f"your login answered in {seconds:.0f} s", seconds)
    reason, message = _classify(proc.returncode, (out or b"").decode("utf-8", "replace"))
    return RefreshResult("rejected" if reason == "rejected" else "failed", reason, message, seconds)


def describe(result: RefreshResult) -> str:
    """One line for the run log, after the wrapper's ``=== Claude sign-in: ``."""
    if result.outcome == "ok":
        return f"pre-run login refresh done ({result.message})"
    if result.outcome == "skipped":
        return f"pre-run login refresh skipped ({result.message})"
    verb = {"timed_out": "timed out", "rejected": "rejected"}.get(result.outcome, "failed")
    return f"pre-run login refresh {verb} ({result.message}); the run goes ahead"
