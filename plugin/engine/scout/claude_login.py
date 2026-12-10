"""The interactive Claude login scheduled runs use: when it ends, and signing in to it again.

``read_login_state`` asks ``claude auth status --json`` (no model call) with no token, API key or provider in its
environment, so the answer describes the stored login, never a token. ``scoutctl auth status`` and ``auth login``
read it; the Mac app's "Sign in to Claude again" shows it and health warns from the record it leaves
(``claude_auth.record_login_state``).
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scout import claude_auth
from scout import claude_sign_in as si

STATUS_TIMEOUT_SECONDS = 30  # the CLI may wait on its shared refresh lock first

_METHOD_CHARS = re.compile(r"[A-Za-z0-9._-]{1,40}")
_MAX_EMAIL = 320

Run = Callable[..., "subprocess.CompletedProcess[str]"]


def _unknown(now: datetime, problem: str) -> claude_auth.LoginState:
    return claude_auth.LoginState(now, claude_auth.LOGIN_METHOD_UNKNOWN, False, None, None, problem)


def _text(raw: Any, limit: int) -> str | None:
    return raw if isinstance(raw, str) and 0 < len(raw) <= limit else None


def read_login_state(
    claude_bin: str,
    *,
    run: Run = subprocess.run,
    timeout: float = STATUS_TIMEOUT_SECONDS,
    now: datetime | None = None,
) -> claude_auth.LoginState:
    """The login as ``<claude_bin> auth status --json`` describes it; ``method="unknown"`` with ``problem`` set
    (``no_claude``, ``status_timeout``, ``status_failed``) when it can't be read. Never raises for the CLI's sake."""
    now = now or datetime.now(UTC)
    try:
        done = run(
            [claude_bin, "auth", "status", "--json"],
            env=si._clean_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _unknown(now, "status_timeout")
    except FileNotFoundError:
        return _unknown(now, "no_claude")
    except (OSError, ValueError):
        return _unknown(now, "status_failed")
    try:
        raw = json.loads(done.stdout or "")
    except (ValueError, TypeError):
        return _unknown(now, "status_failed")
    if not isinstance(raw, dict):
        return _unknown(now, "status_failed")
    logged_in, method = raw.get("loggedIn"), raw.get("authMethod")
    if not isinstance(logged_in, bool) or not isinstance(method, str) or not _METHOD_CHARS.fullmatch(method):
        return _unknown(now, "status_failed")
    return claude_auth.LoginState(
        checked_at=now,
        method=method,
        logged_in=logged_in,
        ends_at=claude_auth.parse_utc(raw.get("loginExpiresAt")),
        email=_text(raw.get("email"), _MAX_EMAIL),
        problem=None,
        org_id=_text(raw.get("orgId"), 200),
    )


# --- signing in again: `scoutctl auth login` -----------------------------------------

# What `claude auth login` prints once the browser sign-in worked; it then waits for Enter.
LOGIN_SUCCESS_LINE = "Login successful"
LOGIN_METHOD = "claude.ai"
# The `authMethod`s Scout knows. A signed-in login with any other is "couldn't confirm", not "signed out":
# a newer Claude Code may name the claude.ai login differently (the app keeps the same list).
KNOWN_METHODS = frozenset(
    {LOGIN_METHOD, "none", "oauth_token", "api_key"}
)  # the subscription login scheduled runs use (and the one that loads connectors)


@dataclass(frozen=True)
class LoginResult:
    """How ``scoutctl auth login`` ended. ``login`` is the login as read afterwards (also after a failure: a failed
    sign-in may or may not have left the old login in place), or None when it wasn't read.

    ``reason``: ok | busy | lock_failed | no_claude | cancelled | timed_out | cli_failed (the CLI stopped without
    saying it signed in) | cli_stuck | not_signed_in (it finished, but there is no claude.ai login afterwards) |
    status_failed (it said it signed in, but the login couldn't be read to confirm it) | unchanged (it said it
    signed in, but the login ends when it did before).

    ``renewed``: whether the login moved, on every ending (a sign-in stopped after the browser step may still
    have renewed it): True when there is a claude.ai login now whose end date differs from before's, or there
    was none before; False when there is none now or it ends as before; None when it can't be told (the login
    before couldn't be read, or an end date is missing).
    """

    ok: bool
    reason: str
    message: str
    login: claude_auth.LoginState | None
    status: claude_auth.AuthStatus
    account_changed: bool = False
    runs_org_differs: bool | None = None
    renewed: bool | None = None

    def to_dict(self, now: datetime | None = None) -> dict:
        return {
            "schema_version": si.SCHEMA_VERSION,
            "event": "done",
            "ok": self.ok,
            "reason": self.reason,
            "message": self.message,
            "login": self.login.to_dict(now) if self.login else None,
            "account_changed": self.account_changed,
            "runs_org_differs": self.runs_org_differs,
            "renewed": self.renewed,
            # A stored long-lived token still outranks the login for runs: the app says so.
            "token_stored": self.status.mode == "token",
            "status": self.status.to_dict(),
        }


def login_argv(claude_bin: str, email: str | None) -> list[str]:
    """``claude auth login`` for the subscription login; ``--email`` fills in the sign-in page when it is known."""
    return [claude_bin, "auth", "login", "--claudeai"] + (["--email", email] if email else [])


def _success_shown(raw: str) -> bool:
    return LOGIN_SUCCESS_LINE in si.strip_ansi(raw[-20000:])


def _email_refused(raw: str) -> bool:
    """A Claude Code too old for ``--email`` (it came in 2.1.337) stops with commander's "unknown option"."""
    text = si.strip_ansi(raw[-4000:]).lower()
    return "unknown option" in text and "--email" in text


