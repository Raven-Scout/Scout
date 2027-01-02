"""Keep the interactive Claude login fresh while a sandboxed run is going (#893).

``scoutctl auth refresh-login`` gives a run a fresh access token to start with, but Claude Code only renews one that
ends within five minutes, so a run can start on a token with six minutes left. Inside the write sandbox Claude Code
can't renew it: its next request gets a 401 and the run dies with "OAuth token has expired". It does read the stored
login again when its own token has ended, so something outside the sandbox can renew the login for it.

``claude-with-retry.sh`` starts ``scoutctl auth keep-login`` beside the run, outside the sandbox. Every
:data:`EVERY_SECONDS` it runs ``claude plugin list``, which renews a login that is about to end and makes no model
call. Measured on Claude Code 2.1.358 on Linux with a made-up login: a token with 300 seconds left or fewer is
renewed, one with more is left alone; ``claude auth status`` renews nothing once the account's profile is known.

As in :mod:`scout.run_login_refresh`, whose lock, time limit and clean environment it uses, only the CLI touches the
login: this never reads, prints or logs a credential.
"""

from __future__ import annotations

import contextlib
import os
import signal
import time
from collections.abc import Callable, Iterator

from scout import run_login_refresh as refresh

# Well inside the five minutes in which Claude Code renews a token, with room for a try that fails.
EVERY_SECONDS = 180.0
RETRY_SECONDS = 30.0
_POLL_SECONDS = 2.0


class _Stopped(BaseException):
    """SIGTERM: the run is over. A BaseException, so a call under way stops its process group and passes it on."""


@contextlib.contextmanager
def _until_sigterm() -> Iterator[None]:
    def stop(_sig: int, _frame: object) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # once: a second must not cut the clean-up short
        raise _Stopped

    previous = signal.signal(signal.SIGTERM, stop)
    try:
        yield
    except _Stopped:
        pass
    finally:
        signal.signal(signal.SIGTERM, previous)


def keep_argv(claude_bin: str) -> list[str]:
    """A command that renews a login about to end, asks no model, and starts no MCP server (``mcp list`` does)."""
    return [claude_bin, "plugin", "list", "--json"]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def keep_login(
    *,
    claude_bin: str,
    parent: int,
    every: float = EVERY_SECONDS,
    say: Callable[[str], None] | None = None,
) -> None:
    """Check the login every ``every`` seconds until SIGTERM or until ``parent`` is gone.

    Timed by the wall clock, which goes on while the computer sleeps: the token does too, so after a sleep the next
    check is due at once. A failed check is tried again after :data:`RETRY_SECONDS`. The first of a row of failures
    gets one log line; the run is never told.
    """
    tell = say or (lambda line: print(line, flush=True))
    failing = False
    with _until_sigterm():
        checked = time.time()
        wait = every
        while _alive(parent):
            if 0 <= time.time() - checked < wait:  # below 0: the clock was set back
                time.sleep(min(_POLL_SECONDS, wait))
                continue
            result = refresh.refresh_login(claude_bin=claude_bin, argv=keep_argv(claude_bin), handle_sigterm=False)
            if result.outcome == "skipped":  # a token is in use: there is nothing to keep
                return
            checked = time.time()
            ok = result.outcome == "ok"
            wait = every if ok else min(every, RETRY_SECONDS)
            if not ok and not failing:
                tell(f"=== Claude sign-in: couldn't check the login while the run was going ({result.message}) ===")
            failing = not ok