def _is_claude_login(state: claude_auth.LoginState | None) -> bool:
    return bool(state and state.known and state.logged_in and state.method == LOGIN_METHOD)


def renewed(before: claude_auth.LoginState | None, after: claude_auth.LoginState) -> bool | None:
    """Whether the sign-in moved the login (``LoginResult.renewed``)."""
    if not _is_claude_login(after):
        return False
    if before is None or not before.known:
        return None
    if not _is_claude_login(before):
        return True
    if before.ends_at is None or after.ends_at is None:
        return None
    return after.ends_at != before.ends_at


def log_in(
    store: claude_auth.TokenStore,
    *,
    claude_bin: str,
    on_event: Callable[[si.SignInEvent], None],
    code_fd: int | None = None,
    run_pty: Callable[..., tuple[int | None, str]] = si.run_cli_on_pty,
    read_state: Callable[..., claude_auth.LoginState] | None = None,
    pinned_org: Callable[[], str | None] = lambda: None,
    timeout: float = si.SIGN_IN_TIMEOUT_SECONDS,
    now: datetime | None = None,
    home: Path | None = None,
) -> LoginResult:
    """Sign in to Claude again: ``claude auth login`` on a pseudo-terminal (it opens the browser), then the login is
    read back to confirm it. The stored token is never read, written or removed. The login read afterwards is
    recorded whatever the outcome, so the record stays truthful. The caller holds the sign-in lock."""
    read = read_state or read_login_state
    before: claude_auth.LoginState | None = None

    def finish(ok: bool, reason: str, message: str, after: claude_auth.LoginState) -> LoginResult:
        si.defer_cancel()
        claude_auth.record_login_state(after, source="auth-login", home=home)
        status = dataclasses.replace(claude_auth.status(store, now=now), login=after)
        changed = bool(before and before.org_id and after.org_id and before.org_id != after.org_id)
        pinned = pinned_org()
        differs = None if pinned is None or after.org_id is None else pinned != after.org_id
        return LoginResult(ok, reason, message, after, status, changed, differs, renewed(before, after))

    try:
        on_event(si.SignInEvent("started"))
        before = read(claude_bin, now=now)
        email = before.email if before.known else None

        def attempt(email: str | None) -> tuple[int | None, str]:
            return run_pty(
                login_argv(claude_bin, email),
                on_event=on_event,
                settled=_success_shown,
                reply=(LOGIN_SUCCESS_LINE, b"\r"),
                code_fd=code_fd,
                timeout=timeout,
            )

        try:
            code, raw = attempt(email)
            if email and code not in (0, None) and _email_refused(raw):
                code, raw = attempt(None)  # an older claude: the page just won't have the email filled in
        except OSError as e:
            return finish(False, "no_claude", f"Couldn't start {claude_bin}: {e.strerror or e}", before)
        except si.CliStuck:
            si.defer_cancel()
            after = read(claude_bin, now=now)
            return finish(False, "cli_stuck", "claude auth login didn't stop when Scout ended it.", after)
    except si.Cancelled:
        # The CLI (if it started) is stopped; what it left is read back, as on every other ending.
        return finish(False, "cancelled", "The sign-in was cancelled.", read(claude_bin, now=now))
    # The CLI has ended: from here a stop signal is ignored, so the result is read and written whole.
    si.defer_cancel()
    on_event(si.SignInEvent("verifying"))
    after = read(claude_bin, now=now)
    if code is None:
        return finish(False, "timed_out", f"The sign-in didn't finish within {int(timeout // 60)} minutes.", after)
    if code != 0 or not _success_shown(raw):
        error = si.last_error_line(raw)
        return finish(False, "cli_failed", f"claude auth login exited {code}" + (f": {error}" if error else "."), after)
    if not after.known:
        return finish(
            False, "status_failed", "Claude said you're signed in, but Scout couldn't read the login to confirm.", after
        )
    if after.logged_in and after.method not in KNOWN_METHODS:
        return finish(
            False,
            "status_failed",
            f"Claude said you're signed in, but with a login Scout doesn't know ({after.method}).",
            after,
        )
    if after.method != LOGIN_METHOD or not after.logged_in:
        return finish(False, "not_signed_in", "The sign-in finished, but Claude has no claude.ai login now.", after)
    if renewed(before, after) is False:
        # "Login successful", yet the login ends as before: it was stopped before it saved, or kept the old one.
        still = f"; your login still ends about {after.ends_at:%Y-%m-%d}" if after.ends_at else ""
        return finish(False, "unchanged", f"Claude said you signed in, but nothing changed{still}.", after)
    ends = f"; the login now ends about {after.ends_at:%Y-%m-%d}" if after.ends_at else ""
    return finish(True, "ok", f"Signed in to Claude again{ends}.", after)


def refused_login(
    store: claude_auth.TokenStore, refusal: si.LockRefusal, *, now: datetime | None = None
) -> LoginResult:
    """What ``scoutctl auth login`` says when it couldn't take the sign-in lock (busy, or lock_failed)."""
    si.defer_cancel()
    return LoginResult(False, refusal.reason, refusal.message, None, claude_auth.status(store, now=now))
